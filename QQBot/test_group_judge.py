"""No real credentials, messages or network required."""
import asyncio
import json
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from agent import group_growth as growth, group_judge as judge, growth_judge as stats
from agent import growth_policy, growth_profiles, judge_metrics, judge_model as model
from agent.group_commands import dispatch
from agent.group_service import GroupService
from agent.group_state import GroupStore, identity_for, scope_for
from agent.inbound import InboundMessage


@pytest.fixture
def group(tmp_path, monkeypatch):
    monkeypatch.setenv("USER_DATA_ROOT", str(tmp_path / "users"))
    store = GroupStore(tmp_path / "g")
    view = InboundMessage("u", is_group=True, group_id="g", self_id="bot", platform="qq_official",
                          sender_name="小林", message_id="a", text="上文", mentioned=True)
    scope = scope_for(view)
    store.identity(view)
    store.configure(scope, features={"judge": True, "image": False, "bond": True})
    return store, scope, view, identity_for(view)


@pytest.mark.asyncio
async def test_admin_toggle_and_board_fit_official_keyboard(group, monkeypatch):
    from agent.group_commands import panel
    from lib.button_spec import validate

    store, scope, view, actor = group
    service = GroupService(store, personas=object())
    monkeypatch.setattr(model, "api_key", lambda: "")
    sender = SimpleNamespace(send_group_keyboard=AsyncMock(return_value="sent"),
                             send_group_text=AsyncMock(return_value="sent"))
    state = store.configure(scope, features={"image": False})
    card = panel(service, scope, actor, "admin", state)
    assert not validate(card.rows)
    action = next(b for row in card.rows for b in row if b.label == "开启淫乱榜")
    assert await dispatch(replace(view, text=action.data), sender, "regular", store)
    assert "权限" in sender.send_group_text.await_args.args[0]
    assert not store.group(scope)["config"]["features"].get("judge")
    assert await dispatch(replace(view, text=action.data), sender, "admin", store)
    assert "缺少百炼凭据" in sender.send_group_text.await_args.args[0]
    assert store.group(scope)["config"]["features"]["judge"]
    assert await dispatch(replace(view, text="/淫乱榜"), sender, "regular", store)
    assert not validate(sender.send_group_keyboard.await_args.args[1])
    assert await dispatch(replace(view, text="/群功能 淫乱榜 关", actor_role="owner"), sender, "regular", store)
    assert not store.group(scope)["config"]["features"]["judge"]


def test_merge_filter_and_quote():
    buf = judge.Buffer()

    def push(user, t, text, quote="", day="2026-12-20"):
        buf.push(user, str(t), text, quote, t, day)

    push("A", 0, "Ａ b")
    push("A", 1, "ab")
    push("A", 9, "补一句")
    push("B", 10, "ab")
    push("A", 11, "再补")
    push("A", 27, "间隔太久")
    push("A", 29, "跨日", day="2026-12-21")
    push("A", 30, "https://example.org/a")
    push("A", 31, "<@123456> @名字 1000001")
    assert not buf.ready(299) and buf.ready(300)
    first, cases = buf.take()
    assert [item.text for item in first] == ["A b\n补一句", "ab", "再补", "间隔太久", "跨日"]
    assert cases[0][0] == "" and "间隔太久" not in cases[1][0]
    push("B", 32, "接梗", "9")
    push("A", 33, "AB")
    assert buf.take()[1][0][0].startswith("引用 A b\n补一句")
    assert not buf.pending
    push("A", 121, "AB")
    assert len(buf.pending) == 1


def test_volume_and_size_triggers():
    buf = judge.Buffer()
    for i in range(12):
        buf.push(str(i), str(i), "短句", "", 0, "d")
        assert buf.ready(0) == (i == 11)
    assert buf.trigger(0) == "segments"
    assert len(buf.take()[0]) == 12
    for i in range(3):
        buf.push(str(i), str(i), "文"*500, "", 20, "d")
    assert buf.ready(20)
    assert buf.trigger(20) == "length"
    assert len(buf.take()[0]) == 3


def detailed(kind="initiative", joke=.95):
    return {"joke": {"noul": joke}, "kind": {"choice": kind},
            "intensity": {"probabilities": {"0": 0, "1": 0, "2": .5, "3": .5, "4": 0}}}


