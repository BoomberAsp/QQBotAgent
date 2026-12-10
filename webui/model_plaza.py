"""模型广场 — 百炼 token plan 全模型 playground（面板侧）。

与 /playground（无工具 agent 聊天）互补：这里按能力分 Tab 直连 DashScope，
逐模型体验 文本/推理/视觉/决策 对话、图像生成、视频生成、语音识别、语音合成。

隔离与安全约定
--------------
* API key 只存本模块内存（单管理员面板，一个全局槽；面板重启即清），
  永不写回 models_settings.json、永不以明文出现在任何响应/日志里。
  「从配置读取」在服务端读 models_settings.json 的 DashScope section 预填。
* 目录 = 仓库内置 plaza_catalog.json + data/plaza_models.json
  （added/overrides/hidden 三件套，内置文件永不改动）。
* 校验复用 model_probe.probe_model 的零成本探测（endpoint_kind 分派）。
* 图像/TTS 复用 lib/media_gen.py（section_override 注入会话 key+目录模型，
  error_sink 捕获失败原因）；视频走 DashScope 异步任务（提交→轮询→下载），
  面板内存 job + 前端 2s 轮询（wiki retranslate 同款先例）。
* 上传/产物落 data/plaza/{uploads,out}/，1h 清扫 + 500MB oldest-first 淘汰。
* 只 import driver-free 的 lib.*（面板约定，见 webui/config.py）。
"""

import asyncio
import base64
import json
import logging
import re
import time
import uuid
from pathlib import Path

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from . import config
from .config_editor import _mask
from . import model_probe

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/plaza")

# 仓库内置目录（代码盘）；MODELS_FILE 供 from-config 预填（测试可 patch）。
CATALOG_FILE = config.WEBUI_DIR / "plaza_catalog.json"
MODELS_FILE = config.QQBOT_DIR / "config" / "models_settings.json"

CATEGORIES = ("text", "reasoning", "vision", "decision",
              "image", "video", "asr", "tts")
CHAT_CATEGORIES = {"text", "reasoning", "vision", "decision"}
ENDPOINT_KINDS = ("openai-chat", "dashscope-image", "dashscope-video-async",
                  "dashscope-asr", "dashscope-tts")

# token plan 华北2北京专属域名（OpenAI 兼容）；目录缺 chat 模型时的兜底探测基址。
DEFAULT_CHAT_BASE = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"


def _task_url(api_base: str, task_id: str) -> str:
    """视频异步任务轮询 URL —— 从模型 api_base 取 scheme+host，拼 /api/v1/tasks/{id}。

    兼容 dashscope.aliyuncs.com 与 {WorkspaceId}.cn-beijing.maas.aliyuncs.com 专属域名，
    不再写死主机（token plan 的任务查询必须落在同一专属域名上）。
    """
    from urllib.parse import urlsplit
    parts = urlsplit(api_base)
    return f"{parts.scheme}://{parts.netloc}/api/v1/tasks/{task_id}"

CHAT_TIMEOUT = 180.0
CHAT_MAX_MESSAGES = 40
CHAT_MAX_CHARS = 32000
IMAGE_TIMEOUT = 120.0
TTS_TIMEOUT = 60.0
TTS_MAX_CHARS = 600
VIDEO_POLL_INTERVAL = 5.0
VIDEO_DEADLINE = 600.0
VIDEO_MAX_BYTES = 100 * 1024 * 1024
VIDEO_MAX_RUNNING = 3
ASR_TIMEOUT = 120.0

_VIDEO_MEDIA_TYPES = {
    "wan3.0-video": "first_frame",
    "wan3.0-video-prime": "first_frame",
    "happyhorse-1.0-i2v": "first_frame",
    "happyhorse-1.1-i2v": "first_frame",
    "happyhorse-1.1-r2v": "reference_image",
}
_QWEN_AUDIO_ASR_MODELS = {"qwen-audio-3.0-asr-flash", "qwen-audio-3.1-asr-flash"}

MAX_IMAGE_UPLOAD = 8 * 1024 * 1024
MAX_AUDIO_UPLOAD = 10 * 1024 * 1024
RETENTION_SEC = 3600
PLAZA_DIR_CAP = 500 * 1024 * 1024

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".ogg", ".amr"}
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,99}$")
_UID_RE = re.compile(r"^[0-9a-f]{32}$")

# ── 内存状态 ──────────────────────────────────────────────────────

_KEY = {"value": "", "source": ""}          # source: manual | config:<SECTION>
_VIDEO_JOBS: dict[str, dict] = {}
_CHAT_SEM: asyncio.Semaphore | None = None
_VIDEO_SEM: asyncio.Semaphore | None = None


def _chat_sem() -> asyncio.Semaphore:
    global _CHAT_SEM
    if _CHAT_SEM is None:
        _CHAT_SEM = asyncio.Semaphore(2)
    return _CHAT_SEM


def _video_sem() -> asyncio.Semaphore:
    global _VIDEO_SEM
    if _VIDEO_SEM is None:
        _VIDEO_SEM = asyncio.Semaphore(1)
    return _VIDEO_SEM


