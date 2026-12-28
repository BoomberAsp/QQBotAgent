"""Offline announcements and welcome tests, including real adapter payload models."""
import asyncio
import time
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from yarl import URL

from agent import group_announcements as notices, group_runtime, group_welcome
from agent.group_commands import dispatch
from agent.group_service import GroupService
from agent.group_state import GroupStore, key, scope_for
from agent.inbound import InboundMessage


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(group_welcome, "BATCH_SECONDS", 0)
    return GroupStore(tmp_path / "groups")


@pytest.fixture
def adapters(tmp_path, monkeypatch):
    from lib.model_router import ModelRouter

    monkeypatch.setattr(ModelRouter, "_default_client", lambda self: Mock())
    for name in ("USER_DATA_ROOT", "GROUP_DATA_ROOT", "MEMORY_DIR", "WIKI_CACHE_DIR"):
        monkeypatch.setenv(name, str(tmp_path / name))
    from adapters import onebot, qq_official
    return onebot, qq_official


def test_official_query_is_bound_and_paginated(adapters):
    _, qq = adapters
    bot = NS(self_id="bot", adapter=NS(get_api_base=lambda: URL("https://example.invalid/")),
             _request=AsyncMock(), bot_info=NS(intent=NS(group_members=True)))
    event = qq._MentionGroupEventWithCards.model_validate(dict(
        id="m", group_openid="g", group_id="g", content="查群规",
        timestamp=datetime.now(timezone.utc).isoformat(),
        author=dict(id="u", member_openid="u", bot=False, member_role="member")))
    view = qq.build_view(bot, event)
    assert view.member_events_enabled is True
    front = dict(announces=[
        dict(type="instruction", content="友善交流"),
        dict(type="announcement", pinned=True, content="活动", publisher_name="小林",
             publish_time="2026-12-11T01:00:00Z", images=["https://invalid"]),
    ], next_cursor="page2")
    bot._request.side_effect = [front, front, dict(announces=front["announces"]), front, dict(announces=[
        dict(type="announcement", content="冬季攻略", publisher_openid="secret")
    ])]
    newest = asyncio.run(notices.command(view, "最新"))
    assert "友善交流" not in newest and "活动" in newest and "置顶" in newest
    assert "09:00" in newest and "小林" in newest and "含1张图" in newest
    rules = asyncio.run(notices.command(view, "入群须知"))
    assert "友善交流" in rules and "活动" not in rules
    pinned = asyncio.run(notices.command(view, "置顶"))
    assert "置顶" in pinned and "友善交流" not in pinned
    result = asyncio.run(notices.command(view, "攻略"))
    assert "冬季攻略" in result and "secret" not in result
    request = bot._request.await_args.args[0]
    assert request.method == "GET" and request.url.path == "/v2/groups/g/announces"
    assert request.url.query["cursor"] == "page2"


def test_onebot_command_and_limits(adapters, store):
    from nonebot.adapters.onebot.v11 import GroupMessageEvent

    ob, _ = adapters
    bot = NS(self_id="1", call_api=AsyncMock(return_value=[
        {"message": {"text": "旧公告"}, "publish_time": 12},
        {"message": {"text": "新公告[CQ:at,qq=all]", "image": [{}]}, "publish_time": 32},
    ]))
    sender = NS(send_group_text=AsyncMock(return_value="sent"))
    event = GroupMessageEvent.model_validate(dict(
        time=1, self_id=1, user_id=11, group_id=22, message_type="group", sub_type="normal",
        message_id=1, post_type="message", message="/群公告 最新", original_message="/群公告 最新",
        raw_message="/群公告 最新", font=0, sender={"role": "member"}, to_me=True))
    view = ob.build_view(bot, event)
    asyncio.run(dispatch(view, sender, "regular", store))
    body = sender.send_group_text.await_args.args[0]
    assert "新公告" in body and "旧公告" not in body and "[CQ:" not in body
    assert "未识别" in body and "可能不含入群须知" in body
    assert "无法单独" in asyncio.run(notices.command(view, "入群须知"))
    bot.call_api.assert_awaited_once_with("_get_group_notice", group_id="22")


def test_announcement_failures_and_scope():
    async def run():
        reader = AsyncMock(side_effect=PermissionError("hidden"))
        assert "无权" in await notices.query(reader, "qq_official")
        reader.side_effect = RuntimeError("hidden")
        assert "hidden" not in await notices.query(reader, "qq_official")
        reader.side_effect = None
        reader.return_value = ([], "same")
        assert "没有匹配" in await notices.query(reader, "qq_official", keyword="search")
        assert reader.await_count == 4
        reader.reset_mock()
        assert "仅在" in await notices.get_group_announcements()
        group = group_runtime.GroupRun("assistant", "", [], "", {notices.TOOL}, lambda: True,
                                       autonomous=True, announcement_reader=reader)
        token = group_runtime.current_group_run.set(group)
        try:
            assert "仅在" in await notices.get_group_announcements()
            group.autonomous = False
            assert "有效" in await notices.get_group_announcements(limit=999)
            reader.assert_not_awaited()
            group.valid = Mock(side_effect=[True, False])
            reader.return_value = ([notices.Announcement("hidden")], "")
            assert "失效" in await notices.get_group_announcements()
        finally:
            group_runtime.current_group_run.reset(token)
    asyncio.run(run())


