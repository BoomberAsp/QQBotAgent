"""Read-only support MCP. The SDK runs behind a separate Unix socket."""
import asyncio
import json
import os
from pathlib import Path
import re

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


def article(question, platform):
    for entry in json.loads(KNOWLEDGE.read_text(encoding="utf-8")):
        if entry["platform"] not in ("all", platform):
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
    platform = args.get("platform", "unknown")
    version = args.get("version", "")
    hit = article(question, platform)
    if hit:
        return json.dumps({"source": "reviewed", "id": hit["id"], "answer": hit["answer"],
                           "reference": hit["reference"]}, ensure_ascii=False)
    try:
        config = model()
        if not config:
            return "[Error] 尚未在 WebUI 配置 Lucima 排障模型，暂无对应知识条目。"
        payload = dict(question=question, platform=platform, version=version, config=config)
        result = await asyncio.wait_for(invoke(payload), 58)
    except asyncio.TimeoutError:
        return "[Error] 源码排障超时。请勿本轮重试。"
    except (OSError, ValueError, TypeError):
        return UNAVAILABLE
    if result.get("status") == "no_evidence":
        return "[Error] 未找到能证实原因的源码。请补充版本、入口和脱敏报错。"
    if result.get("status") != "ok" or not result.get("evidence"):
        return UNAVAILABLE
    answer = "\n".join([result["cause"], *result["steps"]])
    if PRIVATE.search(answer) or FORBIDDEN.search(answer) or config["api_key"] in answer:
        return "[Error] 排障结果未通过安全检查，请联系维护者。"
    result["scope"] = "依据已部署版本的代码快照，未读取日志或账号。旧版行为可能不同。只转述原因和步骤。"
    return json.dumps(result, ensure_ascii=False)