def test_gates_and_bad_probabilities():
    assert model.points(detailed()) == 4.5
    assert model.points(detailed("followup")) == 4.5
    for kind in ("reference", "excluded", "normal", "uncertain"):
        assert model.points(detailed(kind)) == 0
    assert model.points(detailed(joke=.949)) == 0
    malformed = detailed()
    malformed["intensity"]["probabilities"]["0"] = float("nan")
    with pytest.raises(ValueError):
        model.points(malformed)


@pytest.mark.asyncio
async def test_real_payload_batch_then_only_candidates(monkeypatch):
    calls = []

    async def fake(client, url, *, json):
        assert url == model.URL
        calls.append(json)
        answer = {"m2": {"noul": .50}, "m1": {"noul": .49}} if len(calls) == 1 else detailed()
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"model": model.MODEL, "answers": answer})

    monkeypatch.setattr(model.httpx.AsyncClient, "post", fake)
    monkeypatch.setattr(model, "api_key", lambda: "unit-test")
    assert await model.evaluate([("", "第一条"), ("语境", "第二条")], lambda: True) == [0, 4.5]
    assert len(calls) == 2
    assert calls[0]["questions"]["m2"]["instructions"]["前文"] == "语境"
    assert calls[1]["state"] == {"前文": "语境", "目标消息": "第二条"}
    assert await model.evaluate([("", "停用")], lambda: False) == [None]
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_invalid_model_result_retries_without_scoring(monkeypatch):
    post = AsyncMock(return_value=httpx.Response(200, request=httpx.Request("POST", model.URL),
                                                 json={"model": model.MODEL, "answers": {}}))
    monkeypatch.setattr(model, "api_key", lambda: "unit-test")
    monkeypatch.setattr(model.httpx.AsyncClient, "post", post)
    monkeypatch.setattr(model.asyncio, "sleep", AsyncMock())
    assert await model.evaluate([("", "内容")], lambda: True) == [None]
    assert post.await_count == 3


def test_does_not_forward_other_provider_or_token_plan_keys(monkeypatch):
    from lib import media_gen
    monkeypatch.delenv("QQBOT_JUDGE_API_KEY", raising=False)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-sp-test")
    monkeypatch.setattr(media_gen, "_load_section",
                        lambda _: {"api_base": "https://dashscope.aliyuncs.com.example.org", "api_key": "other"})
    assert model.api_key() == ""
    monkeypatch.setattr(media_gen, "_load_section",
                        lambda _: {"api_base": "https://dashscope.aliyuncs.com/v1", "api_key": "test"})
    assert model.api_key() == "test"


@pytest.mark.asyncio
async def test_real_worker_timer_and_receive_policy(group, monkeypatch):
    store, scope, view, actor = group
    config = store.group(scope)["config"]
    ran = asyncio.Event()
    calls = []

    async def evaluate(cases, allowed, *, batch=None):
        calls.append(cases)
        assert allowed()
        ran.set()
        return [3] * len(cases)

    monkeypatch.setattr(model, "evaluate", evaluate)
    monkeypatch.setattr(judge, "INTERVAL", .03)
    for ignored in (replace(view, mentioned=False), replace(view, text="/群签到"),
                    replace(view, author_is_bot=True), replace(view, is_group=False)):
        judge.observe(store, ignored, config)
    key = (str(store.path), scope, config["judge_epoch"])
    assert key not in judge._workers
    judge.observe(store, view, config)
    judge.observe(store, replace(view, text="补充", message_id="b"), config)
    judge.observe(store, replace(view, text="补 充", message_id="c"), config)
    worker = judge._workers[key].task
    try:
        assert not calls
        await asyncio.wait_for(ran.wait(), 2)
        assert calls == [[("", "上文\n补充")]]
        with store.db() as db:
            assert stats.personal(db, scope, actor) == stats.Stats(1, 1, 3)
            assert not stats.leaderboard(db, scope, "本周")
            assert "上文" not in "\n".join(db.iterdump())
        ops = judge_metrics.snapshot(store, scope, "今日")["operations"]
        assert ops["triggers"] == {"timer": 1}
        assert ops["segments"] == ops["merged"] == ops["duplicates"] == 1
        assert ops["completed"] == ops["hits"] == 1
        assert ops["recent"][0]["wait_ms"] >= 29
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
    assert key not in judge._workers


