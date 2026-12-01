"""Regression tests for scoped conversation summaries and batch image selection."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from agent import conversation_events as events, image_selection, search_archive
from agent.group_state import scope_for
from agent.inbound import InboundMessage


class ConversationEventTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.dict("os.environ", {"MEDIA_DATA_ROOT": tmp.name}).start()
        self.archive = search_archive.SearchArchive(tmp.name)
        patch.object(search_archive, "_default_archive", self.archive).start()
        self.view = InboundMessage(user_id="qq-openid", platform="qq_official",
                                   self_id="bot", message_id="event", sender_name="原昵称")

    def test_nickname_change_preserves_identity_and_historical_snapshot(self):
        view = replace(self.view, is_group=True, group_id="one")
        old = events.context_for(view, scope_for(view), 1)
        ref = events.record("command", "群命令处理成功", public=True, context=old)
        renamed = replace(view, sender_name="新昵称", received_at=view.received_at + 1)
        current = events.context_for(renamed, scope_for(view), 1)
        late = events.context_for(view, scope_for(view), 1)
        self.assertEqual(old.actor, current.actor)
        self.assertEqual(late.name, "新昵称")
        self.assertEqual(events.context_for(replace(renamed, sender_name=""), scope_for(view), 1).name,
                         current.name)
        payload = json.loads(events.prompt("", current).split("\n", 1)[1])
        self.assertEqual([(row["引用"], row["当时昵称"], row["当前昵称"]) for row in payload["事件"]],
                         [(ref, "原昵称", "新昵称")])
        other = replace(view, user_id="different-id", sender_name="新昵称")
        self.assertNotEqual(events.context_for(other, scope_for(view), 1).actor, current.actor)
        self.assertFalse(events._visible_rows(events.context_for(renamed, scope_for(view), 2)))

    def test_onebot_group_card_stays_in_its_own_group(self):
        view = replace(self.view, platform="onebot", is_group=True, group_id="one")
        first = events.context_for(view, scope_for(view))
        second_view = replace(view, group_id="two", sender_name="另一个群名片")
        second = events.context_for(second_view, scope_for(second_view))
        self.assertEqual(first.actor, second.actor)
        self.assertEqual(list(events.names_for(first).values()), ["原昵称"])
        self.assertEqual(list(events.names_for(second).values()), ["另一个群名片"])

    def test_search_receipt_and_sensitive_slash_are_scoped(self):
        context = events.context_for(self.view, "private")
        token = events.current.set(context)
        self.addCleanup(events.current.reset, token)
        archive_id = self.archive.save(self.view.user_id, "search_web", "长城", "网页全文")
        events.remember_search(archive_id, "search_web", "长城", "", [{"title": "长城来源"}])
        ref, = [row[0] for row in events._visible_rows(context)]
        self.assertIn("网页全文", events.recall_event(ref))
        with_context = events.current.set(events.context_for(replace(self.view, user_id="other"), "private"))
        try:
            self.assertIn("找不到", events.recall_event(ref))
        finally:
            events.current.reset(with_context)
        command = events.begin_command("/确认绑定 123456")
        try:
            events.observe_command("已确认，代码 123456")
            events.finish_command()
        finally:
            events.command_capture.reset(command)
        summaries = events.prompt("")
        self.assertIn("确认绑定", summaries)
        self.assertIn("长城来源", summaries)
        self.assertNotIn("123456", summaries)


class ImageSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_validates_and_orders_a_single_visual_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "small.png"
            Image.new("RGB", (20, 10)).save(path)
            candidates = [(0, path, {"title": "候选甲"}), (2, path, {"title": "候选乙"})]
            client = SimpleNamespace(chat_completion=AsyncMock(return_value=json.dumps({"selected": [
                {"index": 2, "description": "候选乙的画面"}, {"index": 0, "description": "候选甲的画面"}]})))
            selected, uncertain = await image_selection.select(client, "本轮人格", {"先前": "关注顺序"},
                                                                "长城", 2, candidates, timeout=2)
            self.assertEqual([entry[0] for entry in selected], [2, 0])
            self.assertFalse(uncertain)
            client.chat_completion.assert_awaited_once()
            call = client.chat_completion.await_args
            self.assertEqual(sum(part["type"] == "image_url" for part in call.args[0]), 2)
            self.assertIn("关注顺序", call.args[0][0]["text"])
            self.assertIn("本轮人格", call.kwargs["history"][0]["content"])

            client.chat_completion.return_value = '{"selected":[{"index":4,"description":"不存在"}]}'
            self.assertIsNone(await image_selection.select(client, "", {}, "长城", 2, candidates, timeout=2))

    async def test_recall_uses_vision_then_falls_back_to_the_saved_description(self):
        from agent.agent import Agent
        from agent.tool_registry import ToolRegistry

        call = {"content": None, "tool_calls": [{
            "id": "image", "type": "function",
            "function": {"name": "recall_conversation_event", "arguments": "{}"}}]}
        text_model = SimpleNamespace(chat_completion_with_tools=AsyncMock(
            side_effect=[call, {"content": "画面是红色", "tool_calls": None}]))
        vision = SimpleNamespace(chat_completion_with_tools=AsyncMock(
            return_value={"content": "API HTTP错误 (400)", "tool_calls": None}))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "small.png"
            Image.new("RGB", (20, 10)).save(path)

            async def recall():
                events.recall_images.get().append(str(path))
                return "保存的描述：画面是红色"

            tools = ToolRegistry()
            tools.register("recall_conversation_event", recall, "回查图片",
                           {"type": "object", "properties": {}})
            main = Agent(text_model, tools, tmp, model_router=SimpleNamespace(_multimodal_client=vision))
            main._audit_dir = tmp
            token = events.recall_images.set([])
            try:
                result = await main.run("第二张图是什么？", "user", persist=False)
            finally:
                events.recall_images.reset(token)
            self.assertEqual(result, "画面是红色")
            visual_messages = vision.chat_completion_with_tools.await_args.kwargs["messages"]
            self.assertTrue(any(part["type"] == "image_url" for part in visual_messages[-1]["content"]))
            fallback = text_model.chat_completion_with_tools.await_args.kwargs["messages"]
            self.assertEqual(fallback[-1]["content"], "保存的描述：画面是红色")
