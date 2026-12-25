"""Initialize the support slot on the bot host, without exporting credentials."""
import asyncio
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "QQBot")]
from webui import config_editor as editor
from webui.model_probe import probe_model


async def main():
    os.umask(0o077)
    section = "LUCIMA_SUPPORT_MODEL"
    path = editor.MODELS_FILE
    original = path.read_bytes()
    settings = json.loads(original)
    if section in settings:
        print("Support section already exists. Manage it in WebUI.")
        return
    source = settings["MULTIMODAL_MODEL"]
    host = "token-plan.cn-beijing.maas.aliyuncs.com"
    if source["model"] != "qwen4-max" or urlsplit(source["api_base"]).hostname != host:
        sys.exit("Please select the support model in WebUI.")
    config = dict(model="qwen4-max", api_base=f"https://{host}/apps/anthropic",
                  api_key=source["api_key"])
    prepared = editor.models_section_prepare(section, config)
    if not prepared.get("ok"):
        sys.exit("Invalid support settings")
    probe = await probe_model(**config, section=section)
    print("Messages probe", probe["status"], probe["elapsed_ms"])
    if not probe["ok"] or path.read_bytes() != original:
        sys.exit("Probe failed or settings changed, skipping write.")
    if not editor.models_section_commit(prepared["prepared_full"]).get("ok"):
        sys.exit("Save failed")
    print("Configured support slot", config["model"])


if __name__ == "__main__":
    asyncio.run(main())
