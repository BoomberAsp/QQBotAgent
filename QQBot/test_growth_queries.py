"""Host consent boundary, command independence, and real stdio MCP dispatch."""
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent import group_growth as growth, group_runtime, growth_judge as judge
from agent import growth_profiles as profiles, growth_queries as queries
from agent.group_commands import dispatch
from agent.group_state import GroupStore, identity_for, scope_for
from agent.inbound import InboundMessage
from services.bridge import current_call

FLAGS = dict(wallet=True, bond=True, gacha=True, judge=True, image=False)


@pytest.fixture
def group(tmp_path, monkeypatch):
    monkeypatch.setenv("USER_DATA_ROOT", str(tmp_path / "users"))
    store = GroupStore(tmp_path / "groups")
    view = InboundMessage("my-id", is_group=True, group_id="room", self_id="bot", platform="qq_official",
                          sender_name="小明", message_id="source", mentioned=True)
    scope = scope_for(view)
    store.identity(view)
    store.configure(scope, features=FLAGS)
    run = SimpleNamespace(growth_view=view, scope=scope, valid=lambda: True, autonomous=True,
                          tools={queries.MEMBER, queries.BOARD})
    monkeypatch.setattr(group_runtime, "get_store", lambda: store)
    monkeypatch.setattr(profiles, "schedule", lambda *_: None)
    token = group_runtime.current_group_run.set(run)

    def add(user, name, coins, *, other=None, **privacy):
        target = replace(other or view, user_id=user)
        room, actor = scope_for(target), identity_for(target)
        with store.db() as db:
            growth.observe_member(db, room, actor, name, "https://private-avatar.invalid")
            db.execute("UPDATE growth_members SET balance=?,earned=? WHERE scope=? AND actor=?",
                       (coins, coins + 2, room, actor))
            db.execute("INSERT INTO growth_bonds VALUES (?,?,?,?)", (room, actor, "assistant", coins + 30))
            if privacy:
                growth.update_visibility(db, room, actor, privacy)
        return actor

    try:
        actor = add(view.user_id, view.sender_name, 31415, wallet=False)
        yield store, run, actor, add
    finally:
        group_runtime.current_group_run.reset(token)


@pytest.mark.asyncio
async def test_self_only_commands_never_grant_agent_access(group):
    store, run, actor, add = group
    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="sent"))
    for metric, command in queries.COMMANDS.items():
        assert command in await queries.member_stats(metric)
    for command, value in [("/群币", "31415"), ("/群好感", "31445"), ("/我的淫乱度", "0.0")]:
        assert await dispatch(replace(run.growth_view, text=command), sender, "regular", store)
        assert value in sender.send_group_text.await_args.args[0]
    assert "31415" not in await queries.member_stats("群币")
    assert growth.visible_level(store, run.scope, actor, "assistant") is None
    assert "relationship_level" not in group_runtime._group_info("me", [], [], None, [])
    await profiles.send_profile(store, run.growth_view, sender, actor)
    assert "群币 --" in sender.send_group_text.await_args.args[0]
    assert await dispatch(replace(run.growth_view, text="/主页隐私 群币 显示"), sender, "regular", store)
    assert json.loads(await queries.member_stats("群币"))["累计群币"] == 31417
    assert await dispatch(replace(run.growth_view, text="/主页隐私 群币 隐藏"), sender, "regular", store)
    assert "无权" in await queries.member_stats("群币")
    with store.db() as db:
        assert not db.execute("SELECT 1 FROM growth_ledger").fetchone()
        assert not db.execute("SELECT 1 FROM growth_events").fetchone()


