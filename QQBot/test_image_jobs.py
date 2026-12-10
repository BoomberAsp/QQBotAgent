"""Private image search from the normal turn entry point with local transports."""
import asyncio
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image

from agent import group_runtime, image_job_store as store, image_jobs, image_moderation, media_ledger
from agent.context import _turn_sender
from agent.group_state import GroupStore, scope_for
from agent.inbound import InboundMessage


class ImageJobTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.groups = GroupStore(tmp / "groups")
        registry = tmp / "registry.json"
        registry.write_text('{"review_policy":"v1"}')
        env = {key: str(tmp / key.lower()) for key in
               ("USER_DATA_ROOT", "CHARACTERS_DIR", "BONDS_DIR", "MAILBOX_DIR", "MEMORY_DIR", "ASSETS_DIR")}
        env.update(MEDIA_DATA_ROOT=str(tmp / "media"), PERSONA_RESOURCE_REGISTRY=str(registry))
        self.stack.enter_context(patch.dict(os.environ, env))
        from agent import turn
        self.turn = turn
        self.real_private_turn = turn.handle_agent_turn
        self.tmp = tmp

        def identity(view):
            return {"canonical": view.user_id, "identity": view.user_id, "revision": 0}

        self.stack.enter_context(patch.multiple(group_runtime,
            manage_identity=AsyncMock(return_value=False),
            get_store=lambda: SimpleNamespace(identity=identity, resolve=lambda _: {"revision": 0})))
        self.stack.enter_context(patch.object(turn, "_special_sessions", SimpleNamespace(get_active=lambda _: None)))
        self.stack.enter_context(patch.object(turn, "get_character_registry", return_value=SimpleNamespace(
            resolve_effective_personality=lambda *_: "rubi", load=lambda _: "露比的人格")))
        self.model_turn = self.stack.enter_context(patch.object(turn, "handle_agent_turn", AsyncMock()))
        self.receipt = self.stack.enter_context(patch.object(turn, "_send_receipt_kb", AsyncMock()))

        self.sender = SimpleNamespace(supports_keyboard=True, send_media_confirmed=AsyncMock(return_value="sent"),
                                      send_text_confirmed=AsyncMock(return_value="sent"))
        token = _turn_sender.set(self.sender)
        self.stack.callback(_turn_sender.reset, token)

        async def search(query, limit=4, *, delivery_scope=None, **kwargs):
            scope = (delivery_scope or image_jobs.media.context())[0]
            out = []
            for index in range(3):
                url = f"https://example.com/{index}.png"
                out.append({"candidate_id": media_ledger.candidate(scope, url), "image_url": url,
                            "title": ("红色作品", "取图失败", "蓝色作品")[index]})
            return json.dumps(out)

        async def download(url, blocked, **kwargs):
            index = int(Path(url).stem)
            if index == 1:
                raise OSError("source did not serve image")
            image = Image.new("RGB", (10, 5), ("red" if index == 0 else "blue"))
            raw = io.BytesIO()
            image.save(raw, format="PNG")
            return raw.getvalue(), "image/png", url

        self.real_search = image_jobs.media._search_images
        self.stack.enter_context(patch.object(image_jobs.media, "_search_images", side_effect=search))
        self.stack.enter_context(patch.object(image_jobs, "download", side_effect=download))
        self.moderate = self.stack.enter_context(patch.object(
            image_moderation, "moderate",
            AsyncMock(side_effect=lambda data, **_: image_moderation.Result("clean", "passed", data))))
    async def send(self, text, event, user="alice", platform="qq_official"):
        await self.turn.run_agent_turn(InboundMessage(
            user_id=user, platform=platform, self_id="bot", message_id=event, text=text))

    async def test_partial_success_sends_one_collage_and_records_platform_ack(self):
        self.assertIsNone(image_jobs.request_for(InboundMessage(
            user_id="alice", platform="qq_official", self_id="bot", message_id="photo",
            text="帮我查这张图的出处", attachment_kinds=("image",))))
        from adapters.qq_official import QQOfficialSender
        from nonebot.adapters.qq import Bot

        class LocalC2C:
            send_to_c2c = Bot.send_to_c2c
            _prepare_message = staticmethod(Bot._prepare_message)
            _extract_send_message = staticmethod(Bot._extract_send_message)
            _extract_qq_media = staticmethod(Bot._extract_qq_media)

            def __init__(self):
                self.post_c2c_messages = AsyncMock()
                self.post_c2c_files = AsyncMock(return_value=SimpleNamespace(file_info="uploaded-file"))

            async def send(self, event, message):
                return await self.send_to_c2c("alice", message, msg_id=event.id)

        transport = LocalC2C()
        official = QQOfficialSender(transport, SimpleNamespace(id="search"), False)
        try:
            token = _turn_sender.set(official)
            await self.send("找三张长城照片", "search")
        finally:
            _turn_sender.reset(token)
        transport.post_c2c_files.assert_awaited_once()
        image_call, links_call = transport.post_c2c_messages.await_args_list
        sent = image_call.kwargs
        self.assertEqual((sent["msg_id"], sent["msg_type"], sent["media"].file_info),
                         ("search", 7, "uploaded-file"))
        self.assertIn("https[:]//example[.]com/0[.]png", links_call.kwargs["content"])
        self.assertIn("https[:]//example[.]com/2[.]png", links_call.kwargs["content"])
        self.assertNotIn("https[:]//example[.]com/1[.]png", links_call.kwargs["content"])
        self.receipt.assert_not_awaited()
        data = transport.post_c2c_files.await_args.kwargs["file_data"]
        with Image.open(io.BytesIO(data)) as picture:
            self.assertEqual(picture.format, "JPEG")
            self.assertGreater(picture.getpixel((370, 370))[0], 220)
            self.assertGreater(picture.getpixel((1100, 370))[2], 220)
        job, = store.audit()
        self.assertEqual(job["state"], "sent")
        self.assertEqual([item["state"] for item in job["items"]], ["pass", "download_failed", "pass"])
        self.assertEqual([item["delivery"] for item in job["items"]], ["sent", "", "sent"])
        with media_ledger.db() as conn:
            self.assertEqual(conn.execute("SELECT event,status FROM tickets").fetchall(), [("search", "sent")])
        await self.send("刚才的图呢？", "status")
        text = self.receipt.await_args.args[0]
        self.assertIn("2 张图已经发", text)
        self.assertIn("1 张取图失败", text)
        await self.send("/找图", "reverse")
        self.model_turn.assert_awaited_once()

    async def test_timeout_buttons_fresh_event_scope_and_no_retry_after_uncertain(self):
        finish = asyncio.Event()

        async def wait_for_review(data, **_):
            await finish.wait()
            return image_moderation.Result("clean", "passed", data)

        self.moderate.side_effect = wait_for_review
        self.sender.send_media_confirmed.return_value = "uncertain"
        with patch.object(image_jobs, "WAIT_SECONDS", 0):
            await self.send("你能帮我搜索三张长城的图片并发给我吗？", "slow-request")
        rows = self.receipt.await_args.args[1]
        status_cmd, send_cmd = (btn.data for btn in rows[0])
        self.assertTrue(status_cmd.startswith("/图片进度 "))
        self.assertTrue(send_cmd.startswith("/发送已通过 "))
        self.sender.send_media_confirmed.assert_not_awaited()
        finish.set()
        await asyncio.gather(*image_jobs._tasks)
        self.sender.send_media_confirmed.assert_not_awaited()
        self.sender.send_text_confirmed.assert_awaited_once()
        await self.send(send_cmd, "other-event", user="bob")
        self.assertIn("没找到", self.receipt.await_args.args[0])
        await self.send(status_cmd, "status-click")
        self.assertIn("现在可以发", self.receipt.await_args.args[0])
        self.sender.send_media_confirmed.assert_not_awaited()
        await self.send(send_cmd, "send-click")
        await self.send(send_cmd, "send-click-again")
        self.sender.send_media_confirmed.assert_awaited_once()
        self.sender.send_text_confirmed.assert_awaited_once()
        self.assertIn("QQ 没有确认", self.receipt.await_args.args[0])
        with media_ledger.db() as conn:
            self.assertEqual(conn.execute("SELECT event,status FROM tickets").fetchall(), [("send-click", "uncertain")])
        from agent import conversation_events as events
        view = InboundMessage(user_id="alice", platform="qq_official", self_id="bot", message_id="recall")
        context = events.context_for(view, self.turn._view_scope(view))
        ref, = [row[0] for row in events._visible_rows(context) if row[3] == "image"]
        token = events.current.set(context)
        try:
            details = json.loads(events.recall_event(ref, 1))["详情"]
        finally:
            events.current.reset(token)
        self.assertEqual((details["state"], details["images"]), ("uncertain", []))


    async def test_automatically_approved_image_can_be_previewed_and_single_image_stays_png(self):
        await self.send("/搜图 长城", "search")
        job, = store.audit()
        self.assertEqual(job["state"], "sent")
        self.assertEqual(job["items"][0]["state"], "pass")
        self.sender.send_media_confirmed.assert_awaited_once()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from webui.resource_routes import router

        app = FastAPI()
        app.include_router(router)
        route = "/api/resources/image-jobs"
        with TestClient(app) as client:
            self.assertEqual(client.get(route).json()[0]["id"], job["id"])
            url = f"{route}/{job['id']}/0"
            self.assertEqual(client.get(url).headers["content-type"], "image/png")
            self.assertEqual(client.post(url).status_code, 403)
        await self.send("/发送已通过", "fresh")
        self.sender.send_media_confirmed.assert_awaited_once()
        out = self.sender.send_media_confirmed.await_args.args[0]
        with Image.open(out.path) as picture:
            self.assertEqual(picture.format, "PNG")
            self.assertEqual(picture.size, (10, 5))

    async def pixiv_sunflower_candidate(self, query, limit=4, *, delivery_scope, site, **kwargs):
        self.assertEqual((query, site), ("site:pixiv.net 向日葵", "pixiv.net"))
        scope = delivery_scope[0]
        return json.dumps([{
            "candidate_id": media_ledger.candidate(scope, "https://i.pximg.net/0.png"),
            "source_url": "https://www.pixiv.net/artworks/123",
        }])

    async def test_group_sends_only_the_redacted_copy(self):
        raw = io.BytesIO()
        Image.new("RGB", (10, 5), "black").save(raw, format="PNG")
        masked = raw.getvalue()
        self.moderate.side_effect = None
        self.moderate.return_value = image_moderation.Result("redacted", "passed", masked)
        sender = SimpleNamespace(supports_keyboard=False, send_group_reply_image=AsyncMock(return_value="sent"),
                                 send_group_reply_text=AsyncMock(return_value="sent"))
        room = scope_for(InboundMessage(user_id="1234", group_id="group", self_id="bot",
                                        platform="qq_official", is_group=True))
        self.groups.configure(room, mode="natural", receive_all=True, active_enabled=False)
        with (patch.object(self.turn.agent, "run", new_callable=AsyncMock) as conversation,
              patch.object(image_jobs.media, "_search_images", side_effect=self.pixiv_sunflower_candidate),
              patch.object(image_jobs, "_verified_source", AsyncMock(return_value="https://www.pixiv.net/artworks/123"))):
            await self.group_send(sender, "来几张 Pixiv 上的向日葵图片", "masked", mentioned=False)
        link_message = sender.send_group_reply_text.await_args.args[0]
        self.assertIn("https[:]//www[.]pixiv[.]net/artworks/123", link_message)
        self.assertNotIn("pximg", link_message)
        conversation.assert_not_awaited()
        self.assertEqual(sender.send_group_reply_image.await_args.kwargs["mention_user"], "1234")
        self.moderate.assert_awaited()
        job, = store.audit()
        self.assertEqual((job["site"], job["state"]), ("pixiv.net", "sent"))
        self.assertEqual(job["items"][0]["moderation"], "redacted")
        sent = Path(sender.send_group_reply_image.await_args.args[0].path)
        self.assertEqual(sent.read_bytes(), masked)
        self.assertEqual(store.preview(job["id"], 0).read_bytes(), masked)
        self.assertEqual(len(list(sent.parent.glob("*.png"))), 1)

    async def test_private_natural_and_command_search_share_the_safety_gate(self):
        self.moderate.side_effect = None
        self.moderate.return_value = image_moderation.Result("blocked", "possible_minor")
        with patch.object(image_jobs.media, "_search_images", side_effect=self.pixiv_sunflower_candidate):
            await self.send("/搜图 3 site:pixiv.net 向日葵", "command")
            await self.send("从 Pixiv 上找几张向日葵插画", "natural-before")
            await self.send("来几张pixiv上的向日葵图片", "natural-after")

        self.assertEqual(self.moderate.await_count, 3)
        self.model_turn.assert_not_awaited()
        self.sender.send_media_confirmed.assert_not_awaited()
        jobs = store.audit()
        self.assertEqual(len(jobs), 3)
        for job in jobs:
            self.assertEqual((job["site"], job["wanted"], job["state"]), ("pixiv.net", 3, "no_images"))
            self.assertEqual(job["items"][0]["state"], "moderation_blocked")
            self.assertFalse(job["items"][0]["preview"])
        self.assertIn("内容审核未通过", self.receipt.await_args.args[0])

    async def test_link_only_and_blocked_candidates_have_no_file_or_manual_override(self):
        page = "https://www.example.com/artwork/1"
        async def search(*args, delivery_scope, **kwargs):
            scope = delivery_scope[0]
            return json.dumps([{"candidate_id": media_ledger.candidate(scope, f"https://example.com/{i}.png"),
                                "source_url": page} for i in (0, 2)])

        def result(data, **_):
            with Image.open(io.BytesIO(data)) as candidate:
                if candidate.getpixel((0, 0)) == (255, 0, 0):
                    return image_moderation.Result("link_only", "unchanged_redaction")
                return image_moderation.Result("blocked", "possible_minor")

        self.moderate.side_effect = result
        with (patch.object(image_jobs.media, "_search_images", side_effect=search),
              patch.object(image_jobs, "read_source_page", AsyncMock(
                  return_value=(b"<html></html>", "text/html", page)))):
            await self.send("/搜图 2 图", "filtered")

        self.sender.send_media_confirmed.assert_not_awaited()
        self.sender.send_text_confirmed.assert_awaited_once()
        links = self.sender.send_text_confirmed.await_args.args[0]
        self.assertIn("https[:]//www[.]example[.]com/artwork/1", links)
        self.assertNotIn("https://", links)
        job, = store.audit()
        self.assertEqual([item["state"] for item in job["items"]],
                         ["moderation_link_only", "moderation_blocked"])
        for index, item in enumerate(job["items"]):
            self.assertFalse(item["preview"])
            self.assertFalse(store.image_path(job["id"], index).exists())
            with self.assertRaises(ValueError):
                store.preview(job["id"], index)
            with self.assertRaises(ValueError):
                image_jobs.approve(job["id"], index)

    async def test_legacy_image_cannot_be_previewed_or_manually_approved(self):
        with patch.object(image_jobs, "WAIT_SECONDS", 0):
            await self.send("/搜图 旧缓存", "legacy")
        await asyncio.gather(*image_jobs._tasks)
        audit, = store.audit()
        with store.db() as conn:
            raw, = conn.execute("SELECT items FROM image_jobs WHERE id=?", (audit["id"],)).fetchone()
            items = json.loads(raw)
        items[0].update(moderation_policy="sightengine-v1", state="uncertain")
        self.assertTrue(store.update(audit["id"], "ready", "no_images", items))
        self.assertFalse(store.audit()[0]["items"][0]["preview"])
        self.assertTrue(store.image_path(audit["id"], 0).is_file())
        with self.assertRaises(ValueError):
            store.preview(audit["id"], 0)
        with self.assertRaises(ValueError):
            image_jobs.approve(audit["id"], 0)

    async def test_failed_image_delivery_still_sends_one_list_of_all_shareable_candidates(self):
        async def search(*args, delivery_scope, **kwargs):
            scope = delivery_scope[0]
            return json.dumps([
                {"candidate_id": media_ledger.candidate(scope, f"https://images.example/{index}.png"),
                 "source_url": f"https://works.example/{index}"}
                for index in range(6)
            ])

        async def download(url, blocked, **kwargs):
            data = io.BytesIO()
            Image.new("RGB", (10, 5), (int(Path(url).stem), 0, 0)).save(data, "PNG")
            return data.getvalue(), "image/png", url

        def review(data, **_):
            with Image.open(io.BytesIO(data)) as image:
                index = image.getpixel((0, 0))[0]
            return {
                1: image_moderation.Result("link_only", "unchanged_redaction"),
                2: image_moderation.Result("blocked", "possible_minor"),
                4: image_moderation.Result("blocked", "very_suggestive"),
                5: image_moderation.Result("unavailable", "timeout"),
            }.get(index, image_moderation.Result("clean", "passed", data))

        self.moderate.side_effect = review
        self.sender.send_media_confirmed.return_value = "failed"
        with (patch.object(image_jobs.media, "_search_images", side_effect=search),
              patch.object(image_jobs, "download", side_effect=download),
              patch.object(image_jobs, "_verified_source", AsyncMock(side_effect=lambda source, *_: source))):
            await self.send("/搜图 1 向日葵", "failed-image")
        self.moderate.assert_awaited()
        self.assertEqual(self.moderate.await_count, 6)
        self.sender.send_media_confirmed.assert_awaited_once()
        self.sender.send_text_confirmed.assert_awaited_once()
        text = self.sender.send_text_confirmed.await_args.args[0]
        self.assertEqual(text.splitlines()[1:], [
            "https[:]//images[.]example/0[.]png", "https[:]//works[.]example/1",
            "https[:]//images[.]example/3[.]png", "https[:]//works[.]example/4",
        ])
        self.assertIn("这批图没发出去", self.receipt.await_args.args[0])
        await self.send("/图片进度", "query-progress")
        self.sender.send_text_confirmed.assert_awaited_once()

    async def test_definite_link_send_failure_can_retry_from_progress_on_fresh_event(self):
        self.sender.send_text_confirmed.side_effect = ["dropped", "sent"]
        await self.send("/搜图 向日葵", "initial")
        await self.send("/图片进度", "followup")
        await self.send("/图片进度", "repeat")
        self.assertEqual(self.sender.send_text_confirmed.await_count, 2)
        self.assertEqual(self.sender.send_text_confirmed.await_args_list[0].args,
                         self.sender.send_text_confirmed.await_args_list[1].args)

    async def test_expired_qq_event_can_retrieve_links_from_progress(self):
        inbound = InboundMessage(user_id="alice", platform="qq_official", self_id="bot",
                                 message_id="expired", text="/搜图 向日葵", received_at=time.time() - 271)
        await self.turn.run_agent_turn(inbound)
        self.sender.send_text_confirmed.assert_not_awaited()
        await self.send("/图片进度", "current-event")
        self.sender.send_text_confirmed.assert_awaited_once()
        self.assertIn("https[:]//example[.]com/0[.]png", self.sender.send_text_confirmed.await_args.args[0])

    async def test_group_search_tool_without_fetch_returns_links_only(self):
        sender = SimpleNamespace(supports_keyboard=False, send_group_reply_text=AsyncMock(return_value="sent"),
                                 send_group_reply_image=AsyncMock(return_value="sent"))

        async def model(*_, **__):
            await image_jobs.media.search_images("向日葵")
            return "候选已整理"

        with patch.object(self.turn.agent, "run", side_effect=model):
            await self.group_send(sender, "方便查一下向日葵的图片资料吗？", "only-search")
        sender.send_group_reply_image.assert_not_awaited()
        sender.send_group_reply_text.assert_awaited_once()
        self.assertIn("https[:]//example[.]com/2[.]png", sender.send_group_reply_text.await_args.args[0])

    async def test_onebot_single_message_multiple_segments(self):
        from adapters.onebot import OneBotSender

        mock_matcher = SimpleNamespace(send=AsyncMock())
        sender = OneBotSender(mock_matcher)
        token = _turn_sender.set(sender)
        try:
            await self.send("/搜图 3 长城", "onebot", platform="onebot")
        finally:
            _turn_sender.reset(token)
        image_call, links_call = mock_matcher.send.await_args_list
        message = image_call.args[0]
        self.assertIn("本次搜图原链接", str(links_call.args[0]))
        self.assertEqual([part.type for part in message], ["image", "image"])
        self.assertEqual(store.audit()[0]["state"], "sent")


    async def group_send(self, sender, text, event, user="1234", group="group", platform="qq_official",
                         *, mentioned=True, reply_to_bot=False, other_mentions=()):
        inbound = InboundMessage(
            user_id=user, platform=platform, self_id="bot", message_id=event, text=text,
            group_id=group, is_group=True, mentioned=mentioned, reply_to_bot=reply_to_bot,
            other_mentions=other_mentions)
        with patch.object(group_runtime, "get_store", return_value=self.groups):
            await group_runtime.run_group_turn(inbound, sender)
        return scope_for(inbound)

    async def test_group_search_uses_new_passive_reply_and_scoped_progress(self):
        sender = SimpleNamespace(supports_keyboard=True,
            send_group_keyboard=AsyncMock(return_value="sent"),
            send_group_reply_text=AsyncMock(return_value="sent"),
            send_group_reply_image=AsyncMock(return_value="sent"))
        with patch.object(image_jobs, "WAIT_SECONDS", 0):
            scope = await self.group_send(sender, "/搜图 3 长城", "from-group")
        forwarded = sender.send_group_keyboard.await_args
        self.assertEqual(forwarded.kwargs["mention_user"], "1234")
        status_button, send_button = forwarded.args[1][0]
        self.assertTrue(status_button.reply)
        self.assertTrue(send_button.reply)
        sender.send_group_reply_image.assert_not_awaited()
        await asyncio.gather(*image_jobs._tasks)
        sender.send_group_reply_image.assert_not_awaited()

        await self.group_send(sender, status_button.data, "other-member", user="5678")
        self.assertIn("没找到", sender.send_group_reply_text.await_args.args[0])
        await self.group_send(sender, send_button.data, "other-group", group="different")
        self.assertIn("没找到", sender.send_group_reply_text.await_args.args[0])
        await self.send(send_button.data, "private", user="1234")
        self.assertIn("没找到", self.receipt.await_args.args[0])
        sender.send_group_reply_image.assert_not_awaited()
        await self.group_send(sender, send_button.data, "fresh", mentioned=False, reply_to_bot=True)
        sender.send_group_reply_image.assert_awaited_once()
        self.assertIsNone(sender.send_group_reply_image.await_args.kwargs["mention_user"])
        await self.group_send(sender, send_button.data, "repeated")
        sender.send_group_reply_image.assert_awaited_once()
        with media_ledger.db() as conn:
            self.assertEqual(conn.execute("SELECT scope,event,status FROM tickets").fetchall(),
                             [(scope, "fresh", "sent")])
        job, = store.audit()
        self.assertEqual(job["channel"], "group")
        self.assertEqual(job["state"], "sent")

    async def test_downloads_in_parallel_and_fills_missing_slots_in_search_order(self):
        faster_reviewed = asyncio.Event()

        async def search(*args, delivery_scope, **kwargs):
            return json.dumps([
                {"candidate_id": media_ledger.candidate(delivery_scope[0], f"https://example.com/{i}.png"),
                 "title": f"作品 {i}"} for i in range(4)
            ])

        async def download(url, blocked, **kwargs):
            index = int(Path(url).stem)
            if index == 0:
                await faster_reviewed.wait()
            raw = io.BytesIO()
            Image.new("RGB", (10, 10), ("red", "red", "green", "blue")[index]).save(raw, "PNG")
            return raw.getvalue(), "image/png", url

        async def review(data, **_):
            with Image.open(io.BytesIO(data)) as picture:
                pixel = picture.getpixel((0, 0))
            if pixel == (255, 0, 0):
                faster_reviewed.set()
            if pixel == (0, 128, 0):
                return image_moderation.Result("blocked", "gore")
            return image_moderation.Result("clean", "passed", data)

        self.moderate.side_effect = review
        with (patch.object(image_jobs.media, "_search_images", side_effect=search),
              patch.object(image_jobs, "download", side_effect=download)):
            await self.send("/搜图 2 长城", "in-order")

        job, = store.audit()
        self.assertEqual([item["state"] for item in job["items"]],
                         ["pass", "duplicate", "moderation_blocked", "pass"])
        self.assertEqual([item["display_order"] for item in job["items"]], [1, None, None, 2])
        self.sender.send_media_confirmed.assert_awaited_once()

    async def test_group_recalls_sent_image_in_actual_display_order(self):
        from agent import conversation_events as events

        sender = SimpleNamespace(supports_keyboard=False,
            send_group_reply_text=AsyncMock(return_value="sent"),
            send_group_reply_image=AsyncMock(return_value="sent"))
        await self.group_send(sender, "找三张长城照片", "source")
        job, = store.audit()
        self.assertEqual([item["display_order"] for item in job["items"]], [1, None, 2])

        async def reply(text, *_, allowed_tools, **__):
            self.assertIn("可按会话引用", text)
            self.assertIn("recall_conversation_event", allowed_tools)
            group_run = group_runtime.current_group_run.get()
            prompts = group_run.messages(None, text)
            self.assertTrue(any("第2张：蓝色作品" in msg["content"] for msg in prompts))
            ref, = [row[0] for row in events._visible_rows(events.current.get())
                    if row[3] == "image"]
            details = json.loads(events.recall_event(ref, 2))["详情"]
            self.assertEqual(details["images"][1]["description"], "蓝色作品")
            path, = events.recall_images.get()
            with Image.open(path) as picture:
                self.assertEqual(picture.convert("RGB").getpixel((0, 0)), (0, 0, 255))
            return "第二张是蓝色作品。"

        with patch.object(self.turn.agent, "run", side_effect=reply) as model:
            await self.group_send(sender, "刚才第二张图是什么？", "followup", user="5678")
        model.assert_awaited_once()

    async def test_group_image_disabled_or_addressed_elsewhere_does_not_search(self):
        sender = SimpleNamespace(supports_keyboard=False, send_group_reply_text=AsyncMock(return_value="sent"))
        await self.group_send(sender, "<@other> 来三张长城照片", "other",
                              mentioned=False, other_mentions=("别的成员",))
        sender.send_group_reply_text.assert_not_awaited()
        scope = scope_for(InboundMessage(user_id="1234", self_id="bot", platform="qq_official",
                                         group_id="group", is_group=True))
        self.groups.configure(scope, features={"image": False})
        await self.group_send(sender, "<@bot> 从网上找三张长城照片", "disabled")
        self.assertIn("图片功能已关闭", sender.send_group_reply_text.await_args.args[0])
        self.assertEqual(store.audit(), [])

    async def test_group_reset_invalidates_pending_image_job(self):
        sender = SimpleNamespace(supports_keyboard=False,
            send_group_reply_text=AsyncMock(return_value="sent"),
            send_group_reply_image=AsyncMock(return_value="sent"))
        with patch.object(image_jobs, "WAIT_SECONDS", 0):
            scope = await self.group_send(sender, "/搜图 3 长城", "before-reset")
        job, = store.audit()
        self.groups.reset(scope)
        await asyncio.gather(*image_jobs._tasks)
        self.assertEqual(store.audit()[0]["state"], "interrupted")
        await self.group_send(sender, f"/发送已通过 {job['id']}", "after-reset")
        self.assertIn("没找到", sender.send_group_reply_text.await_args.args[0])
        sender.send_group_reply_image.assert_not_awaited()

    async def test_onebot_group_batch_mentions_the_authenticated_member_once(self):
        from adapters.onebot import OneBotSender

        matcher = SimpleNamespace(send=AsyncMock())
        await self.group_send(OneBotSender(matcher), "找三张长城照片", "onebot-group", platform="onebot")
        image_call, links_call = matcher.send.await_args_list
        message = image_call.args[0]
        self.assertIn("本次搜图原链接", str(links_call.args[0]))
        self.assertEqual([part.type for part in message], ["at", "text", "image", "image"])
        self.assertEqual(message[0].data["qq"], "1234")


    async def test_private_tool_fallback_uses_automatic_review_and_system_receipt(self):
        from agent import survey_flow

        request = "我想找张好看的大黑塔图，你帮我挑一个作品发过来吧"
        self.assertIsNone(image_jobs.request_for(InboundMessage(
            user_id="alice", platform="qq_official", self_id="bot", message_id="pixiv", text=request)))
        registry = SimpleNamespace(resolve_effective_personality=lambda *_: "assistant", load=lambda _: "",
                                   get_mode=lambda _: "unified", get_short_name=lambda _: "Roxy")
        llm = SimpleNamespace(flash_client=SimpleNamespace(), classify_complexity=AsyncMock(return_value="simple"))

        streamer = SimpleNamespace(broken=False, answer_opened=False,
            finish_progress=AsyncMock(), open_answer=AsyncMock(), close=AsyncMock())
        self.sender.supports_stream = True
        self.sender.open_stream = AsyncMock(return_value=streamer)

        async def model(*_, allowed_tools, finalize_answer, content_callback, **kwargs):
            self.assertIn("fetch_image", allowed_tools)
            result = await self.turn._tool_registry.execute("fetch_image", {"url": "https://i.pximg.net/0.png"})
            self.assertIn("内容审核", result)
            await content_callback("审核通过后会自动发出来")
            return finalize_answer("审核通过后会自动发出来")

        self.model_turn.side_effect = self.real_private_turn
        final_text = AsyncMock()
        self.stack.enter_context(patch.object(survey_flow, "try_handle", AsyncMock(return_value=False)))
        self.stack.enter_context(patch.multiple(self.turn,
            get_character_registry=lambda: registry,
            _model_router=llm, _story_persona_allowed=lambda _: False,
            _workspace_manager=SimpleNamespace(ensure_dirs=MagicMock(), get_workspace=lambda _: str(self.tmp)),
            _session_manager=SimpleNamespace(message_count=lambda _: 0),
            _handle_cleanup_flow=AsyncMock(return_value=False), _quota_warning=lambda _: "",
            _any_vision_client=lambda: False, _build_render_context=lambda _: "可流式回复",
            _safe_send=AsyncMock(return_value=True), _send_response=final_text,
            agent=SimpleNamespace(run=model),
        ))

        with patch.object(image_jobs, "WAIT_SECONDS", 0):
            await self.send(request, "pixiv")
        final_text.assert_not_awaited()
        streamer.open_answer.assert_not_awaited()
        streamer.close.assert_awaited_once()
        self.sender.send_media_confirmed.assert_not_awaited()
        receipt, rows = self.receipt.await_args.args
        self.assertNotIn("审核通过后会自动发", receipt)
        self.assertEqual([btn.label for btn in rows[0]], ["查进度", "发送已通过"])
        await asyncio.gather(*image_jobs._tasks)
        await self.send(rows[0][1].data, "send-approved")
        self.sender.send_media_confirmed.assert_awaited_once()
        self.assertEqual(store.audit()[0]["state"], "sent")
        self.assertFalse((media_ledger.root() / "images").exists())

    async def test_group_tool_fallback_batches_legacy_and_multi_candidate_calls(self):
        from adapters.onebot import OneBotSender

        async def model(*_, allowed_tools, **kwargs):
            self.assertIn("fetch_image", allowed_tools)
            scope = image_jobs.media.context()[0]
            first = media_ledger.candidate(scope, "https://example.com/0.png")
            others = [media_ledger.candidate(scope, f"https://example.com/{i}.png") for i in (1, 2)]
            await self.turn._tool_registry.execute("fetch_image", {"candidate_id": first})
            await self.turn._tool_registry.execute("fetch_image", {"candidate_ids": others, "count": 2})
            return "审核通过后会自动发出来"

        matcher = SimpleNamespace(send=AsyncMock())
        with patch.object(self.turn.agent, "run", side_effect=model):
            await self.group_send(OneBotSender(matcher), "帮我去图库里挑两张好看的图",
                                  "group-tool-fallback", platform="onebot")
        image_call, links_call = matcher.send.await_args_list
        message = image_call.args[0]
        self.assertIn("本次搜图原链接", str(links_call.args[0]))
        self.assertEqual([part.type for part in message], ["at", "text", "image", "image"])
        job, = store.audit()
        self.assertEqual(job["state"], "sent")
        self.assertEqual([item["state"] for item in job["items"]], ["pass", "download_failed", "pass"])
        self.assertFalse((media_ledger.root() / "images").exists())


    async def test_tool_selected_html_does_not_enter_visual_review(self):
        sender = SimpleNamespace(supports_keyboard=False,
            send_group_reply_text=AsyncMock(return_value="sent"),
            send_group_reply_image=AsyncMock(return_value="sent"))
        page = "https://example.com/post"

        async def model(*_, **kwargs):
            await self.turn._tool_registry.execute("fetch_image", {"url": page})
            return "候选已选好"

        with (patch.object(self.turn.agent, "run", side_effect=model),
              patch.object(image_jobs, "download", AsyncMock(return_value=(b"<html>", "text/html", page)))):
            await self.group_send(sender, "帮我看看这个链接能不能发图", "html-candidate")
        sender.send_group_reply_image.assert_not_awaited()
        job, = store.audit()
        self.assertEqual(job["state"], "no_images")
        self.assertEqual(job["items"][0]["state"], "download_failed")

    async def test_group_pixiv_search_uses_same_site_source_page_when_first_download_fails(self):
        import socket

        sender = SimpleNamespace(supports_keyboard=False,
            send_group_reply_text=AsyncMock(return_value="sent"),
            send_group_reply_image=AsyncMock(return_value="sent"))
        source = "https://www.pixiv.net/en/artworks/103"
        embed = "https://embed.pixiv.net/artwork.php?illust_id=103"
        first = "https://i.pximg.net/1.png"
        found = "https://i.pximg.net/3.png"
        other = "https://outside.example/5.png"

        async def search(query, limit=4, *, site="", **kwargs):
            self.assertEqual(site, "pixiv.net")
            scope = image_jobs.media.context()[0]
            return json.dumps([
                {"candidate_id": media_ledger.candidate(scope, first), "image_url": first,
                 "source_url": "https://www.pixiv.net/en/artworks/101", "kind": "image"},
                {"source_url": source, "kind": "source_page"},
                {"candidate_id": media_ledger.candidate(scope, other), "image_url": other,
                 "source_url": "https://outside.example/art", "kind": "image"},
            ])

        async def model(*_, allowed_tools, **kwargs):
            self.assertIn("search_images", allowed_tools)
            result = await self.turn._tool_registry.execute("search_images", {"query": "向日葵插画"})
            candidate = json.loads(result)[0]["candidate_id"]
            refused = await self.turn._tool_registry.execute("fetch_image", {"url": other})
            self.assertIn("本轮仅接受来自 pixiv.net", refused)
            self.assertIn("内容审核", await self.turn._tool_registry.execute(
                "fetch_image", {"candidate_id": candidate}))
            return "已经找到候选。"

        async def download(url, blocked, **kwargs):
            if url == first:
                raise socket.gaierror(socket.EAI_NONAME, "DNS")
            raw = io.BytesIO()
            Image.new("RGB", (10, 5), "blue").save(raw, format="PNG")
            return raw.getvalue(), "image/png", url

        markup = f'<html><img src="{embed}"><img src="{other}"><img src="{found}"></html>'.encode()
        download_image = AsyncMock(side_effect=download)
        read_page = AsyncMock(return_value=(markup, "text/html", source))
        with (patch.object(self.turn.agent, "run", side_effect=model),
              patch.object(image_jobs.media, "_search_images", side_effect=search),
              patch.object(image_jobs, "download", download_image),
              patch("lib.media_download.read_source_page", read_page)):
            await self.group_send(sender, "能在 Pixiv 上找向日葵插画吗？帮我挑一张就好", "pixiv")
        read_page.assert_awaited_once()
        self.assertEqual(read_page.await_args.args[0], source)
        self.assertEqual(read_page.await_args.kwargs["site"], "pixiv.net")
        self.assertEqual([call.args[0] for call in download_image.await_args_list], [first, found])
        sender.send_group_reply_image.assert_awaited_once()
        job, = store.audit()
        self.assertEqual((job["site"], job["state"]), ("pixiv.net", "sent"))
        failed, sent = job["items"]
        self.assertEqual((failed["source_host"], failed["download_host"], failed["error_code"]),
                         ("www.pixiv.net", "i.pximg.net", "dns"))
        self.assertEqual(sent["state"], "pass")

    async def test_private_search_has_distinct_http_timeout_and_decode_failures(self):
        from lib.media_download import MediaHTTPError

        async def download(url, blocked, *, report):
            index = int(Path(url).stem)
            report("request", host="example.com", route="direct", hop=0)
            if index == 0:
                report("http_response", host="example.com", status=403, hop=0)
                raise MediaHTTPError(403)
            if index == 1:
                raise TimeoutError()
            return b"broken png", "image/png", url

        with patch.object(image_jobs, "download", side_effect=download):
            await self.send("/搜图 三种故障", "faults")
        job, = store.audit()
        self.assertEqual(job["state"], "no_images")
        self.assertEqual([item["error_code"] for item in job["items"]], ["http_status", "timeout", "decode"])
        self.assertEqual(job["items"][0]["http_status"], 403)
        self.assertEqual([item["route"] for item in job["items"]], ["direct"] * 3)

    async def test_pixiv_command_and_natural_request_preserve_filters_through_review(self):
        from agent import pixiv_search

        pid = "103"
        fixture = pixiv_search.Results([{
            "title": "向日葵", "url": f"https://www.pixiv.net/artworks/{pid}",
            "img_src": f"https://i.pximg.net/{pid}_p0.png",
            "pixiv": {"id": pid, "rating": "all-ages", "likes": 120, "bookmarks": 80},
        }], 1, 0, "candidate_bookmarks")
        data = io.BytesIO()
        Image.new("RGB", (10, 10), "yellow").save(data, "PNG")
        download = AsyncMock(return_value=(data.getvalue(), "image/png", fixture.entries[0]["img_src"]))

        # The setup's generic search stub is replaced with the actual search router.
        with (patch.object(image_jobs.media, "_search_images", self.real_search),
              patch.object(pixiv_search, "search", AsyncMock(return_value=fixture)) as upstream,
              patch.object(image_jobs, "download", download)):
            await self.send("/搜图 1 site:pixiv.net 向日葵 --days 30 --min-likes 100 --sort popular", "pixiv-cli")
            sender = SimpleNamespace(supports_keyboard=False, send_group_reply_image=AsyncMock(return_value="sent"))
            await self.group_send(sender, "来一张 Pixiv 上近 30 天发布、至少 100 点赞、按热度排序的全年龄向日葵插画",
                                  "pixiv-natural")
        self.assertEqual(upstream.await_count, 2)
        first, second = upstream.await_args_list
        self.assertEqual(first.args, second.args)
        self.assertEqual(first.args[0], "向日葵")
        self.assertEqual(first.args[1].min_likes, 100)
        self.assertEqual(first.args[1].sort, "popular")
        self.assertEqual([call.kwargs for call in self.moderate.await_args_list], [{"pixiv": True}] * 2)
        self.sender.send_media_confirmed.assert_awaited_once()
        sender.send_group_reply_image.assert_awaited_once()
        self.assertEqual({job["state"] for job in store.audit()}, {"sent"})
        self.assertEqual([job["items"][0]["pixiv"]["likes"] for job in store.audit()], [120, 120])

    async def test_pixiv_job_distinguishes_no_match_and_age_access_from_outage(self):
        from agent import pixiv_search

        responses = [pixiv_search.Results([], 4, 0, "pixiv_order"),
                     pixiv_search.RestrictedSearch("Pixiv 账号权限未确认"),
                     pixiv_search.Unavailable("http_429")]
        with (patch.object(image_jobs.media, "_search_images", self.real_search),
              patch.object(pixiv_search, "search", AsyncMock(side_effect=responses))):
            for index, (flag, expected) in enumerate((
                ("--min-likes 100", "符合条件"),
                ("--rating r18", "账号权限"),
                ("--min-bookmarks 100", "搜索服务暂时异常"),
            )):
                await self.send(f"/搜图 site:pixiv.net 主题 {flag}", f"pixiv-status-{index}")
                self.assertIn(expected, self.receipt.await_args.args[0])
        self.assertEqual({job["state"] for job in store.audit()},
                         {"search_filtered", "search_restricted", "search_unavailable"})
        self.moderate.assert_not_awaited()

    async def test_private_site_search_reports_no_images_and_retains_scope_in_status(self):
        search = AsyncMock(return_value="该站没有可用候选。")
        with patch.object(image_jobs.media, "_search_images", search):
            await self.send("/搜图 site:pixiv.net 向日葵女孩", "explicit-search")
        self.assertEqual(search.await_args.kwargs["site"], "pixiv.net")
        self.assertIn("在 pixiv.net 没找到能发的图片", self.receipt.await_args.args[0])
        await self.send("刚才搜的图呢？", "explicit-status")
        self.assertIn("在 pixiv.net 没找到能发的图片", self.receipt.await_args.args[0])

    async def test_search_upstream_failure_is_preserved_in_the_job_and_later_status(self):
        async def unavailable(query, limit, *, delivery_scope, site, report):
            report("result", outcome="upstream_unavailable", unresponsive_engines=5)
            return image_jobs.media.image_search_unavailable(site)

        with patch.object(image_jobs.media, "_search_images", side_effect=unavailable):
            await self.send("/搜图 site:pixiv.net 挽昼", "upstream")
        job, = store.audit()
        self.assertEqual(job["state"], "search_unavailable")
        self.assertIn("无法确认 pixiv.net", self.receipt.await_args.args[0])
        await self.send("刚才搜的图呢？", "upstream-status")
        self.assertIn("搜索服务暂时异常", self.receipt.await_args.args[0])

    def test_long_review_stays_working_until_the_job_deadline(self):
        row = ("job", "scope", "event", "query", 1, "working", "[]", 1000, 1000, "")
        self.assertEqual(store._decode(row, 1000 + 4 * 60)["state"], "working")
        self.assertEqual(store._decode(row, 1000 + store.PROCESSING_TIMEOUT + 1)["state"], "interrupted")
        sending = (*row[:5], "sending", *row[6:])
        self.assertEqual(store._decode(sending, 1000 + 181)["state"], "uncertain")

    def test_previous_image_jobs_read_with_an_empty_site(self):
        import sqlite3
        import time

        with sqlite3.connect(":memory:") as db:
            db.execute("""CREATE TABLE image_jobs (
                id TEXT PRIMARY KEY, scope TEXT NOT NULL, origin TEXT NOT NULL,
                query TEXT NOT NULL, wanted INTEGER NOT NULL, state TEXT NOT NULL,
                items TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
                UNIQUE(scope, origin))""")
            now = time.time()
            db.execute("""INSERT INTO image_jobs VALUES
                ('old','scope','origin','query',1,'no_images','[]',?,?)""", (now, now))
            store.init(db)
            old = store._decode(db.execute("SELECT * FROM image_jobs").fetchone(), now)
        self.assertEqual((old["site"], old["state"]), ("", "no_images"))

    async def test_natural_followup_delegates_image_search_with_the_selected_topic(self):
        from agent.context import _delegate_depth
        from agent.session import Session

        sender = SimpleNamespace(supports_keyboard=False,
            send_group_reply_text=AsyncMock(return_value="sent"),
            send_group_reply_image=AsyncMock(return_value="sent"))
        room = scope_for(InboundMessage(user_id="1234", self_id="bot", platform="qq_official",
                                         group_id="group", is_group=True))
        self.groups.configure(room, mode="natural", receive_all=True, cooldown=0)
        media_ledger.set_policy({"auto_global_seconds": 0}, 0)
        agent = self.turn.agent
        topic = "pixiv 星穹铁道 大黑塔"

        async def invoke(name, args, user_id, allowed):
            result = await agent._execute_tool_calls(
                [{"id": name, "function": {"name": name, "arguments": json.dumps(args)}}],
                Session(user_id=user_id), user_id, allowed)
            return result[0]["content"]

        async def model(prompt, user_id, *, allowed_tools, **kwargs):
            if _delegate_depth.get():
                self.assertTrue({"search_images", "fetch_image"} <= allowed_tools)
                result = await invoke("search_images", {"query": topic}, user_id, allowed_tools)
                first = json.loads(result)[0]["candidate_id"]
                return await invoke("fetch_image", {"candidate_id": first, "count": 1},
                                    user_id, allowed_tools)
            if "去pixiv找几张" in prompt:
                return "想看什么主题？"
            self.assertIn("delegate_task", allowed_tools)
            return await invoke("delegate_task", {"task": "从 pixiv 搜图，主题由你决定"}, user_id, allowed_tools)

        model_router = SimpleNamespace(flash_client=SimpleNamespace(),
                                       classify_complexity=AsyncMock(return_value="simple"))
        with (patch.object(agent, "run", side_effect=model),
              patch.object(self.turn, "_model_router", model_router)):
            await self.group_send(sender, "去pixiv找几张好看的图", "topic-request")
            await self.group_send(sender, "你自己定吧", "topic-followup", mentioned=False)

        sender.send_group_reply_image.assert_awaited_once()
        self.assertIsNone(sender.send_group_reply_image.await_args.kwargs["mention_user"])
        self.assertIn(topic, store.audit()[0]["query"])
        self.assertEqual(store.audit()[0]["state"], "sent")
        with self.groups.db() as con:
            self.assertEqual(con.execute("SELECT count FROM quotas WHERE scope=?", (room,)).fetchone()[0], 1)
        await self.group_send(sender, "刚才的图呢？", "check-image-progress", mentioned=False)
        self.assertIn("已经发给你了", sender.send_group_reply_text.await_args.args[0])

    async def test_natural_group_image_command_uses_existing_reply_mode_and_quota(self):
        sender = SimpleNamespace(supports_keyboard=False,
            send_group_reply_text=AsyncMock(return_value="sent"),
            send_group_reply_image=AsyncMock(return_value="sent"))
        scope = scope_for(InboundMessage(user_id="1234", self_id="bot", platform="qq_official",
                                          group_id="group", is_group=True))
        await self.group_send(sender, "/搜图 长城", "not-admitted", mentioned=False)
        sender.send_group_reply_image.assert_not_awaited()
        self.groups.configure(scope, mode="natural", receive_all=True, active_enabled=False)
        await self.group_send(sender, "/搜图 长城", "admitted", mentioned=False)
        sender.send_group_reply_image.assert_awaited_once()
        self.assertEqual(sender.send_group_reply_image.await_args.kwargs["mention_user"], "1234")
        self.assertEqual(store.audit()[0]["state"], "sent")
