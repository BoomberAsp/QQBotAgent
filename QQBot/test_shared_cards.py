import asyncio
from contextlib import contextmanager
import json
import sqlite3
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import test_group_behavior as fixtures

from agent import conversation_events, group_runtime, shared_cards
from agent.group_state import scope_for
from agent.inbound import InboundMessage
from tools import builtin_tools


LINK = "https://www.bilibili.com/video/BV1xx411c7mD"
OTHER = "https://www.bilibili.com/video/BV2xx411c7mD"
RAW = {"fields": {"source": "哔哩哔哩", "title": "bilibili", "preview": "https://example.com/cover"}}


def test_real_card_shapes_and_tracking_parameters():
    assert shared_cards.from_ark(RAW).url == ""
    card = shared_cards.from_ark({"meta": {"detail_1": {
        "title": "哔哩哔哩", "desc": "公开视频", "qqdocurl": LINK+"?p=2&spm_id_from=tracker",
    }}})
    assert card.title == "公开视频" and card.url == LINK+"?p=2"
    assert shared_cards.from_ark({"ark_type": "invite", "url": "https://qq.com/invite"}) is None
    assert shared_cards.from_ark({"ark_type": "link", "url": "https://user:password@example.com/a"}) is None
    assert shared_cards.from_ark({"ark_type": "link", "url": "https://example.com/a?access_token=private"}) is None
    message = [SimpleNamespace(type="json", data={"data": json.dumps(
        {"meta": {"detail_1": {"title": "哔哩哔哩", "qqdocurl": LINK}}})})]
    assert shared_cards.from_onebot(message).url == LINK


def test_shortlink_requires_resolved_origin_and_extracts_metadata(monkeypatch):
    page = b'<meta property="og:title" content="Title"><meta name="description" content="Summary">'
    fetch = AsyncMock(return_value=(page, 200, "text/html", LINK+"?tracker=1", len(page)))
    monkeypatch.setattr(builtin_tools, "_fetch_raw", fetch)
    card = shared_cards.from_ark({"source": "哔哩哔哩", "jump_url": "https://b23.tv/x?tracking=1"})
    final = asyncio.run(shared_cards.resolve(card))
    assert (final.url, final.title, final.summary) == (LINK, "Title", "Summary")
    fetch.assert_awaited_once_with("https://b23.tv/x")
    fetch.return_value = "[SSRF] blocked"
    assert asyncio.run(shared_cards.resolve(card)).url == ""
    link = shared_cards.from_ark({"ark_type":"link", "url":"https://example.test/"})
    assert asyncio.run(shared_cards.resolve(link)).url == ""


def test_qq_sdk_preserves_only_selected_card_and_link_in_the_quote(tmp_path, monkeypatch):
    for key in ("USER_DATA_ROOT", "CHARACTERS_DIR", "BONDS_DIR", "MAILBOX_DIR", "MEMORY_DIR", "ASSETS_DIR"):
        monkeypatch.setenv(key, str(tmp_path / key.lower()))
    from adapters.qq_official import build_view
    from nonebot.adapters.qq.adapter import Adapter
    from nonebot.adapters.qq.models import Dispatch
    event = Adapter.payload_to_event(Dispatch.model_validate({
        "op": 0, "t": "GROUP_AT_MESSAGE_CREATE", "s": 1, "id": "dispatch",
        "d": {"id": "event", "timestamp": "2026-12-05T09:57:25+08:00", "group_id": "group",
              "group_openid": "group", "content": "", "message_type": 103,
              "author": {"id": "sender", "member_openid": "sender", "bot": False, "member_role": "member"},
              "message_scene": {"source": "default", "ext": ["ref_msg_idx=right"]},
              "msg_elements": [
                  {"content": "", "msg_idx": "wrong", "ark_data": {"source": "哔哩哔哩", "url": OTHER}},
                  {"content": "", "msg_idx": "right", "ark_data": {"source": "哔哩哔哩", "url": LINK}},
              ]},
    }))
    view = build_view(SimpleNamespace(self_id="bot"), event)
    assert view.mentioned and not view.full_group_event
    assert view.quoted_card.url == LINK
    assert view.card_quote_refs == ("right",)
    plain = Adapter.payload_to_event(Dispatch.model_validate({
        "op": 0, "t": "GROUP_MESSAGE_CREATE", "s": 2, "id": "plain-dispatch",
        "d": {"id": "plain", "timestamp": "2026-12-05T09:57:25+08:00", "group_id": "group",
              "group_openid": "group", "content": "[卡片消息] 小程序\nsource: 哔哩哔哩",
              "message_type": 0,
              "author": {"id": "sender", "member_openid": "sender", "bot": False, "member_role": "member"}},
    }))
    assert build_view(SimpleNamespace(self_id="bot"), plain).shared_card is None


def test_official_url_rejection_falls_back_and_binds_preview_message(tmp_path, monkeypatch):
    for key in ("USER_DATA_ROOT", "CHARACTERS_DIR", "BONDS_DIR", "MAILBOX_DIR", "MEMORY_DIR", "ASSETS_DIR"):
        monkeypatch.setenv(key, str(tmp_path / key.lower()))
    from adapters.qq_official import QQOfficialSender
    from nonebot.adapters.qq.exception import ActionFailed
    from nonebot.drivers import Response
    from test_qq_official_group_reply import Transport
    transport = Transport()
    transport.post_group_messages.side_effect = [
        ActionFailed(Response(400, content=b'{"code":40054010}')),
        SimpleNamespace(id="preview", ext_info=SimpleNamespace(ref_idx="preview-index")),
    ]
    sender = QQOfficialSender(transport, SimpleNamespace(group_openid="g", id="card", _reply_seq=0), True)
    assert asyncio.run(sender.send_group_card_preview("<@someone> 摘要\n" + LINK, "<@someone> 摘要")) == "sent"
    first, second = transport.post_group_messages.await_args_list
    assert LINK in first.kwargs["content"] and second.kwargs["content"] == "摘要"
    assert "<@" not in first.kwargs["content"]
    assert sender.last_group_reply_refs == ("preview", "preview-index")