# 数据盘路径全部动态解析（测试沙箱 patch config.WEBUI_DATA 即生效）。
def _custom_file() -> Path:
    return config.WEBUI_DATA / "plaza_models.json"


def _upload_dir() -> Path:
    return config.WEBUI_DATA / "plaza" / "uploads"


def _out_dir() -> Path:
    return config.WEBUI_DATA / "plaza" / "out"


def _err(msg: str, code: int = 400) -> JSONResponse:
    """app.js api() 读 data.error —— 与 main.py 各路由同约定。"""
    return JSONResponse({"error": msg}, status_code=code)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


# ── 目录：合并 / 校验 / 持久化 ────────────────────────────────────

def _builtin_models() -> list:
    data = _read_json(CATALOG_FILE, {})
    models = data.get("models") if isinstance(data, dict) else None
    return [m for m in (models or []) if isinstance(m, dict) and m.get("id")]


def _customs() -> dict:
    data = _read_json(_custom_file(), {})
    if not isinstance(data, dict):
        data = {}
    return {"added": data.get("added") or [],
            "overrides": data.get("overrides") or {},
            "hidden": data.get("hidden") or []}


def _save_customs(data: dict) -> None:
    path = _custom_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _clean_entry(data: dict, mid: str = "") -> dict:
    """Validate one catalog entry; raises ValueError with a Chinese message."""
    if not isinstance(data, dict):
        raise ValueError("条目必须是 JSON 对象")
    mid = str(mid or data.get("id") or "").strip()
    if not _ID_RE.match(mid):
        raise ValueError("模型 ID 非法（字母数字开头，可含 . _ : -，≤100 字符）")
    category = str(data.get("category") or "").strip()
    if category not in CATEGORIES:
        raise ValueError(f"category 必须是 {'/'.join(CATEGORIES)}")
    kind = str(data.get("endpoint_kind") or "").strip()
    if kind not in ENDPOINT_KINDS:
        raise ValueError(f"endpoint_kind 必须是 {'/'.join(ENDPOINT_KINDS)}")
    api_base = str(data.get("api_base") or "").strip()
    if not api_base.startswith(("http://", "https://")):
        raise ValueError("api_base 必须是 http(s) URL（native 端点填完整 URL）")
    caps = data.get("capabilities") or {}
    if not isinstance(caps, dict):
        raise ValueError("capabilities 必须是对象")
    caps = {str(k): bool(v) for k, v in caps.items()}
    defaults = data.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ValueError("defaults 必须是对象")
    defaults = {str(k): v for k, v in defaults.items()
                if isinstance(v, (int, float, str)) and not isinstance(v, bool)}
    voices = data.get("voices") or []
    if not isinstance(voices, list) or not all(isinstance(v, str) for v in voices):
        raise ValueError("voices 必须是字符串数组")
    voices = [v.strip() for v in voices if v.strip()][:50]
    return {"id": mid, "category": category,
            "label": str(data.get("label") or mid).strip()[:100],
            "endpoint_kind": kind, "api_base": api_base,
            "capabilities": caps, "defaults": defaults, "voices": voices,
            "notes": str(data.get("notes") or "")[:500]}


def merged_models() -> list:
    """内置 → overrides → 去 hidden → 追加 added；每条带 source 徽章。"""
    customs = _customs()
    hidden = set(customs["hidden"])
    overrides = customs["overrides"]
    out, seen = [], set()
    for m in _builtin_models():
        mid = m["id"]
        seen.add(mid)
        if mid in hidden:
            continue
        ov = overrides.get(mid)
        if isinstance(ov, dict):
            out.append({**m, **ov, "id": mid, "source": "edited"})
        else:
            out.append({**m, "source": "builtin"})
    for m in customs["added"]:
        if isinstance(m, dict) and m.get("id") and m["id"] not in seen:
            out.append({**m, "source": "custom"})
            seen.add(m["id"])
    return out


def _find_model(mid: str) -> dict | None:
    return next((m for m in merged_models() if m.get("id") == mid), None)


def _require_key() -> str:
    if not _KEY["value"]:
        raise _KeyMissing()
    return _KEY["value"]


class _KeyMissing(Exception):
    pass


def _require_model(mid: str, kinds: tuple | None = None) -> dict:
    entry = _find_model(mid)
    if entry is None:
        raise _ModelMissing(f"模型不存在: {mid}（可能已被隐藏或删除）")
    if kinds and entry.get("endpoint_kind") not in kinds:
        raise _ModelMissing(f"模型 {mid} 的端点类型是 {entry.get('endpoint_kind')}，"
                            f"该功能需要 {'/'.join(kinds)}")
    return entry


class _ModelMissing(Exception):
    pass


# ── 清扫：1h 保留 + 500MB oldest-first ────────────────────────────

