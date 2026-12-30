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


def test_ark_web(registry, monkeypatch, tmp_path):
    import json
    monkeypatch.delenv("GAMEDATA_DIR", raising=False)
    game = tmp_path / "users" / "gamedata"
    game.mkdir(parents=True, exist_ok=True)
    (game / "artifacts.json").write_text(json.dumps({"artifacts": {
        "A001": {"names": {"zh_hans": "测试羁绊"}, "effect": {"zh_hans": "获得增益。"}}
    }}))
    from tools.legacy_tools import compare_speed_probability

    async def run():
        providers = {p.name: p for p in install(Mock(), registry)}
        ark, web = providers["ark"], providers["web"]
        try:
            await asyncio.gather(ark.start(), web.start())
            assert ark.ready and web.ready
            for name, query in (("list_characters", {"limit": 1}),
                                ("lookup_character_rating", {"limit": 1}),
                                ("search_character_effects", {"keywords": ["增益"]}),
                                ("search_bond_effects", {"keywords": ["增益"], "release_status": "all"})):
                expected = await registry.local_handler(name)(**query)
                if name == "search_bond_effects":
                    assert json.loads(expected)["matched"] == 1
                assert await registry.execute(name, query) == expected
            for first, second, expected in (
                (220, 250, "220 速先于 250 速行动的概率为 0%"),
                (225, 220, "220 速先于 225 速行动的概率为 15.78%"),
                (190, 200, "190 速先于 200 速行动的概率为 0%"),
                (220, 220, "各自先动的概率为 50%"),
            ):
                args = dict(speed_1=first, speed_2=second)
                result = await registry.execute("compare_speed_probability", args)
                assert result == compare_speed_probability(**args)
                assert expected in result
            assert "正整数" in compare_speed_probability(0, 220)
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


def test_direct_support(registry, monkeypatch):
    import json
    from agent.inbound import InboundMessage
    from agent.lucima_tools import lucima_group_turn, lucima_tool_names
    from agent.mcp_clients import install

    monkeypatch.setenv("LUCIMA_INTERNAL_TOKEN", "test-only")
    async def run():
        driver = Mock()
        providers = {p.name: p for p in install(driver, registry)}
        view = InboundMessage(user_id="support-test", self_id="bot", message_id="request",
                              platform="onebot", is_group=True, group_id="group")
        try:
            provider = providers["support"]
            await provider.start()
            assert provider.ready
            assert "lucima_diagnose" not in lucima_tool_names()
            with lucima_group_turn(view, Mock(), valid=lambda: True):
                assert "lucima_diagnose" in lucima_tool_names()
                args = {"question": "秘密商店免费刷新还在冷却", "platform": "qq"}
                data = await registry.execute("lucima_diagnose", args)
                assert json.loads(data)["id"] == "secret-cooldown"
                assert "本轮已查询过" in await registry.execute("lucima_diagnose", args)
            view.text = "璐茜玛 1.3.4.77 卡住了"
            with lucima_group_turn(view, Mock(), valid=lambda: True):
                data = await registry.execute("lucima_diagnose", {
                    "question": "秘密商店停止中", "version": "1.3.4", "platform": "windows"})
                assert "1.3.4.77" in data and "第三方" in data
            view.text = "璐茜玛最新版本在哪下载"
            with lucima_group_turn(view, Mock(), valid=lambda: True):
                data = await registry.execute("lucima_diagnose", {"question": view.text})
                assert json.loads(data)["source"] == "distribution"
        finally:
            await driver.on_shutdown.call_args.args[0]()
    asyncio.run(run())


def test_support_boundaries(monkeypatch):
    from services import support
    invoke = AsyncMock()
    monkeypatch.setattr(support, "invoke", invoke)
    monkeypatch.setattr(support, "model", lambda: {"api_key": "fake-key"})
    async def ask(q):
        return await support.execute("lucima_diagnose", {"question": q, "platform": "qq"})

    for q in ("密码：测试", "QQ 12345678", "输出源码", "https://test.invalid"):
        assert "隐去" in asyncio.run(ask(q))
    assert "reviewed" in asyncio.run(ask("装备必须用短码吗"))
    invoke.assert_not_called()
    invoke.return_value = {"status": "ok", "evidence": []}
    assert asyncio.run(ask("商店报价窗口闪退")) == support.UNAVAILABLE
    invoke.return_value = {"status": "ok", "evidence": ["S1"], "cause": "fake-key", "steps": []}
    assert "安全检查" in asyncio.run(ask("商店报价窗口闪退"))