@pytest.mark.asyncio
async def test_metric_failure_does_not_drop_scores_or_stop_next_batch(group, monkeypatch):
    store, scope, view, actor = group
    config = store.group(scope)["config"]
    monkeypatch.setattr(judge, "MAX_BATCH", 1)
    monkeypatch.setattr(judge, "CONTEXT_SECONDS", 0)
    monkeypatch.setattr(model, "evaluate", AsyncMock(return_value=[2]))
    save = judge_metrics.save
    saved = []

    def flaky(store, scope, epoch, batch):
        saved.append(batch)
        if len(saved) == 1:
            raise OSError("unavailable")
        save(store, scope, epoch, batch)

    monkeypatch.setattr(judge_metrics, "save", flaky)
    judge.observe(store, view, config)
    judge.observe(store, replace(view, user_id="other", message_id="b", text="另一段"), config)
    key = (str(store.path), scope, config["judge_epoch"])
    await asyncio.wait_for(judge._workers[key].task, 2)
    data = judge_metrics.snapshot(store, scope, "今日")
    assert data["scores"]["samples"] == data["scores"]["hits"] == 2
    assert data["operations"]["triggers"] == {"segments": 1}
    assert len(saved) == 2 and key not in judge._workers


@pytest.mark.asyncio
async def test_full_mode_inflight_disable_and_reenable(group, monkeypatch):
    store, scope, view, actor = group
    config = store.configure(scope, receive_all=True)["config"]
    service = GroupService(store, personas=object())
    done = asyncio.Event()

    async def evaluate(cases, allowed, *, batch=None):
        assert allowed() and len(cases) == 2
        for setting in (False, True):
            service.patch(scope, {"features": {"judge": setting}}, actor, "group_or_bot")
        assert not allowed()
        done.set()
        return [10, 10]

    monkeypatch.setattr(model, "evaluate", evaluate)
    monkeypatch.setattr(judge, "MAX_BATCH", 2)
    for user in ("a", "b"):
        judge.observe(store, replace(view, user_id=user, message_id=user, mentioned=False), config)
    worker = judge._workers[(str(store.path), scope, config["judge_epoch"])].task
    try:
        await asyncio.wait_for(done.wait(), 2)
        with store.db() as db:
            assert not db.execute("SELECT 1 FROM growth_judge_days").fetchone()
            assert not db.execute("SELECT 1 FROM growth_judge_batches").fetchone()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


def test_scope_isolation_membership_threshold_and_persistence(group):
    store, scope, view, actor = group
    epoch = store.group(scope)["config"]["judge_epoch"]
    day = str(growth_policy.day_at())
    other = scope_for(replace(view, self_id="other"))
    store.configure(other, features={"judge": True})
    stats.record(store, scope, epoch, [(actor, day, 0)] * 30 + [(actor, day, 10)] * 2)
    with store.db() as db:
        assert stats.leaderboard(db, scope, "今日") == []
        assert stats.personal(db, other, actor).samples == 0
    stats.record(store, scope, epoch, [(actor, day, 1)])
    store = GroupStore(store.root)
    with store.db() as db:
        assert stats.leaderboard(db, scope, "今日")[0][3] == stats.Stats(33, 3, 21)
        assert stats.leaderboard(db, other, "今日") == []
    service = GroupService(store, personas=object())
    service.observe(scope, "removed", 10)
    service.observe(scope, "added", 20)
    stats.record(store, scope, epoch, [(actor, day, 10)])
    with store.db() as db:
        assert stats.personal(db, scope, actor).samples == 33


def test_display_scores_are_monotone_and_keep_progress_separate():
    values = [stats.Stats(80, 3, x) for x in (0, .5, 3, 10, 20, 30, 300, 800)]
    assert all(a.score < b.score for a, b in zip(values, values[1:]))
    assert values[0].score == 0 and values[-1].score < 100
    assert values[3].raw_score == 1 and values[3].score == 50.5
    few_hits = stats.Stats(30, 1, 8)
    assert not few_hits.qualified and "还差 2 段命中" in few_hits.progress("本周", True)
    assert "已退出" in few_hits.progress("本周", False)
    assert "已结算" in few_hits.progress("上周", True)