def test_admin_template_and_switch(store):
    sender = NS(send_group_text=AsyncMock(return_value="sent"))
    view = InboundMessage("user", group_id="g", is_group=True, mentioned=True, platform="qq_official",
                          self_id="bot", member_events_enabled=False)
    scope = scope_for(view)

    def command(arg):
        view.text = "/群欢迎 " + arg
        asyncio.run(dispatch(view, sender, "regular", store))
        return sender.send_group_text.await_args.args[0]

    assert "权限不足" in command("开")
    assert not store.group(scope)["config"]["welcome_enabled"]
    view.actor_role = "owner"
    assert "group_members" in command("开")
    assert "欢迎{人数}位" in command("模板 欢迎{人数}位")
    assert "操作未完成" in command("模板 [CQ:at,qq=all]")
    assert "操作未完成" in command("模板 <qqbot-at-everyone />")
    assert "欢迎{人数}位" in command("状态")
    assert "恢复默认" in command("重置")
    assert "已关闭" in command("关")
    assert not store.group(scope)["config"]["welcome_template"]
    with pytest.raises(ValueError):
        GroupService(store).patch(scope, {"welcome_enabled": 1}, "u", "admin")


def test_onebot_join_batch_dedup_and_self(adapters, store):
    from nonebot.adapters.onebot.v11 import GroupIncreaseNoticeEvent

    ob, _ = adapters
    bot = NS(self_id="1", send_group_msg=AsyncMock())
    scope = key("onebot", "1", "group", "2")
    stamp = int(time.time())

    def join(uid, kind="invite"):
        event = GroupIncreaseNoticeEvent.model_validate(dict(
            time=stamp, self_id=1, post_type="notice", notice_type="group_increase",
            sub_type=kind, group_id=2, user_id=uid, operator_id=9))
        return ob.welcome_member(bot, event, store)

    async def run():
        await join(5)
        bot.send_group_msg.assert_not_awaited()
        store.configure(scope, welcome_enabled=True, welcome_template="欢迎{人数}位", cooldown=0)
        await asyncio.gather(join(3), join(4, "approve"), join(3), join(1))
        await join(3)
        await join(4, "approve")

    asyncio.run(run())
    bot.send_group_msg.assert_awaited_once()
    data = bot.send_group_msg.await_args.kwargs
    assert data["group_id"] == 2
    assert [s.data["qq"] for s in data["message"]["at"]] == ["3", "4"]
    assert "欢迎2位" in str(data["message"])


def test_official_requires_active_permission_and_no_passive_anchor(adapters, store, monkeypatch):
    from nonebot.adapters.qq.event import GroupMemberAddEvent

    _, qq = adapters
    monkeypatch.setattr(qq, "_md_available", lambda: True)
    scope = key("qq_official", "bot", "group", "g")
    store.configure(scope, welcome_enabled=True)
    bot = NS(self_id="bot", get_group_bot_state=AsyncMock(), send_to_group=AsyncMock())
    state = NS(member_openid="me", allow_proactive_msg=False)
    bot.get_group_bot_state.return_value = state

    def join(user):
        event = GroupMemberAddEvent.model_validate(dict(
            timestamp=int(time.time()), group_openid="g", member_openid=user, event_id=user))
        return qq.welcome_member(bot, event, store)

    asyncio.run(join("blocked"))
    state.allow_proactive_msg = True
    asyncio.run(join("me"))
    bot.get_group_bot_state.side_effect = asyncio.TimeoutError()
    asyncio.run(join("unverified"))
    bot.send_to_group.assert_not_awaited()
    bot.get_group_bot_state.side_effect = None
    asyncio.run(join("new-user"))
    asyncio.run(join("new-user"))
    bot.send_to_group.assert_awaited_once()
    args = bot.send_to_group.await_args.kwargs
    assert set(args) == {"group_openid", "message"} and args["group_openid"] == "g"
    assert "new-user" in str(args["message"].data)


def test_official_welcome_never_retries_uncertain_delivery(adapters, monkeypatch):
    _, qq = adapters
    monkeypatch.setattr(qq, "_md_available", lambda: False)
    bot = NS(send_to_group=AsyncMock(side_effect=qq.NetworkError("interrupted")))
    result = asyncio.run(qq.send_active_group(bot, "group", "欢迎", retry=False))
    assert result == "failed"
    bot.send_to_group.assert_awaited_once()


def test_welcome_respects_quiet_scope_revision_and_limits(store):
    scope = key("onebot", "b", "group", "g")
    store.configure(scope, welcome_enabled=True, quiet="00:00-00:00")
    send = AsyncMock(return_value=True)

    def join(user, *, group="g", check=None, age=0):
        asyncio.run(group_welcome.welcome(
            store, platform="onebot", bot_id="b", group_id=group, member_id=user,
            timestamp=time.time() - age, send=send, check_active=check))

    join("quiet")
    store.configure(scope, quiet="")
    join("other", group="other")
    join("old", age=600)

    async def disable():
        store.configure(scope, welcome_enabled=False)
        return "b"

    join("changed", check=disable)
    send.assert_not_awaited()
    store.configure(scope, welcome_enabled=True, auto_daily_cap=1, cooldown=0)
    join("sent")
    join("over-cap")
    send.assert_awaited_once()