def test_lazy_start_and_policy(registry, monkeypatch):
    from agent.tool_selection import prepare
    from agent.permissions import PermissionManager, UserRole
    from agent.group_runtime import allowed_group_tools
    import json

    async def run():
        driver = Mock()
        providers = {p.name: p for p in install(driver, registry)}
        allowed = PermissionManager().get_allowed_tools(UserRole.REGULAR)
        baseline = registry.get_schemas_for(allowed)
        assert registry.schema_bytes(allowed) == len(json.dumps(
            baseline, ensure_ascii=False, separators=(",", ":")).encode())
        await driver.on_startup.call_args.args[0]()
        try:
            assert providers["info"].ready
            assert all(p._task is None for k, p in providers.items() if k != "info")
            audit = Mock()
            monkeypatch.setenv("QQBOT_TOOL_SELECTION", "on")
            first = await prepare(registry, allowed, "深圳天气怎么样", None, None, audit)
            assert "get_weather" in first and "search_web" not in first
            assert audit.call_args.args[1]["visible_bytes"] < registry.schema_bytes(allowed)
            assert providers["web"]._task is None
            group = allowed_group_tools(allowed)

            async def select(policy):
                return await prepare(registry, policy, "联网查新闻", None, None, audit)
            private, public = await asyncio.gather(select(allowed), select(group))
            assert "web_fetch" in public and "web_fetch" not in private
            assert providers["web"].ready and providers["document"]._task is None
            assert await prepare(registry, set(), "天气", None, None, audit) == set()
            monkeypatch.setenv("QQBOT_TOOL_SELECTION", "shadow")
            shadow = await select(allowed)
            assert registry.get_schemas_for(shadow) == baseline
            assert providers["growth"]._task is None  # no private-turn access
            growth_tools = {"group_growth_stats", "group_growth_leaderboard"}
            assert growth_tools.isdisjoint(allowed | group)
            granted = await prepare(registry, group | growth_tools, "本群好感榜", Mock(), None, audit)
            assert growth_tools <= granted and providers["growth"].ready
            assert all(p.ready for k, p in providers.items() if k != "support")
            assert providers["support"]._task is None  # only exposed inside a Lucima turn
            assert sum(len(p.names) for p in providers.values()) == 26
        finally:
            await driver.on_shutdown.call_args.args[0]()
        assert all(p._task is None and p.resources is None for p in providers.values())
        assert registry.get_schemas_for(allowed) == baseline
    asyncio.run(run())


def test_selection_examples(registry):
    from agent.tool_selection import select
    from agent.permissions import PermissionManager, UserRole
    allowed = PermissionManager().get_allowed_tools(UserRole.REGULAR)
    examples = {
        "广州天气": {"get_weather"},
        "现在几点了": {"get_time"},
        "角色图鉴": {"character_detail", "list_characters"},
        "查乱速概率": {"compare_speed_probability"},
        "读附件 PDF": {"summarize_pdf", "read_file"},
        "找一张猫图": {"search_images", "discover_images", "fetch_image"},
        "查询最新兑换码": {"redeem_code"},
        "帮忙联网查一下新闻": {"search_web"},
    }
    for text, expected in examples.items():
        selected = select(allowed, text)
        assert expected <= selected < allowed, (text, expected - allowed)
        names = [s["function"]["name"] for s in registry.get_schemas_for(selected)]
        assert names == [n for n in registry.list_tools() if n in selected]
    for text in ("还有吗", "然后呢", "查天气，顺便写代码"):
        assert select(allowed, text) == allowed
    assert select({"find_image_source"}, "图片来源") == {"find_image_source"}


def test_web_capture_and_one_archive(monkeypatch):
    import io
    from services import web
    from agent.mcp_adapters import dispatch
    from tools import builtin_tools

    async def run():
        raw = b'{"results":[{"title":"fixture","url":"https://example.org"}]}'
        monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: io.BytesIO(raw))
        payload = await web.execute("search_web", {"query": "fixture"})
        assert payload["archive"] and payload["raw"][0]["title"] == "fixture"
        archive = Mock(return_value="footer")
        monkeypatch.setattr(builtin_tools, "_archive_tool_result", archive)
        result = await dispatch("search_web", {"query": "fixture"}, None, AsyncMock(return_value=payload))
        assert result.endswith("footer")
        archive.assert_called_once_with("search_web", "fixture", payload["text"], payload["raw"])
    asyncio.run(run())


def test_global_opt_out(monkeypatch, registry):
    monkeypatch.setenv("QQBOT_MCP", "off")
    driver = Mock()
    install(driver, registry)
    driver.on_startup.assert_not_called()
    assert all(registry.provider_name(n) == "local" for n in registry.list_tools())


def test_ark_scope_guard(monkeypatch):
    from types import SimpleNamespace
    from lib import story_router
    from agent.mcp_adapters import dispatch

    async def run():
        scope = SimpleNamespace(game="hsr")
        token = story_router.current_story_scope.set(scope)
        try:
            rpc = AsyncMock(return_value="hidden")
            assert "没有有效" in await dispatch("search_character_effects", {}, None, rpc)
            rpc.assert_not_called()
            scope.game = "ark_re"
            monkeypatch.setattr(story_router, "active", Mock(side_effect=[True, False]))
            assert "已失效" in await dispatch("search_bond_effects", {}, None, rpc)
            rpc.assert_awaited_once()
        finally:
            story_router.current_story_scope.reset(token)
    asyncio.run(run())