def test_beijing_periods():
    when = datetime(2026, 12, 21, 0, 1, tzinfo=growth.LOCAL_TIME).timestamp()
    assert stats.interval("近7天", when) == ("2026-12-15", "2026-12-21")
    assert stats.interval("上周", when) == ("2026-12-14", "2026-12-20")
    assert stats.interval("本周", when) == ("2026-12-21", "2026-12-21")
    assert stats.interval("本月", when) == ("2026-12-01", "2026-12-21")
    assert stats.interval("今日", when-65) == ("2026-12-20", "2026-12-20")


@pytest.mark.asyncio
async def test_membership_and_privacy_are_independent(group, monkeypatch):
    store, scope, view, actor = group
    monkeypatch.setattr(growth_profiles, "schedule", lambda *a: None)
    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="sent"))
    epoch = store.group(scope)["config"]["judge_epoch"]
    day = str(growth_policy.day_at())

    async def command(text):
        assert await dispatch(replace(view, text=text), sender, "regular", store)
        return sender.send_group_text.await_args.args[0]

    growth_profiles.observe(store, view)
    stats.record(store, scope, epoch, [(actor, day, 6)]*29)
    reply = await command("/淫乱榜")
    assert "小林" not in reply and "暂未达标" in reply and "/淫乱榜 退出" in reply
    assert "小林" not in await command("/群榜 淫乱度")
    assert "还差 1 段有效发言" in await command("/我的淫乱度 近7天")
    rules = await command("/淫乱榜 规则")
    assert "公开查分" in rules and "30 段" in rules and "3 段" in rules
    assert "近7天" in await command("/淫乱榜 近七天")
    stats.record(store, scope, epoch, [(actor, day, 6)])
    assert "小林 · 98.3" in await command("/排行榜 淫乱")
    assert "98.3" in await command("/我的淫乱度 今日")
    assert "本周淫乱度 --" in await command("/主页")
    await command("/主页隐私 淫乱度 显示")
    assert "已退出" in await command("/淫乱榜 退出")
    stats.record(store, scope, epoch, [(actor, day, 0)])
    assert "小林" not in await command("/淫乱榜")
    assert "本周淫乱度 98.2" in await command("/主页")
    await command("/主页隐私 淫乱度 隐藏")
    assert "本周淫乱度 --" in await command("/主页")
    await command("/淫乱榜 加入")
    assert "小林 · 98.2" in await command("/淫乱榜")
    store.configure(scope, features={"judge": False})
    assert "未开启" in await command("/群榜 淫乱")
    assert "已退出" in await command("/淫乱榜 退出")
    assert "未开启" in await command("/淫乱榜 加入")


@pytest.mark.asyncio
async def test_upgrade_lists_existing_scores_once_and_preserves_later_exits(group):
    store, scope, view, actor = group
    previous = stats.interval("上周")[1]
    today = str(growth_policy.day_at())
    other = scope_for(replace(view, group_id="another"))
    store.configure(other, features={"judge": False})
    # Recreate the former schema and a mix of old opt-in flags.
    with store.db() as db:
        db.execute("DELETE FROM meta WHERE key='judge_default_listed_v1'")
        db.execute("ALTER TABLE growth_members DROP COLUMN judge_listed")
        db.execute("ALTER TABLE growth_members ADD COLUMN judge_listed INTEGER NOT NULL DEFAULT 0")
        for who, listed in ((actor, 0), ("joined", 1)):
            db.execute("INSERT INTO growth_members(scope,actor,judge_listed) VALUES (?,?,?)",
                       (scope, who, listed))
            db.execute("INSERT INTO growth_judge_days VALUES (?,?,?,40,4,20)", (scope, who, previous))
        db.execute("INSERT INTO growth_members(scope,actor) VALUES (?,?)", (other, actor))
        growth.update_visibility(db, scope, actor, {"exp": True})
    store = GroupStore(store.root)
    assert not store.group(other)["config"]["features"]["judge"]
    assert growth.profile(store, scope, actor)["visibility"] == {"judge": False, "level": False, "exp": True, "wallet": True, "draws": False}
    with store.db() as db:
        assert {row[0] for row in stats.leaderboard(db, scope, "上周")} == {actor, "joined"}
        assert stats.personal(db, scope, actor, "上周") == stats.Stats(40, 4, 20)
        assert growth._member(db, scope, "new")["judge_listed"] == 1
        assert growth._member(db, other, actor)["judge_listed"] == 1

    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="sent"))
    await dispatch(replace(view, text="/淫乱榜 退出"), sender, "regular", store)
    store.configure(scope, features={"judge": False})
    store = GroupStore(store.root)
    config = store.configure(scope, features={"judge": True, "image": False})["config"]
    stats.record(store, scope, config["judge_epoch"], [(actor, today, 6)] * 30)
    store = GroupStore(store.root)
    with store.db() as db:
        assert [row[0] for row in stats.leaderboard(db, scope, "上周")] == ["joined"]
        assert stats.leaderboard(db, scope, "本周") == []
        assert stats.personal(db, scope, actor).samples == 30
        assert growth._member(db, other, actor)["judge_listed"] == 1
    await dispatch(replace(view, text="/淫乱榜 加入"), sender, "regular", store)
    with store.db() as db:
        assert len(stats.leaderboard(db, scope, "上周")) == 2
        assert stats.leaderboard(db, scope, "本周")[0][0] == actor