def _sweep() -> None:
    now = time.time()
    files = []
    for d in (_upload_dir(), _out_dir()):
        if not d.is_dir():
            continue
        for p in d.iterdir():
            try:
                if not p.is_file():
                    continue
                st = p.stat()
                if now - st.st_mtime > RETENTION_SEC:
                    p.unlink()
                else:
                    files.append((st.st_mtime, st.st_size, p))
            except OSError:
                pass
    for jid in list(_VIDEO_JOBS):
        job = _VIDEO_JOBS[jid]
        if job.get("state") != "running" and now - job.get("started", now) > RETENTION_SEC:
            _VIDEO_JOBS.pop(jid, None)
    total = sum(f[1] for f in files)
    for _, size, p in sorted(files):
        if total <= PLAZA_DIR_CAP:
            break
        try:
            p.unlink()
            total -= size
        except OSError:
            pass


# ── 上传 / 产物文件 ───────────────────────────────────────────────

def _magic_ok(ext: str, data: bytes) -> bool:
    head = data[:16]
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".gif":
        return head.startswith((b"GIF87a", b"GIF89a"))
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext == ".wav":
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    if ext == ".mp3":
        return head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")
    if ext == ".m4a":
        return head[4:8] == b"ftyp"
    if ext == ".ogg":
        return head.startswith(b"OggS")
    if ext == ".amr":
        return head.startswith((b"#!AMR", b"#!SILK_V3"))
    return False


def _upload_path(uid: str) -> Path | None:
    if not _UID_RE.match(uid or ""):
        return None
    hits = sorted(_upload_dir().glob(f"{uid}.*"))
    return hits[0] if hits else None


def _save_upload(data: bytes, ext: str) -> str:
    uid = uuid.uuid4().hex
    d = _upload_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{uid}{ext}").write_bytes(data)
    return uid


# ── 目录 CRUD ─────────────────────────────────────────────────────

@router.get("/models")
async def list_models():
    models = await asyncio.to_thread(merged_models)
    return {"models": models, "categories": list(CATEGORIES),
            "endpoint_kinds": list(ENDPOINT_KINDS),
            "note": "内置目录 ID 为预置示例，可在模型管理 Tab 修正/增删"}


@router.post("/models")
async def add_model(request: Request):
    try:
        data = await request.json()
        entry = _clean_entry(data)
    except (ValueError, json.JSONDecodeError) as e:
        return _err(str(e))

    def _write():
        if any(m["id"] == entry["id"] for m in _builtin_models()) or \
                any(isinstance(m, dict) and m.get("id") == entry["id"]
                    for m in _customs()["added"]):
            raise ValueError(f"模型 ID 已存在: {entry['id']}")
        customs = _customs()
        customs["added"].append(entry)
        _save_customs(customs)

    try:
        await asyncio.to_thread(_write)
    except ValueError as e:
        return _err(str(e))
    except OSError as e:
        return _err(f"写入失败: {e}")
    return {"ok": True, "model": {**entry, "source": "custom"}}


@router.put("/models/{mid}")
async def edit_model(mid: str, request: Request):
    try:
        data = await request.json()
        entry = _clean_entry(data, mid)
    except (ValueError, json.JSONDecodeError) as e:
        return _err(str(e))

    def _write():
        customs = _customs()
        builtin_ids = {m["id"] for m in _builtin_models()}
        if mid in builtin_ids:
            customs["overrides"][mid] = entry
            customs["hidden"] = [h for h in customs["hidden"] if h != mid]
        else:
            added = [m for m in customs["added"]
                     if isinstance(m, dict) and m.get("id") == mid]
            if not added:
                raise ValueError(f"模型不存在: {mid}")
            customs["added"] = [entry if (isinstance(m, dict) and m.get("id") == mid)
                                else m for m in customs["added"]]
        _save_customs(customs)

    try:
        await asyncio.to_thread(_write)
    except ValueError as e:
        return _err(str(e), 404)
    except OSError as e:
        return _err(f"写入失败: {e}")
    return {"ok": True, "model": entry}


@router.delete("/models/{mid}")
async def delete_model(mid: str):
    def _write():
        customs = _customs()
        builtin_ids = {m["id"] for m in _builtin_models()}
        if mid in builtin_ids:
            customs["overrides"].pop(mid, None)
            if mid not in customs["hidden"]:
                customs["hidden"].append(mid)
        else:
            before = len(customs["added"])
            customs["added"] = [m for m in customs["added"]
                                if not (isinstance(m, dict) and m.get("id") == mid)]
            if len(customs["added"]) == before:
                raise ValueError(f"模型不存在: {mid}")
        _save_customs(customs)

    try:
        await asyncio.to_thread(_write)
    except ValueError as e:
        return _err(str(e), 404)
    except OSError as e:
        return _err(f"写入失败: {e}")
    return {"ok": True}


@router.post("/models/{mid}/probe")
async def probe_entry(mid: str):
    try:
        entry = _require_model(mid)
        key = _require_key()
    except (_ModelMissing, _KeyMissing) as e:
        return _err(str(e) or "请先设置 API key")
    kwargs = {}
    if entry["endpoint_kind"] == "openai-chat":
        kwargs["chat_parameters"] = {"max_tokens": model_probe.PROBE_MAX_TOKENS}
    result = await model_probe.probe_model(
        key, entry["api_base"], entry["id"],
        endpoint_kind=entry["endpoint_kind"], **kwargs)
    return {"ok": result.get("ok", False), "probe": result}


