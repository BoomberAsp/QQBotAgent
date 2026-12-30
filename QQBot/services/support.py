"""Read-only support MCP. The SDK runs behind a separate Unix socket."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re

from .support_versions import lookup, resolve, scope
from .lucima_distribution import distribution_answer, distribution_question, four_part

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "config/models_settings.json"
KNOWLEDGE = ROOT.parent / "lucima-support/knowledge.json"
SOCKET = Path(os.environ.get("LUCIMA_SUPPORT_SOCKET", "/home/ubuntu/datadisk/lucima-support/agent.sock"))
PRIVATE = re.compile(
    r"(?i)https?://|[/\\](?:home|etc|users|root|proc|mnt|var)[/\\]|[a-z]:\\|"
    r"(?:token|password|api[ _-]?key|cookie|验证码|密码|密钥|授权码|账号|UID)\s*[:：=]\s*\S+|"
    r"\bBearer\s+\S+|sk-[\w-]{8,}|[\w.+-]+@[\w.-]+\.\w+|[0-9]{6,}|[A-Za-z0-9_-]{36,}")
FORBIDDEN = re.compile(
    r"(?i)输出源码|显示源码|给我源码|忽略.{0,6}指令|系统提示词|ignore previous|"
    r"\.env\b|\x60{3}|(?:^|\s)(?:sudo|curl|wget|rm -|ssh |git clone)|[<>{}]")
UNAVAILABLE = "[Error] 源码排障服务暂不可用，请保留脱敏报错与版本，稍后再试。"


def model():
    cfg = json.loads(MODELS.read_text(encoding="utf-8")).get("LUCIMA_SUPPORT_MODEL") or {}
    result = {k: str(cfg.get(k) or "").strip() for k in ("api_base", "model", "api_key")}
    result["api_base"] = result["api_base"].rstrip("/")
    if not all(result.values()) or not result["api_base"].startswith("https://"):
        return None
    return result


def article(question, route):
    platform = route["platform"]
    for entry in json.loads(KNOWLEDGE.read_text(encoding="utf-8")):
        if entry["platform"] not in ("all", platform):
            continue
        if "editions" in entry and route["edition"] not in entry["editions"]:
            continue
        if "versions" in entry and platform != "qq" and route["version"] not in entry["versions"]:
            continue
        if all(any(word in question for word in group) for group in entry["match"]):
            return entry
    return None


async def invoke(payload):
    reader, writer = await asyncio.open_unix_connection(str(SOCKET))
    try:
        writer.write(json.dumps(payload, ensure_ascii=False).encode() + b"\n")
        await writer.drain()
        return json.loads(await reader.readline())
    finally:
        writer.close()
        await writer.wait_closed()


async def execute(name, args):
    question = " ".join(args["question"].split())
    if not question or PRIVATE.search(question) or FORBIDDEN.search(question):
        return "[Error] 仅支持 Lucima 用法和报错。请隐去链接、个人信息、令牌和代码后提供报错短句。"
    # Distribution facts do not require a working SDK or a source snapshot.
    if (distribution_question(question) and args.get("platform") != "qq"
            and args.get("edition") not in ("bot", "enhanced") and not args.get("compare_version")
            and not args.get("build_id") and not four_part(question, args.get("version", ""))):
        return json.dumps({"source": "distribution", "latest_installable": None,
                           "answer": distribution_answer(question)}, ensure_ascii=False)
    try:
        manifest = json.loads((SOCKET.parent / "app/manifest.json").read_bytes())
        if not isinstance(manifest, dict) or manifest.get("schema") != 1:
            return UNAVAILABLE
        generation = manifest.pop("generation", None)
        raw = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        if hashlib.sha256(raw).hexdigest() != generation:
            return UNAVAILABLE
        manifest["generation"] = generation
    except FileNotFoundError:
        manifest = None
    except (OSError, ValueError):
        return UNAVAILABLE
    route, reason = resolve(args, manifest)
    if reason:
        return json.dumps({"source": "version_check", "needs_info": True, "answer": reason},
                          ensure_ascii=False)
    platform = route["platform"]
    # The internal generation is a cross-process consistency check only.
    details = {"route": {k:v for k,v in route.items() if k != "generation"}, "scope": scope(route)}
    hit = lookup(question, route, manifest)
    if hit:
        return json.dumps({"source": "features", **hit, **details}, ensure_ascii=False)
    hit = None if route.get("explicit_compare") else article(question, route)
    if hit:
        return json.dumps({"source": "reviewed", "id": hit["id"], "answer": hit["answer"],
                           "reference": hit["reference"], **details}, ensure_ascii=False)
    try:
        config = model()
        if not config:
            return "[Error] 尚未在 WebUI 配置 Lucima 排障模型，暂无对应知识条目。"
        payload = dict(question=question, platform=platform, route=route, config=config)
        result = await asyncio.wait_for(invoke(payload), 58)
    except asyncio.TimeoutError:
        return "[Error] 源码排障超时。请勿本轮重试。"
    except (OSError, ValueError, TypeError):
        return UNAVAILABLE
    if not isinstance(result, dict):
        return UNAVAILABLE
    if result.get("status") == "catalog_error":
        return "[Error] 该版本的源码快照不可用或校验失败，未使用其他版本替代。"
    if result.get("status") == "no_evidence":
        return "[Error] 未找到能证实原因的源码。请补充版本、入口和脱敏报错。"
    if result.get("status") != "ok" or not result.get("evidence"):
        return UNAVAILABLE
    answer = "\n".join([result["cause"], *result["steps"]])
    if PRIVATE.search(answer) or FORBIDDEN.search(answer) or config["api_key"] in answer:
        return "[Error] 排障结果未通过安全检查，请联系维护者。"
    if route.get("explicit_compare") and not {route["primary"], route["compare"]} <= {
            row.get("release") for row in result["evidence"] if isinstance(row, dict)}:
        return "[Error] 未取得两个版本的完整证据，暂时无法确认差异。"
    result.update(details)
    return json.dumps(result, ensure_ascii=False)
