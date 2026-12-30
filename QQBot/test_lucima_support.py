import asyncio
import json
from pathlib import Path

import httpx


def test_messages(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from webui import config_editor as editor
    from webui.model_probe import probe_model
    section = "LUCIMA_SUPPORT_MODEL"
    config = dict(api_base="https://example.org/apps/anthropic", api_key="private-fixture", model="qwen4-max")
    settings = tmp_path / "models.json"
    settings.write_text(json.dumps({section: config}))
    monkeypatch.setattr(editor, "MODELS_FILE", settings)
    assert config["api_key"] not in str(editor.models_read())
    assert "error" in editor.models_section_prepare(section, dict(config, api_base="https://new.example.org", api_key="***"))
    assert editor.models_section_prepare(section, dict(config, api_key="***"))["section_data"] == config

    def check(request):
        assert str(request.url) == config["api_base"] + "/v1/messages"
        assert request.headers["anthropic-version"] == "2023-06-01"
        assert request.headers["Authorization"] == "Bearer " + config["api_key"]
        assert json.loads(request.content)["model"] == "qwen4-max"
        return httpx.Response(200, json={"type": "message", "content": [{"type": "text", "text": "Hi"}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(check)) as client:
            assert (await probe_model(**config, section=section, client=client))["ok"]
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>"))) as client:
            assert not (await probe_model(**config, section=section, client=client))["ok"]
    asyncio.run(run())


def test_support_does_not_hide_existing_tools():
    from agent.tool_selection import select
    lucima = {"lucima_manual", "lucima_diagnose", "lucima_gear_match", "lucima_long", "lucima_account"}
    allowed = lucima | {"get_time", "get_weather", "search_web", "search_images"}
    assert lucima | {"search_web"} <= select(allowed, "查看 Lucima GitHub Releases 最新版本")
    for text in ("璐茜玛帮我查商店报价", "Lucima 装备推荐报错", "璐茜玛查一下这件装备"):
        assert lucima <= select(allowed, text) <= allowed
        assert "lucima_diagnose" not in select(allowed - {"lucima_diagnose"}, text)


def test_snapshot(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "lucima-support"))
    import snapshot
    assert snapshot.allowed("backend/tasks.py", "lucima")
    assert not snapshot.allowed("QQBot/config/models_settings.json", "bridge")
    assert not snapshot.allowed("backend/settings.json", "lucima")
    assert not snapshot.allowed("backend/../credentials.py", "lucima")
    assert snapshot.SECRET.search('api_key = "example"')
