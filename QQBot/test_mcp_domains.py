"""Production contracts with real stdio workers, without QQ or live network calls."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from agent.mcp_clients import install


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("USER_DATA_ROOT", str(tmp_path / "users"))
    monkeypatch.setenv("GROUP_DATA_ROOT", str(tmp_path / "groups"))
    monkeypatch.setenv("WIKI_CACHE_DIR", str(tmp_path / "wiki"))
    monkeypatch.delenv("QQBOT_INSTANCE", raising=False)
    from lib.model_router import ModelRouter
    monkeypatch.setattr(ModelRouter, "_default_client", lambda self: Mock())
    from agent.turn import _build_tool_registry
    return _build_tool_registry()


def test_ark_web(registry):
    from tools.legacy_tools import compare_speed_probability

    async def run():
        providers = {p.name: p for p in install(Mock(), registry)}
        ark, web = providers["ark"], providers["web"]
        try:
            await asyncio.gather(ark.start(), web.start())
            assert ark.ready and web.ready
            args = dict(speed_1=210, speed_2=211)
            assert await registry.execute("compare_speed_probability", args) == compare_speed_probability(**args)
            assert "Invalid arguments" in await registry.execute("search_web", {"query": "hi", "group": False})
            assert "Invalid arguments" in await registry.execute("web_fetch", {"url": "x", "group": False})
            assert "HTTPS" in (await registry.execute("web_fetch", {"url": "http://localhost"})).upper()
            assert "Speed Error" in await registry.execute("calculate_speed", {"battle_data": "invalid"})
            assert "长期兑换码" in await ark._request("redeem_code", dict(
                scope="long_term", active=[], recent_expired=[], lt=[{"code": "foo"}], counts=[0, 0, 1]))
        finally:
            await asyncio.gather(ark.stop(), web.stop())
    asyncio.run(run())


def test_host_effects(monkeypatch, tmp_path):
    from agent.context import _current_group_id
    from agent.mcp_adapters import dispatch
    from tools import builtin_tools, card_renderer, character_detail

    async def run():
        archive = Mock(return_value="id")
        monkeypatch.setattr(builtin_tools, "_archive_tool_result", archive)
        rpc = AsyncMock(return_value=dict(text="page", archive=True, raw=None))
        token = _current_group_id.set("group")
        try:
            assert await dispatch("web_fetch", {"url": "url"}, None, rpc) == "pageid"
        finally:
            _current_group_id.reset(token)
        rpc.assert_awaited_once_with(url="url", group=True)
        archive.assert_called_once_with("web_fetch", "url", "page", None)
        monkeypatch.setattr(card_renderer, "_CARD_DIR", str(tmp_path))
        (tmp_path / "card.png").touch()
        send = AsyncMock(return_value=True)
        monkeypatch.setattr(character_detail, "_send_card_image", send)
        for filename in ("../card.png", "card.png"):
            await dispatch("character_detail", {}, None, AsyncMock(return_value=["text", filename]))
        send.assert_awaited_once()
    asyncio.run(run())