@pytest.mark.asyncio
async def test_default_buttons_opt_out_and_view_without_rejoining(group):
    from lib.button_spec import validate

    store, scope, view, actor = group
    sender = SimpleNamespace(send_group_keyboard=AsyncMock(return_value="sent"))

    async def buttons(text):
        assert await dispatch(replace(view, text=text), sender, "regular", store)
        reply = sender.send_group_keyboard.await_args
        assert not validate(reply.args[1])
        return [b.data for row in reply.args[1] for b in row]

    assert "/淫乱榜" in await buttons("/群榜")
    assert {"/淫乱榜 退出", "/淫乱榜 规则", "/淫乱榜 近7天", "/我的淫乱度 本周"} <= set(await buttons("/淫乱榜"))
    assert "/淫乱榜 退出" in await buttons("/我的淫乱度")
    assert "/淫乱榜 加入" in await buttons("/淫乱榜 退出")
    assert "/淫乱榜 加入" in await buttons("/群榜 淫乱 本月")
    assert "/淫乱榜 加入" in await buttons("/我的淫乱度 上周")
    with store.db() as db:
        assert not growth._member(db, scope, actor)["judge_listed"]
    assert "/淫乱榜 退出" in await buttons("/淫乱榜 加入")
    store.configure(scope, features={"judge": False})
    assert "/淫乱榜" not in await buttons("/群榜")


@pytest.mark.asyncio
async def test_hidden_stats_never_reuse_visible_wall(group, monkeypatch):
    store, scope, view, actor = group
    store.configure(scope, features={"judge": True, "image": True, "bond": True})
    growth.reward(store, view, "checkin")
    with store.db() as db:
        growth.update_visibility(db, scope, actor, {"exp": True, "level": True})
    growth_profiles._refresh(store, scope, actor)
    _, meta = growth_profiles._profile_paths(actor, scope, actor)
    assert json.loads(meta.read_text())["stats"]["exp"] == "好感经验 5"
    monkeypatch.setattr(growth_profiles, "schedule", lambda *a: None)
    sender = SimpleNamespace(send_group_reply_image=AsyncMock(return_value="sent"),
                             send_group_text=AsyncMock(return_value="sent"))
    with store.db() as db:
        growth.update_visibility(db, scope, actor, {"exp": False})
    await growth_profiles.send_profile(store, replace(view, user_id="visitor"), sender, actor)
    sender.send_group_reply_image.assert_not_awaited()
    text = sender.send_group_text.await_args.args[0]
    assert "好感经验 --" in text and "好感等级 1" in text
    growth_profiles._refresh(store, scope, actor)
    store.configure(scope, features={"judge": True, "image": True, "bond": False})
    await growth_profiles.send_profile(store, view, sender, actor)
    sender.send_group_reply_image.assert_not_awaited()
    assert "好感等级 --" in sender.send_group_text.await_args.args[0]