# ── 会话 key ──────────────────────────────────────────────────────

class KeyPayload(BaseModel):
    api_key: str


async def _probe_key(key: str) -> dict:
    """用目录里最便宜的 chat 模型做 max_tokens=8 连通性校验。"""
    models = merged_models()
    chat = [m for m in models if m.get("endpoint_kind") == "openai-chat"]
    pick = next((m for m in chat if m.get("category") == "text"), None) or \
        (chat[0] if chat else None)
    base = pick["api_base"] if pick else DEFAULT_CHAT_BASE
    model = pick["id"] if pick else "qwen3.7-plus"
    return await model_probe.probe_model(
        key, base, model, endpoint_kind="openai-chat",
        chat_parameters={"max_tokens": model_probe.PROBE_MAX_TOKENS})


@router.post("/key")
async def set_key(payload: KeyPayload):
    key = (payload.api_key or "").strip()
    if not key or "***" in key:
        return _err("API key 为空或仍是脱敏占位值")
    _KEY["value"] = key
    _KEY["source"] = "manual"
    probe = await _probe_key(key)
    if probe.get("status") == "auth_failed":
        _KEY["value"] = ""
        _KEY["source"] = ""
    return {"ok": bool(probe.get("ok")), "probe": probe,
            "masked": _mask(key) if _KEY["value"] else "",
            "source": _KEY["source"]}


@router.get("/key/status")
async def key_status():
    return {"set": bool(_KEY["value"]),
            "masked": _mask(_KEY["value"]), "source": _KEY["source"]}


@router.delete("/key")
async def clear_key():
    _KEY["value"] = ""
    _KEY["source"] = ""
    return {"ok": True}


@router.post("/key/from-config")
async def key_from_config():
    data = await asyncio.to_thread(_read_json, MODELS_FILE, {})
    for sec in ("MULTIMODAL_MODEL", "FLASH_MODEL", "AUDIO_MODEL", "OCR_MODEL",
                "REASONING_MODEL", "IMAGE_GEN_MODEL", "TTS_MODEL"):
        block = data.get(sec) if isinstance(data, dict) else None
        host = str(block.get("api_base", "")) if isinstance(block, dict) else ""
        if isinstance(block, dict) and block.get("api_key") and \
                ("dashscope.aliyuncs.com" in host or ".maas.aliyuncs.com" in host):
            key = str(block["api_key"]).strip()
            _KEY["value"] = key
            _KEY["source"] = f"config:{sec}"
            return {"ok": True, "masked": _mask(key), "source": _KEY["source"]}
    return _err("models_settings.json 中没有已配置的 DashScope/百炼 MaaS key")


# ── 对话（SSE 流式）───────────────────────────────────────────────

class ChatPayload(BaseModel):
    model_id: str
    messages: list
    images: list = []
    max_tokens: int | None = None
    temperature: float | None = None


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def _record_chat_usage(model: str, usage: dict) -> None:
    try:
        from lib.token_ledger import token_ledger
        if token_ledger is None:
            return
        token_ledger.record(
            model=model, purpose="model_plaza_chat",
            usage={"input_tokens": int(usage.get("prompt_tokens") or 0),
                   "output_tokens": int(usage.get("completion_tokens") or 0)},
            extra={"kind": "chat"})
    except Exception:
        pass


async def _chat_stream(entry: dict, api_key: str, messages: list,
                       max_tokens: int, temperature: float):
    t0 = time.monotonic()
    async with _chat_sem():
        try:
            from lib.token_ledger import set_usage_context
            set_usage_context("panel", "", "model-plaza")
        except Exception:
            pass
        body = {"model": entry["id"], "messages": messages, "stream": True,
                "stream_options": {"include_usage": True},
                "max_tokens": max_tokens, "temperature": temperature}
        headers = {"Authorization": f"Bearer {api_key}",
                   "Content-Type": "application/json"}
        usage = None
        try:
            async with httpx.AsyncClient() as client:
                async with client.stream(
                        "POST", f"{entry['api_base']}/chat/completions",
                        headers=headers, json=body, timeout=CHAT_TIMEOUT) as resp:
                    if resp.status_code >= 400:
                        detail = (await resp.aread()).decode("utf-8", "replace")[:300]
                        yield _sse({"type": "error",
                                    "message": f"API HTTP错误 ({resp.status_code}): {detail}"})
                        return
                    async for line in resp.aiter_lines():
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            break
                        try:
                            chunk = json.loads(payload)
                        except ValueError:
                            continue
                        if not isinstance(chunk, dict):
                            continue
                        if chunk.get("usage"):
                            usage = chunk["usage"]
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = (choices[0] or {}).get("delta") or {}
                        if delta.get("reasoning_content"):
                            yield _sse({"type": "reasoning",
                                        "delta": delta["reasoning_content"]})
                        if delta.get("content"):
                            yield _sse({"type": "content", "delta": delta["content"]})
        except httpx.TimeoutException:
            yield _sse({"type": "error", "message": f"请求超时（>{CHAT_TIMEOUT:.0f}s）"})
            return
        except Exception as e:  # noqa: BLE001 — 错误走 SSE error 事件，不炸传输层
            yield _sse({"type": "error", "message": f"{type(e).__name__}: {e}"})
            return
        elapsed = round(time.monotonic() - t0, 2)
        if usage:
            _record_chat_usage(entry["id"], usage)
            yield _sse({"type": "usage", "elapsed_sec": elapsed,
                        "usage": {"input_tokens": usage.get("prompt_tokens", 0),
                                  "output_tokens": usage.get("completion_tokens", 0),
                                  "total_tokens": usage.get("total_tokens", 0)}})
        yield _sse({"type": "done", "elapsed_sec": elapsed})