def test_multi_turn_links_follow_exact_message_and_active_member(tmp_path, monkeypatch):
    @contextmanager
    def database():
        with sqlite3.connect(tmp_path/"events.db") as db:
            yield db
    monkeypatch.setattr(conversation_events.media_ledger, "db", database)
    monkeypatch.setattr(shared_cards, "resolve", AsyncMock(side_effect=lambda card: card))
    a = InboundMessage("a", is_group=True, group_id="g", self_id="bot", platform="qq_official",
                       message_id="origin-a", card_message_refs=("msgidx-a",),
                       shared_card=shared_cards.SharedCard("哔哩哔哩", "第一张", url=LINK))
    b = InboundMessage("b", is_group=True, group_id="g", self_id="bot", platform="qq_official",
                       message_id="origin-b", card_message_refs=("msgidx-b",),
                       shared_card=shared_cards.SharedCard("哔哩哔哩", "第二张", url=OTHER))
    for view in (a, b):
        context = conversation_events.context_for(view, scope_for(view))
        session = shared_cards.session_for(view, context, "")
        card, ref = asyncio.run(session.read(focus=False))
        assert ref and card == view.shared_card
        session.bind_preview("preview-" + view.user_id)
    follow = InboundMessage("c", is_group=True, group_id="g", self_id="bot", platform="qq_official",
                            message_id="ask", card_quote_refs=("preview-a",))
    context = conversation_events.context_for(follow, scope_for(follow))
    exact = shared_cards.session_for(follow, context, "总结这条视频")
    assert exact.existing.url == LINK
    assert asyncio.run(exact.read())[0].url == LINK
    follow.card_quote_refs = ()
    active = shared_cards.session_for(follow, context, "这条视频的原文呢")
    assert active.existing.url == LINK
    fresh = InboundMessage("d", is_group=True, group_id="g", self_id="bot", platform="qq_official",
                            message_id="new")
    assert shared_cards.session_for(fresh, conversation_events.context_for(fresh, scope_for(fresh)),
                                    "刚才的视频").ambiguous
    assert "原站" in active.hint()
    fresh.group_id = "other"
    other = shared_cards.session_for(fresh, conversation_events.context_for(fresh, scope_for(fresh)), "卡片")
    assert asyncio.run(other.read(exact.row[0])) == (None, "")


class GroupCardRuntimeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.RuntimeTests.asyncSetUp

    async def test_runtime_triggers_and_tool_recalls_natural_language(self):
        @contextmanager
        def database():
            with sqlite3.connect(self.tmp.name + "/events.db") as db:
                yield db
        limits = {"values": {"auto_global_daily": 100, "auto_global_seconds": 0}}
        with (patch.object(conversation_events.media_ledger, "db", database),
              patch.object(conversation_events.media_ledger, "policy", return_value=limits),
              patch.object(shared_cards, "resolve", AsyncMock(side_effect=lambda card: card))):
            self.sender.send_group_reply_text = AsyncMock(return_value="sent")
            self.sender.last_group_reply_refs = ("reply-id",)
            original = fixtures.view(message="card")
            original.text = "[卡片消息] 小程序"
            original.mentioned = False
            original.full_group_event = True
            original.shared_card = shared_cards.SharedCard("哔哩哔哩", "视频", "公开摘要", LINK)
            scope = scope_for(original)
            self.store.configure(scope, receive_all=False, mode="mention", cooldown=0)
            await group_runtime.run_group_turn(original, self.sender)
            await group_runtime.run_group_turn(original, self.sender)
            assert self.sender.send_group_reply_text.await_count == 1
            assert LINK in self.sender.send_group_reply_text.await_args.args[0]
            assert not self.calls
            second = fixtures.view(user="b", message="quote")
            second.text = ""
            second.quoted_card = original.shared_card
            second.card_quote_refs = ("another-original",)
            await group_runtime.run_group_turn(second, self.sender)
            assert self.sender.send_group_reply_text.await_count == 2
            assert "公开摘要" in self.sender.send_group_reply_text.await_args.args[0]
            assert not self.calls
            third = fixtures.view(user="b", message="ask")
            third.text = "这条视频讲了什么？"
            third.card_quote_refs = ("another-original",)
            resolved = []

            async def model(*args, allowed_tools, **kwargs):
                assert shared_cards.TOOL in allowed_tools
                result = json.loads(await shared_cards.resolve_shared_card())
                assert result["原站链接"] == LINK and result["摘要"] == "公开摘要"
                resolved.append(result)
                return "已有卡片摘要"

            self.fake.agent.run = model
            await group_runtime.run_group_turn(third, self.sender)
            assert len(resolved) == 1
            original.message_id = "auto-disabled"
            self.store.configure(scope, receive_all=True, card_auto_preview=False)
            assert not group_runtime.automatic_card_preview(original, self.store.group(scope)["config"], time.time())
