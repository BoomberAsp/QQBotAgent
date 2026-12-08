"""Configuration and paths shared by the HSR launcher and the management panel."""

import json
import os
from pathlib import Path

from dotenv import dotenv_values

SOURCE = Path(__file__).resolve().parent
HSR_PERSONAS = ("herta", "nousson")


def instance_root() -> Path:
    parent = os.environ.get("QQBOT_INSTANCES_DIR") or SOURCE.parent / "data" / "bots"
    return (Path(parent).expanduser() / "hsr").resolve()


def credentials() -> tuple[str, str]:
    try:
        raw = json.loads((SOURCE / "config" / "second_bot.json").read_text(encoding="utf-8"))
        appid = raw["BotID"]
        secret = raw["BotSecret"]
        if (type(appid) is not str and type(appid) is not int) or not str(appid).isascii() or not str(appid).isdigit():
            raise ValueError
        if not isinstance(secret, str) or not secret.strip():
            raise ValueError
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        raise ValueError("请在 QQBot/config/second_bot.json 配置有效的 BotID 和 BotSecret") from None
    return str(appid), secret.strip()


def primary_env() -> dict:
    return dotenv_values(SOURCE / ".env")


def hsr_port() -> int:
    port = int(os.environ.get("QQBOT_HSR_PORT", "8083"))
    primary = int(primary_env().get("PORT") or 8081)
    if not 1 <= port <= 65535 or port == primary:
        raise ValueError("星穹铁道 Bot 需要独立的本地端口")
    return port


def validate_identity(appid: str) -> None:
    raw = os.environ.get("QQ_BOTS") or primary_env().get("QQ_BOTS") or "[]"
    try:
        bots = json.loads(raw)
        if not isinstance(bots, list) or any(not isinstance(bot, dict) for bot in bots):
            raise ValueError
    except ValueError:
        raise ValueError("星陨计划 Bot 的 QQ_BOTS 配置无效，无法验证 BotID 是否独立") from None
    if any(str(bot.get("id")) == appid for bot in bots):
        raise ValueError("两个 Bot 必须使用不同的 BotID")


def story_release() -> tuple[Path, Path]:
    env = primary_env()
    registry_name = (os.environ.get("QQBOT_HSR_STORY_KB_REGISTRY")
                     or env.get("QQBOT_HSR_STORY_KB_REGISTRY") or "config/story_kb_registry.json")
    registry = (SOURCE / registry_name).resolve()
    try:
        release = Path(json.loads(registry.read_text(encoding="utf-8"))["kbs"]["hsr"]["path"])
        if release.is_absolute() or ".." in release.parts:
            raise ValueError
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        raise ValueError("星穹铁道知识库注册表无效，请检查 QQBOT_HSR_STORY_KB_REGISTRY") from None
    explicit = os.environ.get("QQBOT_HSR_STORY_KB_ROOT") or env.get("QQBOT_HSR_STORY_KB_ROOT")
    roots = (explicit,) if explicit else (
        env.get("STORY_KB_DATA_ROOT"), env.get("USER_DATA_ROOT"), SOURCE / "data",
    )
    for candidate in filter(None, roots):
        root = (SOURCE / candidate).resolve()
        db = (root / release).resolve()
        if db.is_relative_to(root) and db.is_file() and db.with_name("manifest.json").is_file():
            return registry, root
    raise ValueError("找不到已登记的星穹铁道剧情发布库，请检查 QQBOT_HSR_STORY_KB_ROOT")


def prepare_state() -> Path:
    root = instance_root()
    env = primary_env()
    for value in [SOURCE, *(env.get(key) for key in (
        "USER_DATA_ROOT", "GROUP_DATA_ROOT", "MEMORY_DIR", "MAILBOX_DIR", "MEDIA_DATA_ROOT"
    ))]:
        if value:
            path = Path(value).expanduser()
            if not path.is_absolute():
                path = SOURCE / path
            path = path.resolve()
            if root.is_relative_to(path) or path.is_relative_to(root):
                raise ValueError("星穹铁道 Bot 的运行目录与星陨计划 Bot 重叠")

    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("data", "logs"):
        (root / name).mkdir(mode=0o700, exist_ok=True)
    for path, content in (
        (root / ".env", "QQ_OFFICIAL_SUPERUSERS=[]\nQQ_OFFICIAL_VIP_USERS=[]\n"),
        (root / "data" / "personality_config.json", '{"default": "herta"}\n'),
    ):
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
    return root
