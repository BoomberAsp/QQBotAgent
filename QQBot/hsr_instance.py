"""Start the QQ-official-only HSR Bot with its own filesystem and identity."""

import fcntl
import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from instances import (
    HSR_PERSONAS, SOURCE, credentials, hsr_port, prepare_state, primary_env, story_release, validate_identity,
)

# Some stores still build paths relative to their module's __file__. Give those
# modules a real, fresh source tree on every launch, with stable private state.
CODE_DIRS = ("adapters", "agent", "lib", "plugins", "tools", "services")
SETTINGS = (
    "bond_settings.example.json", "gacha_data.json", "hsr_herta_perspective.json",
    "hsr_story_policy.json", "story_personas.json",
    "translation_glossary.json",
)
SHARED_ENV = ("DEEPSEEK_API_KEY", "DEEPSEEK_API_BASE", "SEARXNG_ENDPOINT", "SEARXNG_TIMEOUT",
              "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
              "http_proxy", "https_proxy", "all_proxy", "no_proxy")


def prepare_code(app: Path, root: Path, registry: Path) -> None:
    for name in CODE_DIRS:
        shutil.copytree(SOURCE / name, app / name,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    personas = app / "agent" / "config" / "personalities"
    for path in personas.glob("*.md"):
        if path.stem not in HSR_PERSONAS:
            path.unlink()
    for name in ("data", "logs", ".env"):
        (app / name).symlink_to(root / name, target_is_directory=name != ".env")
    conf = app / "config"
    conf.mkdir()
    for name in SETTINGS:
        shutil.copy2(SOURCE / "config" / name, conf / name)
    shutil.copy2(registry, conf / "story_kb_registry.json")
    for name in ("font", "profile_art"):
        (conf / name).symlink_to(SOURCE / "config" / name, target_is_directory=True)
    for name in ("models_settings.json", "multimodal.json"):
        target = SOURCE / "config" / name
        if target.is_file():
            (conf / name).symlink_to(target)
    (app / "images").symlink_to(SOURCE / "images", target_is_directory=True)


def set_runtime_env(root: Path, story_root: Path) -> None:
    env = primary_env()
    shared = {key: os.environ.get(key) or env.get(key) for key in SHARED_ENV}
    # Inherited WebUI settings can include primary-only absolute data paths.
    # Keep system settings and the explicit shared service settings only.
    for key in list(os.environ):
        if key not in {"PATH", "HOME", "USER", "LANG", "TZ", "VIRTUAL_ENV", "SSL_CERT_FILE",
                       "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE"} and not key.startswith("LC_"):
            os.environ.pop(key, None)
    os.environ.update({key: str(value) for key, value in shared.items() if value})
    os.environ.update(
        QQBOT_INSTANCE="hsr",
        USER_DATA_ROOT=str(root / "data" / "users_store"),
        GROUP_DATA_ROOT=str(root / "data" / "groups_store"),
        STORY_KB_DATA_ROOT=str(story_root),
    )


def serve(app: Path, root: Path, story_root: Path, appid: str, secret: str, port: int) -> None:
    set_runtime_env(root, story_root)
    os.chdir(app)
    sys.path.insert(0, str(app))

    import nonebot
    from nonebot.adapters.qq import Adapter
    from lib.story_router import get_hsr_reader

    get_hsr_reader("hsr")

    nonebot.init(_env_file=(), driver="~fastapi+~httpx+~websockets",
                 host="127.0.0.1", port=port, log_level="INFO")
    driver = nonebot.get_driver()
    group_members = str(primary_env().get("HSR_QQ_GROUP_MEMBERS") or "").lower() in {"1", "true", "on"}
    driver.config.qq_bots = [{
        "id": appid, "secret": secret, "use_websocket": True,
        "intent": {"c2c_group_at_messages": True, "group_members": group_members,
                   "guilds": False, "guild_members": False,
                   "guild_message_reactions": False, "message_audit": False, "at_messages": False},
    }]
    driver.register_adapter(Adapter)
    if nonebot.load_plugin("plugins.qq_official") is None:
        raise RuntimeError("无法加载星穹铁道 Bot 的 QQ 官方插件")
    nonebot.run()


def main() -> None:
    appid, secret = credentials()
    validate_identity(appid)
    port = hsr_port()
    registry, story_root = story_release()
    root = prepare_state()
    with (root / "run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("星穹铁道 Bot 已经在运行") from None
        with TemporaryDirectory(prefix="app-", dir=root) as directory:
            app = Path(directory)
            prepare_code(app, root, registry)
            serve(app, root, story_root, appid, secret, port)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from None