@pytest.mark.asyncio
async def test_target_is_scoped_and_each_stat_released_separately(group):
    store, run, actor, add = group
    add("u1", "同名", 23, level=True)
    add("u2", "同名", 32, exp=True)
    add("foreign", "别群", 999, other=replace(run.growth_view, group_id="elsewhere"))
    add("foreign", "别的机器人", 666, other=replace(run.growth_view, self_id="otherbot"))
    for nickname in ("同名", "别群", "别的机器人"):
        assert "请只 @" in await queries.member_stats("群币", nickname)
    run.growth_view = replace(run.growth_view, mentioned_ids=("u1", "u2"))
    assert "请只 @" in await queries.member_stats("群币")
    run.growth_view = replace(run.growth_view, mentioned_ids=("u1",))
    value = json.loads(await queries.member_stats("好感", "小明"))
    assert "好感等级" in value and "好感经验" not in value
    assert json.loads(await queries.member_stats("群币"))["群币余额"] == 23
    run.growth_view = replace(run.growth_view, mentioned_ids=("u2",))
    value = json.loads(await queries.member_stats("好感"))
    assert value["好感经验"] == 62 and "好感等级" not in value
    ranked = json.loads(await queries.leaderboard("好感"))["榜单成员"]
    assert ranked == [{"名次": 1, "昵称": "同名", "好感经验": 62}]
    assert "周期" in await queries.member_stats("群币", period="本月")
    assert "无效" in await queries.leaderboard("狗托")
    assert "无效" in await queries.leaderboard("好感", page=True)
    run.growth_view = replace(run.growth_view, group_id="elsewhere")
    assert "原群" in await queries.member_stats("群币")


@pytest.mark.asyncio
async def test_rank_pages_hide_rows_before_numbering_and_keep_manual_board(group):
    store, run, _, add = group
    for i in range(9):
        add(str(i), "成员" + str(i), 10 + i)
    for category in ("余额", "累计"):
        first = json.loads(await queries.leaderboard(category))
        second = json.loads(await queries.leaderboard(category, page=2))
        assert first["有下一页"] and not second["有下一页"]
        assert len(first["榜单成员"]) == 8 and len(second["榜单成员"]) == 1
        assert first["榜单成员"][0]["名次"] == 1 and first["榜单成员"][0]["昵称"] == "成员8"
        assert second["榜单成员"][0]["名次"] == 9
        assert profiles.scores(store, run.scope, category, "assistant")[0][1]["name"] == "小明"
        assert "小明" not in str(first) and "private-avatar" not in str(second)


@pytest.mark.asyncio
async def test_judge_visibility_does_not_override_exit_and_group_switches(group):
    store, run, actor, add = group
    shown = add("visible", "已公开", 3, judge=True)
    exited = add("exit", "已退出", 5, judge=True)
    with store.db() as db:
        db.execute("UPDATE growth_members SET judge_listed=0 WHERE actor=?", (exited,))
        day = judge.interval("今日")[0]
        for target in (actor, shown, exited):
            db.execute("INSERT INTO growth_judge_days VALUES (?,?,?,30,4,5)", (run.scope, target, day))
        assert len(judge.leaderboard(db, run.scope, "本周")) == 2
    board = json.loads(await queries.leaderboard("淫乱", period="近7天"))
    assert board["榜单成员"] == [{"名次": 1, "昵称": "已公开", "淫乱度": 50.5}]
    assert "无权" in await queries.member_stats("淫乱度")
    assert json.loads(await queries.member_stats("淫乱度", "已退出", "本月"))["淫乱度"] == 50.5
    store.configure(run.scope, features={})
    for field in queries.COMMANDS:
        assert "未开启" in await queries.member_stats(field)
    for category in ("余额", "累计", "好感", "收藏", "好运", "淫乱"):
        assert "未开启" in await queries.leaderboard(category)
    run.valid = lambda: False
    assert "原群" in await queries.member_stats("群币")


@pytest.mark.asyncio
async def test_draw_rank_requires_grant_and_gacha(group):
    store, run, actor, add = group
    cards = [{"kind": "character", "id": "unit", "rarity": 5}] * 50
    with store.db() as db:
        db.execute("INSERT INTO growth_draws(scope,actor,order_id,chance,result) VALUES (?,?,?,?,?)",
                   (run.scope, actor, "order", .05, json.dumps(cards)))
    for category in ("收藏", "好运"):
        assert not json.loads(await queries.leaderboard(category))["榜单成员"]
    with store.db() as db:
        growth.update_visibility(db, run.scope, actor, {"draws": True})
    for category in ("收藏", "好运"):
        assert json.loads(await queries.leaderboard(category))["榜单成员"][0]["昵称"] == "小明"
    store.configure(run.scope, features=dict(FLAGS, gacha=False))
    assert "未开启" in await queries.leaderboard("好运")


