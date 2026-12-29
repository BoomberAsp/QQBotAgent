"""Wire regressions for official QQ group mentions. No QQ connection required."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, PropertyMock, patch

from nonebot.adapters.qq import Bot
from nonebot.adapters.qq.exception import ActionFailed, NetworkError
from nonebot.drivers import Response

from agent.outbound import OutImage

_MEMBER = "A0B1C2D3E4F500000000000000000001"


class Transport:
    # Run the SDK serialization with the actual OpenAPI calls mocked.
    send_to_group = Bot.send_to_group
    _prepare_message = staticmethod(Bot._prepare_message)
    _extract_send_message = staticmethod(Bot._extract_send_message)
    _extract_qq_media = staticmethod(Bot._extract_qq_media)

    def __init__(self):
        self.post_group_messages = AsyncMock()
        self.post_group_files = AsyncMock(return_value=SimpleNamespace(file_info="uploaded-image"))


class GroupReplyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = {
            key: str(self.root / key.lower())
            for key in ("USER_DATA_ROOT", "CHARACTERS_DIR", "BONDS_DIR", "MAILBOX_DIR", "MEMORY_DIR", "ASSETS_DIR")
        }
        env["QQ_OFFICIAL_MARKDOWN"] = "on"
        environment = patch.dict(os.environ, env)
        environment.start()
        self.addCleanup(environment.stop)

        from adapters import qq_official

        breaker = patch.object(qq_official, "_md_breaker", qq_official._MdBreaker())
        breaker.start()
        self.addCleanup(breaker.stop)
        self.transport = Transport()
        event = SimpleNamespace(group_openid="group", id="incoming", _reply_seq=0)
        self.sender = qq_official.QQOfficialSender(self.transport, event, True)

    def test_official_inbound_preserves_named_targets_with_or_without_inline_tag(self):
        from adapters.qq_official import build_view
        from nonebot.adapters.qq.event import GroupMessageCreateEvent

        mention = dict(scope="single", bot=False, id="other-api-id", is_you=False,
                       member_openid=_MEMBER, username="华天崎")
        bot = SimpleNamespace(self_id="bot")
        for prefix in ("", f"<@{_MEMBER}> "):
            with self.subTest(prefix=prefix):
                event = GroupMessageCreateEvent(
                    id="message", timestamp="2026-11-22T01:43:09+08:00",
                    group_id="group", group_openid="group",
                    author=dict(id="sender", member_openid="sender", bot=False, member_role="member"),
                    content=prefix + "还没给我送票捏", mentions=[mention],
                )
                view = build_view(bot, event)
                self.assertEqual(view.text, "还没给我送票捏")
                self.assertEqual(view.other_mentions, ("华天崎",))
                self.assertTrue(view.addressed_elsewhere)

        event.mentions = None
        event.content = f'<qqbot-at-user id="{_MEMBER}" /> 还没给我送票捏'
        view = build_view(bot, event)
        self.assertEqual(view.text, "还没给我送票捏")
        self.assertEqual(view.other_mentions, ("",))
        self.assertTrue(view.addressed_elsewhere)

        event.content = "@华天崎 还没给我送票捏"
        view = build_view(bot, event)
        self.assertFalse(view.addressed_elsewhere)

    def test_official_inbound_keeps_direct_mention_when_other_member_is_also_tagged(self):
        from adapters.qq_official import build_view
        from nonebot.adapters.qq.event import GroupMessageCreateEvent

        event = GroupMessageCreateEvent(
            id="message", timestamp="2026-11-22T01:43:09+08:00",
            group_id="group", group_openid="group",
            author=dict(id="sender", member_openid="sender", bot=False, member_role="member"),
            content=f"<@bot-member-id> <@{_MEMBER}> 看一下",
            mentions=[
                dict(scope="single", bot=True, id="bot-api-id", is_you=True,
                     member_openid="bot-member-id", username="露比"),
                dict(scope="single", bot=False, id="other-api-id", is_you=False,
                     member_openid=_MEMBER, username="华天崎"),
            ],
        )
        view = build_view(SimpleNamespace(self_id="bot"), event)
        self.assertTrue(view.explicit_mention)
        self.assertFalse(view.addressed_elsewhere)
        self.assertEqual(view.other_mentions, ("华天崎",))
        self.assertEqual(view.text, "看一下")

    def test_group_quote_only_uses_explicitly_referenced_text(self):
        from adapters.qq_official import build_view
        from nonebot.adapters.qq.event import GroupMessageCreateEvent

        event = GroupMessageCreateEvent(
            id="event", timestamp="2026-12-29T17:20:59+08:00",
            group_id="g", group_openid="g", content="这些", message_type=103,
            author=dict(id="asker", member_openid="asker", bot=False, member_role="member"),
            message_scene={"source": "default", "ext": ["msg_idx=second", "ref_msg_idx=first"]},
            msg_elements=[
                dict(msg_idx="wrong", message_type=0, content="不相关的另一条"),
                dict(msg_idx="first", message_type=0, content=f"<@{_MEMBER}> 模型清单",
                     author=dict(id="creator", username="小明", bot=False)),
            ])
        bot = SimpleNamespace(self_id="bot")
        view = build_view(bot, event)
        self.assertEqual(view.text, "这些")
        self.assertEqual(view.reply_author_name, "小明")
        self.assertEqual(view.reply_context, "[提及了群成员] 模型清单")
        self.assertEqual(view.card_quote_refs, ("first",))
        self.assertEqual(view.reply_message_id, "")
        event.message_scene.ext = ["ref_msg_idx=absent"]
        self.assertFalse(build_view(bot, event).reply_context)
        event.message_scene.ext = ["ref_msg_idx=first"]
        event.msg_elements.append(event.msg_elements[-1])
        self.assertFalse(build_view(bot, event).reply_context)

    def test_onebot_group_reply_uses_supplied_text_not_private_cache(self):
        from adapters.onebot import build_view
        from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

        event = GroupMessageEvent.model_validate(dict(
            time=1, self_id=1, user_id=11, group_id=22, message_type="group", sub_type="normal",
            message_id=42, post_type="message", message="这些", original_message="这些",
            raw_message="这些", font=0, sender={"role": "member"}, to_me=True))
        event.reply = SimpleNamespace(message_id=41, sender=SimpleNamespace(user_id=21, card="小明"),
                                      message=Message("[CQ:at,qq=123456] 模型清单"))
        with patch("adapters.onebot.build_reply_context", side_effect=AssertionError("private lookup")):
            view = build_view(SimpleNamespace(self_id=1), event)
        self.assertEqual(view.reply_author_name, "小明")
        self.assertEqual(view.reply_message_id, "41")
        self.assertEqual(view.reply_context, "[提及了群成员] 模型清单")

    async def test_first_segment_uses_markdown_mention_and_next_uses_plain_text(self):
        self.assertEqual(await self.sender.send_group_reply_text("团长早。", mention_user=_MEMBER), "sent")
        self.assertEqual(await self.sender.send_group_reply_text("今天也来啦。"), "sent")

        first, second = [call.kwargs for call in self.transport.post_group_messages.await_args_list]
        self.assertEqual([first["msg_type"], second["msg_type"]], [2, 0])
        self.assertEqual(first["markdown"].content, f'<qqbot-at-user id="{_MEMBER}" /> 团长早。')
        self.assertIsNone(first["content"])
        self.assertEqual(second["content"], "今天也来啦。")
        self.assertEqual([first["msg_id"], second["msg_id"]], ["incoming", "incoming"])
        self.assertEqual([first["msg_seq"], second["msg_seq"]], [1, 2])
        self.assertNotIn("message_reference", second)

    async def test_rejected_markdown_falls_back_to_body_only(self):
        wire = self.transport.post_group_messages
        wire.side_effect = [ActionFailed(Response(400, content=b'{"code":40034011}')), None]

        self.assertEqual(await self.sender.send_group_reply_text("团长早。", mention_user=_MEMBER), "sent")
        first, second = [call.kwargs for call in wire.await_args_list]
        self.assertEqual([first["msg_type"], second["msg_type"]], [2, 0])
        self.assertEqual(second["content"], "团长早。")
        self.assertNotIn("markdown", second)
        self.assertEqual(second["msg_seq"], 2)
        self.assertEqual(self.sender.group_reply_slots, 4)

    async def test_rejected_navigation_keyboard_preserves_commands(self):
        from agent.group_reply import GroupReply
        from lib.button_spec import Btn

        send = self.transport.send = AsyncMock(side_effect=[
            ActionFailed(Response(400, content=b'{"code":304037}')),
            ActionFailed(Response(400, content=b'{"code":40034011}')),
            None,
        ])
        with patch.object(type(self.sender), "supports_keyboard", new_callable=PropertyMock, return_value=True):
            reply = GroupReply("主页操作", rows=[[Btn("我的仓库", "/收藏", reply=True)]], command_fallback=True)
            self.assertEqual(await reply.send(self.sender), "sent")

        keyboard, markdown, plain = [call.args[1] for call in send.await_args_list]
        self.assertEqual([segment.type for segment in keyboard], ["markdown", "keyboard"])
        self.assertNotIn("/收藏", str(keyboard[0].data))
        self.assertIn("/收藏", str(markdown.data))
        self.assertIn("/收藏", plain.data["text"])

        send.reset_mock(side_effect=True)
        self.sender._sent = self.sender.max_messages_per_turn - 1
        self.assertEqual(await reply.send(self.sender), "sent")
        send.assert_awaited_once()
        self.assertIn("/收藏", send.await_args.args[1].data["text"])

    async def test_uncertain_markdown_delivery_is_not_sent_again(self):
        wire = self.transport.post_group_messages
        wire.side_effect = NetworkError("connection interrupted")

        self.assertEqual(await self.sender.send_group_reply_text("团长早。", mention_user=_MEMBER), "uncertain")
        self.assertEqual(wire.await_count, 1)

    async def test_disabled_markdown_drops_raw_mention_markup(self):
        with patch.dict(os.environ, {"QQ_OFFICIAL_MARKDOWN": "off"}):
            text = f'<@{_MEMBER}> <qqbot-at-user id="{_MEMBER}" /> 团长早。'
            self.assertEqual(await self.sender.send_group_reply_text(text, mention_user=_MEMBER), "sent")
        payload = self.transport.post_group_messages.await_args.kwargs
        self.assertEqual(payload["msg_type"], 0)
        self.assertEqual(payload["content"], "团长早。")

    async def test_image_stays_native_with_no_visible_id(self):
        image = self.root / "sticker.png"
        image.write_bytes(b"test-image")
        self.assertEqual(await self.sender.send_group_reply_image(OutImage(path=str(image)), mention_user=_MEMBER), "sent")
        self.transport.post_group_files.assert_awaited_once()
        self.transport.post_group_messages.assert_awaited_once()
        payload = self.transport.post_group_messages.await_args.kwargs
        self.assertEqual(payload["msg_type"], 7)
        self.assertIsNone(payload["content"])
        self.assertNotIn("markdown", payload)
