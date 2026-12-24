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
    from copy import copy
    from agent.turn import _tool_registry
    return copy(_tool_registry)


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


def test_one_shot_and_expiry(monkeypatch, tmp_path):
    from services import resources
    monkeypatch.setenv("QQBOT_MCP_RESOURCES", str(tmp_path))
    for case in ("ok", "expired", "other"):
        with resources.grant(tmp_path, "read_file", [("test.txt", b"hello")]) as ticket:
            if case == "ok":
                assert resources.consume("read_file", ticket)[0].read_bytes() == b"hello"
            elif case == "expired":
                with monkeypatch.context() as patch:
                    patch.setattr(resources.time, "monotonic", lambda: float("inf"))
                    with pytest.raises(ValueError):
                        resources.consume("read_file", ticket)
            else:
                with pytest.raises(ValueError):
                    resources.consume("summarize_pdf", ticket)
            with pytest.raises(FileNotFoundError):
                resources.consume("read_file", ticket)
        assert not list(tmp_path.iterdir())


def test_document_media(registry, tmp_path):
    from agent.context import _current_user_workspace
    from agent.group_runtime import GroupRun, current_group_run
    from services.bridge import generation_valid

    async def run():
        providers = {p.name: p for p in install(Mock(), registry)}
        docs, media = providers["document"], providers["media"]
        try:
            await asyncio.gather(docs.start(), media.start())
            assert docs.ready and media.ready
            assert not docs.valid_arguments("read_file", {"ticket": "secret"})
            assert not media.valid_arguments("find_image_source", {"target": "https://invalid"})
            assert "编号" in await registry.execute("discover_images", {"candidate_id": "foreign"})
            assert "图片" in await registry.execute("find_image_source", {})
            assert "关键词" in await registry.execute("search_images", {"query": ""})
            assert "Error" in await media._request("find_image_source", dict(
                action="search", ticket="0"*48, target=""))

            async def member(user):
                workspace = tmp_path / user
                folder = workspace / "uploads"
                folder.mkdir(parents=True)
                path = folder / "doc.txt"
                path.write_text("secret-" + user)
                _current_user_workspace.set(str(workspace))
                read = lambda f: registry.execute("read_file", {"file_path": f})
                assert "secret-" + user in await read("uploads/doc.txt")
                assert "secret-" not in await read("../other/uploads/doc.txt")
                generation_valid.set(lambda: False)
                assert "失效" in await read("uploads/doc.txt")
                generation_valid.set(None)
                group = GroupRun("test", "", [], "", {"read_file"}, lambda: True, actor=user)
                group.document_paths[user] = path
                current_group_run.set(group)
                assert "secret-" not in await read(str(path))
                assert "secret-" not in await read("b" if user == "a" else "a")
                assert "secret-" + user in await read(user)
                group.valid = lambda: False
                assert "secret-" not in await read(user)
            await asyncio.gather(member("a"), member("b"))
        finally:
            await asyncio.gather(docs.stop(), media.stop())
    asyncio.run(run())


def test_media_network_fixture(monkeypatch):
    """Exercise both upstream result shapes with no requests leaving the process."""
    from services import media
    from lib import media_download
    from agent import pixiv_search

    async def run():
        monkeypatch.setattr(media, "image_results", lambda *_: ([{"title": "test"}], 1))
        result = await media.execute("search_images", dict(query="cats", test_mode=False, pixiv=None))
        assert result == {"results": [{"title": "test"}], "missing": 1}
        monkeypatch.setattr(pixiv_search, "search", AsyncMock(return_value=pixiv_search.Results([], 2, 0, "")))
        result = await media.execute("search_images", dict(
            query="cats", pixiv=pixiv_search.Filters().summary(), limit=1))
        assert result["scanned"] == 2
        monkeypatch.setattr(media_download, "read_source_page", AsyncMock(return_value=(
            b'<img src="https://img.example.org/cat.png">', "text/html", "https://example.org")))
        args = dict(url="https://example.org", pages=[], images=[], site="")
        result = await media.execute("discover_images", args)
        assert result["urls"] == ["https://img.example.org/cat.png"]
        result = await media.execute("discover_images", dict(args, images=["img.example.org"]))
        assert result["urls"] == []
    asyncio.run(run())