@pytest.mark.asyncio
async def test_wire_excludes_hidden_rows_and_rechecks_on_revoke(group):
    store, run, actor, add = group
    other = add("other", "可以看", 7)
    calls = []

    async def rpc(**payload):
        calls.append(payload)
        with store.db() as db:
            growth.update_visibility(db, run.scope, other, {"wallet": False})
        return {"昵称": "撤回前"}

    token = current_call.set(rpc)
    try:
        assert "无权" in await queries.member_stats("群币") and not calls
        assert "已丢弃" in await queries.leaderboard("余额")
        assert calls[0]["entries"] == [{"nickname": "可以看", "score": 7}]
        assert "31415" not in str(calls) and "private-avatar" not in str(calls)
    finally:
        current_call.reset(token)


def test_legacy_profile_cache_cannot_reveal_hidden_wallet(group, tmp_path):
    store, run, actor, _ = group
    meta = tmp_path / "render.json"
    info = growth.profile(store, run.scope, actor)
    meta.write_text(json.dumps({"version": 998, "style": profiles.render.PROFILE_RENDER_STYLE,
                               "stats": info["stat_labels"]}), "utf8")
    assert profiles._read_version(meta, info) < 0
    with store.db() as db:
        growth.update_visibility(db, run.scope, actor, {"wallet": True})
    assert profiles._read_version(meta, growth.profile(store, run.scope, actor)) == 998
    store.configure(run.scope, features=dict(FLAGS, wallet=False))
    assert profiles._read_version(meta, growth.profile(store, run.scope, actor)) < 0


def test_optional_tool_selection_keeps_authorized_growth_tools(group):
    from agent.tool_selection import select
    allowed = {queries.MEMBER, queries.BOARD, "get_time", *(f"other{i}" for i in range(9))}
    chosen = select(allowed, "今天几号，我的群币够上排行榜吗？", group[1])
    assert chosen == {queries.MEMBER, queries.BOARD, "get_time"}
    assert select(allowed - {queries.MEMBER}, "几点了，好感排名如何", group[1]) == {queries.BOARD, "get_time"}


@pytest.mark.asyncio
async def test_real_stdio_and_local_contract(group, monkeypatch):
    from agent.mcp_clients import install
    from copy import copy
    from lib.model_router import ModelRouter

    store, run, actor, add = group
    monkeypatch.delenv("QQBOT_INSTANCE", raising=False)
    monkeypatch.setenv("GROUP_DATA_ROOT", str(store.root))
    monkeypatch.setattr(ModelRouter, "_default_client", lambda self: Mock())
    from agent.turn import _tool_registry

    add("second", "小周", 75)
    registry = copy(_tool_registry)
    calls = [(queries.MEMBER, {"metric": "群币", "nickname": "小周"}),
             (queries.BOARD, {"category": "余额"}), (queries.MEMBER, {"metric": "好感"})]
    expected = [await registry.execute(name, args) for name, args in calls]
    assert "75" in expected[0] and "小周" in expected[1] and "无权" in expected[2]
    provider = next(p for p in install(Mock(), registry) if p.name == "growth")
    try:
        await provider.start()
        assert provider.ready
        assert not provider.valid_arguments(queries.MEMBER, {"metric": "群币", "actor": "other"})
        assert not provider.valid_arguments(queries.BOARD, {"category": "余额", "scope": "other"})
        for (name, args), body in zip(calls, expected):
            assert registry.provider_name(name) == "growth"
            actual = await registry.execute(name, args)
            if body.startswith("{"):
                assert json.loads(actual) == json.loads(body)
            else:
                assert actual == body
        run.tools.clear()
        assert "原群" in await registry.execute(queries.BOARD, {"category": "好感"})
    finally:
        await provider.stop()