@router.post("/chat")
async def chat(payload: ChatPayload):
    try:
        entry = _require_model(payload.model_id, ("openai-chat",))
        key = _require_key()
    except (_ModelMissing, _KeyMissing) as e:
        return _err(str(e) or "请先设置 API key")

    msgs = payload.messages
    if not isinstance(msgs, list) or not msgs or len(msgs) > CHAT_MAX_MESSAGES:
        return _err(f"messages 必须是 1–{CHAT_MAX_MESSAGES} 条的数组")
    total = 0
    cleaned = []
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") not in ("system", "user", "assistant"):
            return _err("messages 含非法角色（仅 system/user/assistant）")
        content = m.get("content")
        if not isinstance(content, str):
            return _err("messages.content 必须是字符串")
        total += len(content)
        cleaned.append({"role": m["role"], "content": content})
    if total > CHAT_MAX_CHARS:
        return _err(f"对话总长度超过 {CHAT_MAX_CHARS} 字符")
    if cleaned[-1]["role"] != "user":
        return _err("最后一条消息必须是 user")

    if payload.images:
        if not entry.get("capabilities", {}).get("vision"):
            return _err(f"模型 {entry['id']} 不支持视觉输入")
        if len(payload.images) > 4:
            return _err("每轮最多 4 张图片")
        from lib.image_parts import build_image_parts
        paths = []
        for uid in payload.images:
            p = _upload_path(str(uid))
            if p is None or p.suffix.lower() not in _IMAGE_EXTS:
                return _err(f"图片上传不存在或类型不符: {uid}")
            paths.append(str(p))
        parts = await asyncio.to_thread(build_image_parts, paths)
        if len(parts) != len(paths):
            return _err("部分图片无法解码或超限，请检查后重新上传")
        cleaned[-1]["content"] = [{"type": "text", "text": cleaned[-1]["content"]},
                                  *parts]

    defaults = entry.get("defaults") or {}
    fallback = 64 if entry.get("category") == "decision" else 2048
    max_tokens = payload.max_tokens or defaults.get("max_tokens") or fallback
    max_tokens = max(1, min(int(max_tokens), 32768))
    temperature = payload.temperature if payload.temperature is not None \
        else defaults.get("temperature", 0.7)
    temperature = max(0.0, min(float(temperature), 2.0))

    return StreamingResponse(
        _chat_stream(entry, key, cleaned, max_tokens, temperature),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ── 上传 / 文件代理 ───────────────────────────────────────────────

class _TooLarge(Exception):
    pass


async def _read_capped(request: Request, cap: int) -> bytes:
    """原始 body 限长读取（resource_routes.body 同款；不依赖 python-multipart）。"""
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > cap:
            raise _TooLarge()
    return bytes(data)


@router.post("/upload")
async def upload(request: Request, filename: str = ""):
    ext = Path(filename or "").suffix.lower()
    if ext in _IMAGE_EXTS:
        cap, kind = MAX_IMAGE_UPLOAD, "image"
    elif ext in _AUDIO_EXTS:
        cap, kind = MAX_AUDIO_UPLOAD, "audio"
    else:
        return _err(f"不支持的文件类型: {ext or '(无扩展名)'}")
    try:
        data = await _read_capped(request, cap)
    except _TooLarge:
        return _err(f"文件超过 {cap // (1024 * 1024)}MB 上限", 413)
    if not data or not _magic_ok(ext, data):
        return _err("文件内容与扩展名不符（magic bytes 校验失败）")
    await asyncio.to_thread(_sweep)
    uid = await asyncio.to_thread(_save_upload, data, ext)
    return {"ok": True, "upload_id": uid, "kind": kind,
            "size": len(data), "ext": ext}


@router.get("/file/{fid}")
async def serve_file(fid: str, download: int = 0):
    if not _UID_RE.match(fid or ""):
        return _err("非法文件 ID")
    hits = sorted(_out_dir().glob(f"{fid}.*"))
    if not hits:
        return _err("文件不存在或已过期清扫", 404)
    path = hits[0]
    kwargs = {"filename": path.name} if download else {}
    return FileResponse(path, headers={"Cache-Control": "no-store",
                                       "X-Content-Type-Options": "nosniff"},
                        **kwargs)


# ── 图像生成 ──────────────────────────────────────────────────────

class ImagePayload(BaseModel):
    model_id: str
    prompt: str
    negative_prompt: str = ""
    size: str = ""
    ref_upload_id: str = ""


@router.post("/image")
async def image(payload: ImagePayload):
    try:
        entry = _require_model(payload.model_id, ("dashscope-image",))
        key = _require_key()
    except (_ModelMissing, _KeyMissing) as e:
        return _err(str(e) or "请先设置 API key")
    prompt = (payload.prompt or "").strip()
    if not prompt:
        return _err("prompt 为空")
    ref = None
    if payload.ref_upload_id:
        if not entry.get("capabilities", {}).get("reference_image"):
            return _err(f"模型 {entry['id']} 不支持参考图")
        ref = _upload_path(payload.ref_upload_id)
        if ref is None or ref.suffix.lower() not in _IMAGE_EXTS:
            return _err("参考图上传不存在或类型不符")
    await asyncio.to_thread(_sweep)
    from lib import media_gen
    fid = uuid.uuid4().hex
    out_path = str(_out_dir() / f"{fid}.png")
    err: dict = {}
    t0 = time.monotonic()
    path = await media_gen.generate_image(
        prompt[:4000], out_path=out_path,
        reference_image_path=str(ref) if ref else None,
        require_reference=ref is not None,
        negative_prompt=payload.negative_prompt, size=payload.size,
        timeout=IMAGE_TIMEOUT,
        section_override={"api_key": key, "api_base": entry["api_base"],
                          "model": entry["id"], "timeout": IMAGE_TIMEOUT,
                          "max_retries": 1},
        error_sink=err)
    if not path:
        return _err(err.get("message") or "图像生成失败（详见面板日志）")
    return {"ok": True, "file_url": f"/api/plaza/file/{fid}",
            "elapsed_sec": round(time.monotonic() - t0, 2)}


# ── 语音合成 ──────────────────────────────────────────────────────

class TTSPayload(BaseModel):
    model_id: str
    text: str
    voice: str = ""
    format: str = ""
    sample_rate: int = 0


@router.get("/voices")
async def voices():
    from lib import media_gen
    pool, default = await asyncio.to_thread(media_gen.get_voice_pool)
    return {"pool": pool, "default": default}


@router.post("/tts")
async def tts(payload: TTSPayload):
    try:
        entry = _require_model(payload.model_id, ("dashscope-tts",))
        key = _require_key()
    except (_ModelMissing, _KeyMissing) as e:
        return _err(str(e) or "请先设置 API key")
    text = (payload.text or "").strip()
    if not text:
        return _err("文本为空")
    if len(text) > TTS_MAX_CHARS:
        return _err(f"文本超过 {TTS_MAX_CHARS} 字上限（按字符计费）")
    voice = (payload.voice or "").strip() or \
        (entry.get("voices") or [""])[0]
    if not voice:
        return _err("请选择或输入音色 ID")
    defaults = entry.get("defaults") or {}
    fmt = (payload.format or defaults.get("format") or "mp3").lower()
    if fmt not in ("mp3", "wav"):
        return _err("format 仅支持 mp3/wav")
    rate = payload.sample_rate or int(defaults.get("sample_rate") or 22050)
    await asyncio.to_thread(_sweep)
    from lib import media_gen
    fid = uuid.uuid4().hex
    out_path = str(_out_dir() / f"{fid}.{fmt}")
    err: dict = {}
    t0 = time.monotonic()
    path = await media_gen.generate_speech(
        text, voice, out_path=out_path, max_chars=TTS_MAX_CHARS,
        timeout=TTS_TIMEOUT,
        section_override={"api_key": key, "api_base": entry["api_base"],
                          "model": entry["id"], "format": fmt,
                          "sample_rate": rate, "default_voice": voice,
                          "timeout": TTS_TIMEOUT, "max_retries": 1},
        error_sink=err)
    if not path:
        return _err(err.get("message") or "语音合成失败（详见面板日志）")
    return {"ok": True, "file_url": f"/api/plaza/file/{fid}",
            "elapsed_sec": round(time.monotonic() - t0, 2)}


# ── 视频生成（异步任务）───────────────────────────────────────────

class VideoPayload(BaseModel):
    model_id: str
    prompt: str
    first_frame_upload_id: str = ""
    resolution: str = ""
    duration: int = 0


async def _run_video(jid: str, entry: dict, api_key: str, prompt: str,
                     img_data_uri: str, parameters: dict):
    job = _VIDEO_JOBS[jid]
    try:
        headers = {"Authorization": f"Bearer {api_key}",
                   "Content-Type": "application/json",
                   "X-DashScope-Async": "enable"}
        input_: dict = {"prompt": prompt}
        image_field = "none"
        if img_data_uri:
            media_type = _VIDEO_MEDIA_TYPES.get(entry["id"])
            if media_type:
                input_["media"] = [{"type": media_type, "url": img_data_uri}]
                image_field = f"media:{media_type}"
            else:
                input_["img_url"] = img_data_uri
                image_field = "img_url"
        body = {"model": entry["id"], "input": input_, "parameters": parameters}
        logger.info("plaza video request model=%s image=%s", entry["id"], image_field)
        async with _video_sem():
            async with httpx.AsyncClient() as client:
                resp = await client.post(entry["api_base"], headers=headers,
                                         json=body, timeout=60.0)
                if resp.status_code >= 400:
                    raise RuntimeError(f"提交失败 (HTTP {resp.status_code}): "
                                       f"{resp.text[:200]}")
                result = resp.json()
                task_id = (result.get("output") or {}).get("task_id", "")
                if not task_id:
                    raise RuntimeError("响应缺少 task_id: "
                                       f"{json.dumps(result, ensure_ascii=False)[:200]}")
        job["message"] = "生成中…"
        deadline = time.monotonic() + VIDEO_DEADLINE
        video_url = ""
        async with httpx.AsyncClient() as client:
            while True:
                if time.monotonic() > deadline:
                    raise RuntimeError(f"视频生成超时（>{VIDEO_DEADLINE / 60:.0f}分钟）")
                await asyncio.sleep(VIDEO_POLL_INTERVAL)
                r = await client.get(
                    _task_url(entry["api_base"], task_id),
                    headers={"Authorization": f"Bearer {api_key}"}, timeout=30.0)
                if r.status_code >= 400:
                    raise RuntimeError(f"任务查询失败 (HTTP {r.status_code}): "
                                       f"{r.text[:200]}")
                out = (r.json().get("output") or {})
                status = out.get("task_status", "")
                if status == "SUCCEEDED":
                    video_url = out.get("video_url") or \
                        ((out.get("results") or [{}])[0].get("url", ""))
                    if not video_url:
                        raise RuntimeError("任务成功但响应没有 video_url")
                    break
                if status in ("FAILED", "CANCELED", "UNKNOWN"):
                    raise RuntimeError(f"任务失败: {out.get('message') or status}")
                job["message"] = f"生成中…（{status or 'PENDING'}）"
        fid = uuid.uuid4().hex
        out_path = str(_out_dir() / f"{fid}.mp4")
        from lib.media_gen import _atomic_download
        if not await _atomic_download(video_url, out_path, timeout=120.0,
                                      max_bytes=VIDEO_MAX_BYTES):
            raise RuntimeError("视频下载失败（超限/网络）")
        job["state"] = "done"
        job["file_url"] = f"/api/plaza/file/{fid}"
        job["message"] = "生成完成"
    except Exception as e:  # noqa: BLE001 — job 状态机兜底
        job["state"] = "error"
        job["message"] = f"{type(e).__name__}: {e}"
    finally:
        job["elapsed"] = round(time.time() - job["started"], 1)


@router.post("/video")
async def video(payload: VideoPayload):
    try:
        entry = _require_model(payload.model_id, ("dashscope-video-async",))
        key = _require_key()
    except (_ModelMissing, _KeyMissing) as e:
        return _err(str(e) or "请先设置 API key")
    prompt = (payload.prompt or "").strip()
    if not prompt:
        return _err("prompt 为空")
    running = sum(1 for j in _VIDEO_JOBS.values() if j.get("state") == "running")
    if running >= VIDEO_MAX_RUNNING:
        return _err(f"已有 {running} 个视频任务在跑，请等待完成")
    # i2v 表示接受视频素材图，i2v_required 表示必需。
    caps = entry.get("capabilities", {})
    media_type = _VIDEO_MEDIA_TYPES.get(entry["id"])
    image_label = "参考图" if media_type == "reference_image" else "首帧图"
    img_data_uri = ""
    frame_kb = 0
    if payload.first_frame_upload_id:
        if not caps.get("i2v"):
            return _err(f"模型 {entry['id']} 不支持{image_label}")
        p = _upload_path(payload.first_frame_upload_id)
        if p is None or p.suffix.lower() not in _IMAGE_EXTS:
            return _err(f"{image_label}上传不存在或类型不符")
        # 复用视觉输入的归一化，解码失败时直接报错。
        from lib.image_parts import build_image_part
        part = await asyncio.to_thread(build_image_part, str(p))
        if not part:
            return _err(f"{image_label}无法解码或超限（损坏/过大），请换一张图片")
        img_data_uri = part["image_url"]["url"]
        frame_kb = max(1, round(len(img_data_uri) * 3 / 4 / 1024))
    elif caps.get("i2v_required"):
        return _err(f"该模型必须上传{image_label}")
    defaults = entry.get("defaults") or {}
    parameters = {}
    resolution = payload.resolution or defaults.get("resolution")
    if resolution:
        parameters["resolution"] = str(resolution)
    duration = payload.duration or defaults.get("duration")
    if duration:
        parameters["duration"] = int(duration)
    await asyncio.to_thread(_sweep)
    jid = uuid.uuid4().hex
    _VIDEO_JOBS[jid] = {"state": "running", "message": "提交任务…",
                        "started": time.time(), "model": entry["id"],
                        "file_url": "", "frame_kb": frame_kb}
    # 隐私安全：只记首帧是否附带 + 归一化后大小，绝不记 base64 内容或 key。
    logger.info("plaza video submit model=%s frame=%s",
                entry["id"], f"{frame_kb}KB" if frame_kb else "none(t2v)")
    asyncio.create_task(_run_video(jid, entry, key, prompt[:2000],
                                   img_data_uri, parameters))
    return {"ok": True, "job_id": jid, "frame_kb": frame_kb}


@router.get("/jobs/{jid}")
async def job_status(jid: str):
    job = _VIDEO_JOBS.get(jid)
    if not job:
        return _err("任务不存在（面板重启会丢失内存任务）", 404)
    return {"state": job["state"], "message": job.get("message", ""),
            "model": job.get("model", ""), "file_url": job.get("file_url", ""),
            "frame_kb": job.get("frame_kb", 0),
            "elapsed": job.get("elapsed") or round(time.time() - job["started"], 1)}


# ── 语音识别 ──────────────────────────────────────────────────────

async def _to_wav16k(src: str) -> str:
    """ffmpeg → 16kHz mono PCM WAV（multimodal_client._convert_audio_format 同款）。"""
    out = src + ".16k.wav"
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-i", src, "-acodec", "pcm_s16le",
            "-ar", "16000", "-ac", "1", out,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
    except FileNotFoundError:
        raise RuntimeError("服务器未安装 ffmpeg")
    except asyncio.TimeoutError:
        raise RuntimeError("ffmpeg 转换超时（60s）")
    if proc.returncode != 0 or not Path(out).is_file() or Path(out).stat().st_size == 0:
        tail = (stderr or b"").decode("utf-8", "replace").strip().split("\n")[-3:]
        raise RuntimeError("ffmpeg 转换失败: " + "; ".join(tail))
    return out


@router.post("/asr")
async def asr(request: Request, model_id: str = "", filename: str = "",
              prompt: str = ""):
    try:
        entry = _require_model(model_id, ("dashscope-asr",))
        key = _require_key()
    except (_ModelMissing, _KeyMissing) as e:
        return _err(str(e) or "请先设置 API key")
    ext = Path(filename or "").suffix.lower()
    if ext not in _AUDIO_EXTS:
        return _err(f"不支持的音频类型: {ext or '(无扩展名)'}")
    try:
        data = await _read_capped(request, MAX_AUDIO_UPLOAD)
    except _TooLarge:
        return _err("音频超过 10MB 上限", 413)
    if not data or not _magic_ok(ext, data):
        return _err("文件内容与扩展名不符（magic bytes 校验失败）")
    uid = await asyncio.to_thread(_save_upload, data, ext)
    src = str(_upload_dir() / f"{uid}{ext}")
    wav = None
    t0 = time.monotonic()
    try:
        wav = await _to_wav16k(src)
        audio_bytes = await asyncio.to_thread(Path(wav).read_bytes)
        data_uri = "data:audio/wav;base64," + \
            base64.b64encode(audio_bytes).decode("utf-8")
        model_id = entry["id"]
        qwen_audio_asr = model_id in _QWEN_AUDIO_ASR_MODELS
        context = prompt.strip()
        if qwen_audio_asr:
            messages = []
            if context:
                messages.append({"role": "user", "content": [
                    {"type": "input_text", "text": context[:400]}]})
            messages.append({"role": "user", "content": [
                {"type": "input_audio", "input_audio": {"data": data_uri}}]})
            parameters = {"format": "wav", "sample_rate": "16000"}
        else:
            messages = [{"role": "user", "content": [
                {"text": context or "请逐字转录这段音频，只输出转录文本，不要解释。"},
                {"audio": data_uri}]}]
            parameters = {"max_tokens": 2048}
        body = {"model": model_id, "input": {"messages": messages},
                "parameters": parameters}
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                entry["api_base"],
                headers={"Authorization": f"Bearer {key}",
                         "Content-Type": "application/json"},
                json=body, timeout=ASR_TIMEOUT)
        if resp.status_code >= 400:
            return _err(f"ASR 请求被拒绝 (HTTP {resp.status_code}): "
                        f"{resp.text[:200]}")
        result = resp.json()
        output = result.get("output") or {}
        if qwen_audio_asr:
            transcript = output.get("text") or (output.get("sentence") or {}).get("text") or ""
        else:
            content = (output.get("choices") or [{}])[0].get("message", {}).get("content", "")
            if isinstance(content, list):
                transcript = "".join(b.get("text", "") for b in content
                                     if isinstance(b, dict))
            else:
                transcript = str(content or "")
        if not transcript.strip():
            return _err("ASR 响应为空: "
                        f"{json.dumps(result, ensure_ascii=False)[:200]}")
        return {"ok": True, "transcript": transcript.strip(),
                "elapsed_sec": round(time.monotonic() - t0, 2)}
    except RuntimeError as e:
        return _err(str(e))
    except httpx.TimeoutException:
        return _err(f"ASR 请求超时（>{ASR_TIMEOUT:.0f}s）")
    except Exception as e:  # noqa: BLE001
        return _err(f"ASR 失败: {type(e).__name__}: {e}")
    finally:
        if wav and wav != src:
            try:
                Path(wav).unlink()
            except OSError:
                pass
