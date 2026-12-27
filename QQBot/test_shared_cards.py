import asyncio
from contextlib import contextmanager
import json
import sqlite3
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
import pytest
import test_group_behavior as fixtures
from PIL import Image

from agent import bili_card_lookup, conversation_events, group_runtime, shared_cards
from agent.group_state import scope_for
from agent.inbound import InboundMessage
from tools import builtin_tools


LINK = "https://www.bilibili.com/video/BV1xx411c7mD"
OTHER = "https://www.bilibili.com/video/BV2xx411c7mD"
RAW = {"fields": {"source": "哔哩哔哩", "title": "bilibili", "preview": "https://example.com/cover"}}
PREVIEW = "https://qq.ugcimg.cn/v1/preview"


def test_real_card_shapes_and_tracking_parameters():
    assert shared_cards.from_ark(RAW).url == ""
    assert not shared_cards.from_ark(RAW).preview_url
    rendered = "[卡片消息] 小程序\nsource: 哔哩哔哩\ntitle: bilibili\npreview: " + PREVIEW
    assert shared_cards.from_ark(None, rendered).preview_url == PREVIEW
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
    recover = AsyncMock(return_value=None)
    monkeypatch.setattr(bili_card_lookup, "recover", recover)
    card = shared_cards.from_ark({"source": "哔哩哔哩", "jump_url": "https://b23.tv/x?tracking=1", "preview": PREVIEW})
    final = asyncio.run(shared_cards.resolve(card))
    assert (final.url, final.title, final.summary) == (LINK, "Title", "Summary")
    fetch.assert_awaited_once_with("https://b23.tv/x")
    recover.assert_not_called()
    fetch.return_value = "[SSRF] blocked"
    assert asyncio.run(shared_cards.resolve(card)).url == ""
    recover.assert_awaited_once_with(PREVIEW)
    link = shared_cards.from_ark({"ark_type":"link", "url":"https://example.test/"})
    assert asyncio.run(shared_cards.resolve(link)).url == ""


def test_bili_h5_dynamic_preserves_origin_without_a_video_player(monkeypatch):
    short = "https://b23.tv/h5"
    opus = "https://www.bilibili.com/opus/1278016060696559640"
    rendered = "[卡片消息] 图文H5\ntag: 哔哩哔哩\ntitle: 动态标题\ndesc: 动态摘要\njump_url: " + short
    card = shared_cards.from_ark(None, rendered)
    assert (card.title, card.summary, card.url) == ("动态标题", "动态摘要", short)
    fetch = AsyncMock(return_value=(b"", 200, "text/html", opus + "?tracking=1", 0))
    monkeypatch.setattr(builtin_tools, "_fetch_raw", fetch)
    result = asyncio.run(shared_cards.resolve(card))
    assert result.url == opus and not shared_cards.playback_url(result.url)
    assert "原站：" + opus in shared_cards.preview(result)
    fetch.return_value = "[WebFetch] timeout"
    direct = shared_cards.from_ark({"ark_type": "tuwen", "fields": {"jump_url": opus + "?spm_id_from=x"}})
    assert asyncio.run(shared_cards.resolve(direct)).url == opus


def test_bili_cover_match_requires_a_unique_cover_and_verified_author(monkeypatch):
    assert bili_card_lookup._cover_url("http://i0.hdslb.com/bfs/archive/a.jpg@50w.webp?key=track") == (
        "https://i0.hdslb.com/bfs/archive/a.jpg@320w.webp"
    )
    assert not bili_card_lookup._cover_url("https://i0.hdslb.com.example.com/archive/a.jpg")
    candidates = [
        bili_card_lookup._Candidate(bili_card_lookup.Video("BV1xx411c7mD", "搜索标题", "Author", "搜索摘要", 181), "42", "cover1"),
        bili_card_lookup._Candidate(bili_card_lookup.Video("BV2xx411c7mD", "另一个标题", "another", ""), "43", "cover2"),
    ]
    monkeypatch.setattr(bili_card_lookup, "_read", AsyncMock(return_value=b"cover"))
    monkeypatch.setattr(bili_card_lookup, "_read_preview", AsyncMock(return_value=("author", object())))
    monkeypatch.setattr(bili_card_lookup, "_author_covers", AsyncMock(return_value=candidates))
    tied = [(0.997, 0.002, candidates[0]), (0.996, 0.002, candidates[1])]
    monkeypatch.setattr(bili_card_lookup, "_scores", lambda *_: tied)
    detail = AsyncMock(return_value={"bvid": candidates[0].video.bvid, "title": "标题", "desc": "摘要",
                                     "owner": {"mid": 43, "name": "Author"}})
    monkeypatch.setattr(bili_card_lookup, "_api", detail)
    assert asyncio.run(bili_card_lookup._lookup(PREVIEW)) is None
    detail.assert_not_called()
    tied[1] = (0.301, 0.27, candidates[1])
    assert asyncio.run(bili_card_lookup._lookup(PREVIEW)) is None
    detail.return_value["owner"]["mid"] = 42
    assert asyncio.run(bili_card_lookup._lookup(PREVIEW)) == bili_card_lookup.Video(candidates[0].video.bvid, "标题", "Author", "摘要")
    detail.side_effect = bili_card_lookup._DetailsBlocked
    assert asyncio.run(bili_card_lookup._lookup(PREVIEW)) == candidates[0].video
    detail.side_effect = None
    detail.return_value = {}
    assert asyncio.run(bili_card_lookup._lookup(PREVIEW)) is None


def test_bili_detail_distinguishes_restrictions_from_missing_videos():
    async def scenario():
        responses = iter((httpx.Response(412, text="restricted", headers={"content-type": "text/html"}),
                          httpx.Response(200, json={"code": -404})))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: next(responses))) as client:
            with pytest.raises(bili_card_lookup._DetailsBlocked):
                await bili_card_lookup._api(client, "x/web-interface/view", report_block=True)
            assert await bili_card_lookup._api(client, "x/web-interface/view", report_block=True) == {}
    asyncio.run(scenario())


def test_bili_missing_ocr_dependencies_warn_once_without_fetching(monkeypatch):
    warning = unittest.mock.Mock()
    lookup = AsyncMock()
    monkeypatch.setattr(bili_card_lookup, "logger", SimpleNamespace(warning=warning, info=unittest.mock.Mock()))
    monkeypatch.setattr(bili_card_lookup, "find_spec", lambda name: None)
    monkeypatch.setattr(bili_card_lookup.ocr_client, "configured_ocr", lambda: None)
    monkeypatch.setattr(bili_card_lookup, "_next_ocr_warning", 0.0)
    monkeypatch.setattr(bili_card_lookup, "_lookup", lookup)
    for url in (PREVIEW, PREVIEW + "-other"):
        assert asyncio.run(bili_card_lookup.recover(url)) is None
    lookup.assert_not_called()
    warning.assert_called_once()
    assert warning.call_args.args[1] == "OCR_MODEL unconfigured; missing easyocr, torch"


def test_card_preview_prefers_configured_ocr_and_sends_only_the_name_crop(monkeypatch):
    name = Image.new("L", (100, 50), 255)
    cover = object()
    monkeypatch.setattr(bili_card_lookup, "_preview_parts", lambda _: (name, cover))
    request = AsyncMock(side_effect=[
        {"ocr_result": {"processed_text": " 萤映__\n"}},
        {"content": '```json\n[{"text":"拉瑞安"},{"text":"工作室"}]\n```'},
    ])
    monkeypatch.setattr(bili_card_lookup.ocr_client, "request_ocr", request)
    monkeypatch.setattr(bili_card_lookup, "find_spec", lambda name: None)
    config = {"model": "qwen3.5-ocr"}
    assert asyncio.run(bili_card_lookup._read_preview(b"preview", config)) == ("萤映", cover)
    assert asyncio.run(bili_card_lookup._read_preview(b"preview", config)) == ("拉瑞安工作室", cover)
    args, options = request.await_args
    assert args[0].size == (200, 100) and args[1] is config
    assert options == {"timeout": 6, "max_tokens": 160}
    assert bili_card_lookup._qwen_nickname({"content": "https://example.org"}) == ""


def test_card_preview_keeps_local_ocr_as_fallback(monkeypatch):
    name = Image.new("L", (100, 50), 255)
    cover = object()
    monkeypatch.setattr(bili_card_lookup, "_preview_parts", lambda _: (name, cover))
    monkeypatch.setattr(bili_card_lookup.ocr_client, "request_ocr", AsyncMock(return_value={"content": "无法识别"}))
    monkeypatch.setattr(bili_card_lookup, "_missing_local_ocr", lambda: [])
    local = unittest.mock.Mock(return_value="本机作者")
    monkeypatch.setattr(bili_card_lookup, "_recognize_local", local)
    assert asyncio.run(bili_card_lookup._read_preview(b"preview", {"model": "qwen3.5-ocr"})) == ("本机作者", cover)
    local.assert_called_once_with(name)


def test_resolved_preview_upgrades_the_same_card_and_keeps_its_original_url(tmp_path, monkeypatch):
    @contextmanager
    def database():
        with sqlite3.connect(tmp_path / "events.db") as db:
            yield db

    monkeypatch.setattr(conversation_events.media_ledger, "db", database)
    result = bili_card_lookup.Video("BV1xx411c7mD", "真实视频标题", "UP作者", "视频简介")
    recover = AsyncMock(side_effect=(None, result))
    monkeypatch.setattr(bili_card_lookup, "recover", recover)
    source = shared_cards.from_ark({"ark_type": "miniapp", "fields": {
        "source": "bilibili", "title": "bilibili", "preview": PREVIEW,
    }})
    original = InboundMessage("a", is_group=True, group_id="g", self_id="bot", platform="qq_official",
                              message_id="card", shared_card=source, card_message_refs=("card-index",))
    context = conversation_events.context_for(original, scope_for(original))
    first = shared_cards.session_for(original, context, "")
    unresolved, ref = asyncio.run(first.read(focus=False))
    assert not unresolved.url and not unresolved.preview_url and ref
    first.bind_preview("preview-reply")
    assert asyncio.run(first.read(focus=False))[0].url == ""
    recover.assert_awaited_once_with(PREVIEW)

    quote = InboundMessage("b", is_group=True, group_id="g", self_id="bot", platform="qq_official",
                           message_id="quote", quoted_card=source, card_quote_refs=("card-index",))
    quote_context = conversation_events.context_for(quote, scope_for(quote))
    second = shared_cards.session_for(quote, quote_context, "解析这张卡片")
    resolved, resolved_ref = asyncio.run(second.read())
    assert resolved_ref == ref
    assert (resolved.title, resolved.author, resolved.summary, resolved.url) == (result.title, result.author, result.summary, LINK)
    assert "免跳转播放" in shared_cards.preview(resolved, ref) and LINK in shared_cards.preview(resolved, ref)
    assert "?bvid=BV1xx411c7mD&p=2" in shared_cards.playback_url(LINK + "?p=2")
    rows = shared_cards._cards(quote_context)
    assert len(rows) == 1 and PREVIEW not in rows[0][5]
    follow = InboundMessage("b", is_group=True, group_id="g", self_id="bot", platform="qq_official",
                            message_id="follow", card_quote_refs=("preview-reply",))
    third = shared_cards.session_for(follow, conversation_events.context_for(follow, scope_for(follow)), "总结这条视频")
    assert asyncio.run(third.read()) == (resolved, ref)
    assert recover.await_count == 2


def test_bili_empty_description_uses_verified_video_metadata(monkeypatch):
    video = bili_card_lookup.Video("BV1xx411c7mD", "标题", "作者", "-", 91, "游戏")
    monkeypatch.setattr(bili_card_lookup, "recover", AsyncMock(return_value=video))
    card = shared_cards.SharedCard("哔哩哔哩", preview_url=PREVIEW)
    assert asyncio.run(shared_cards.resolve(card)).summary == "时长 1:31 · 分区 游戏"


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
                  {"content": "", "msg_idx": "right", "ark_data": {
                      "ark_type": "miniapp", "fields": {"source": "哔哩哔哩", "url": LINK, "preview": PREVIEW},
                  }},
              ]},
    }))
    view = build_view(SimpleNamespace(self_id="bot"), event)
    assert view.mentioned and not view.full_group_event
    assert view.quoted_card.url == LINK
    assert view.quoted_card.preview_url == PREVIEW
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
        recover = AsyncMock(return_value=bili_card_lookup.Video("BV1xx411c7mD", "视频", "作者", "公开摘要"))
        with (patch.object(conversation_events.media_ledger, "db", database),
              patch.object(conversation_events.media_ledger, "policy", return_value=limits),
              patch.object(bili_card_lookup, "recover", recover)):
            self.sender.send_group_reply_text = AsyncMock(return_value="sent")
            self.sender.last_group_reply_refs = ("reply-id",)
            original = fixtures.view(message="card")
            original.text = "[卡片消息] 小程序"
            original.mentioned = False
            original.full_group_event = True
            original.shared_card = shared_cards.SharedCard("哔哩哔哩", preview_url=PREVIEW)
            scope = scope_for(original)
            self.store.configure(scope, receive_all=False, mode="mention", cooldown=0)
            await group_runtime.run_group_turn(original, self.sender)
            await group_runtime.run_group_turn(original, self.sender)
            assert self.sender.send_group_reply_text.await_count == 1
            assert LINK in self.sender.send_group_reply_text.await_args.args[0]
            assert "免跳转播放" in self.sender.send_group_reply_text.await_args.args[0]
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
                assert "bvid=BV1xx411c7mD" in result["免跳转播放链接"]
                resolved.append(result)
                return "已有卡片摘要"

            self.fake.agent.run = model
            await group_runtime.run_group_turn(third, self.sender)
            assert len(resolved) == 1
            assert recover.await_count == 2
            original.message_id = "auto-disabled"
            self.store.configure(scope, receive_all=True, card_auto_preview=False)
            assert not group_runtime.automatic_card_preview(original, self.store.group(scope)["config"], time.time())


def test_corner_badge_is_excluded_without_hiding_other_differences():
    from io import BytesIO
    import numpy as np

    # Synthetic 160x90 cover. No originals, OCR output or expiring URLs in fixtures.
    rng = np.random.default_rng(42)
    raw = rng.integers(24, 170, size=(90, 160, 3), dtype=np.uint8)
    buf = BytesIO()
    Image.fromarray(raw).save(buf, format="PNG")
    clean = raw.astype(np.float32) / 255
    marked = clean.copy()
    marked[:15, 118:] = (1, 0, 0.6)
    # Demonstrate the false negative with the original mask.
    mask = np.ones((90, 160), dtype=bool)
    mask[25:58, 62:98] = False
    mask[:4] = mask[-15:] = False
    mask[:, :3] = mask[:, -3:] = False
    assert np.corrcoef(clean[mask].ravel(), marked[mask].ravel())[0, 1] < 0.98

    def score(pixels):
        return bili_card_lookup._scores(pixels, [(None, buf.getvalue())])[0][:2]

    assert score(marked) == pytest.approx((1, 0))
    assert score(clean) == pytest.approx((1, 0))
    # Identical-sized differences just below / left of the badge still count.
    for area in (np.s_[15:30, 118:], np.s_[:15, 76:118]):
        changed = marked.copy()
        changed[area] = (1, 0, 0.6)
        assert score(changed)[0] < 0.98


@pytest.fixture
def card_logs(monkeypatch):
    from collections import OrderedDict
    logger = unittest.mock.Mock()
    monkeypatch.setattr(bili_card_lookup, "logger", logger)
    monkeypatch.setattr(bili_card_lookup, "_CACHE", OrderedDict())
    monkeypatch.setattr(bili_card_lookup, "_wbi_cache", (0, ""))
    monkeypatch.setattr(bili_card_lookup.ocr_client, "configured_ocr", lambda: {"key": "private_key"})
    monkeypatch.setattr(bili_card_lookup, "_missing_local_ocr", lambda: ["easyocr"])

    def records():
        assert "private_" not in str(logger.mock_calls)
        return [json.loads(call.args[1]) for call in logger.info.call_args_list]
    return records


@pytest.mark.parametrize("stage,reason", [
    ("preview_download", "http_status"),
    ("preview_crop", "invalid_image_or_layout"),
    ("ocr", "invalid_nickname"),
    ("ocr", "ocr_error"),
    ("navigation", "missing_navigation_data"),
    ("author_search", "api_rejected"),
    ("author_search", "author_not_found"),
    ("candidates", "insufficient_candidates"),
    ("cover_download", "http_status"),
    ("cover_match", "unscorable_covers"),
    ("cover_match", "low_score"),
    ("cover_match", "high_error"),
    ("cover_match", "ambiguous_cover"),
    ("details", "identity_mismatch"),
    ("details_fallback", None),
])
def test_lookup_diagnostics(stage, reason, monkeypatch, card_logs):
    b = bili_card_lookup
    def respond(request):
        host, path = request.url.host, request.url.path
        if host == "qq.ugcimg.cn":
            if stage == "preview_download":
                return httpx.Response(403)
        elif path.endswith("/nav"):
            images = {key: "https://i.hdslb.com/" + "a" * 32 + ".png" for key in ("img_url", "sub_url")}
            return httpx.Response(200, json={"code": -101, "data": {} if stage == "navigation" else {"wbi_img": images}})
        elif path.endswith("/search/type"):
            if reason == "api_rejected":
                return httpx.Response(200, json={"code": -412, "message": "private_message"})
            videos = [{"title": "private_title", "pic": f"https://i.hdslb.com/{i}.jpg",
                       "bvid": f"BV{i}xx411c7mD"} for i in (1, 2)]
            users = [{"mid": 1, "uname": "private_author", "res": videos[:1] if stage == "candidates" else videos}]
            return httpx.Response(200, json={"code": 0, "data": {"result": [] if stage == "author_search" else users}})
        elif path.endswith("/view"):
            if stage == "details_fallback":
                return httpx.Response(412)
            return httpx.Response(200, json={"code": 0, "data": {"bvid": "wrong"}})
        elif stage == "cover_download" and path.startswith("/1.jpg"):
            return httpx.Response(429)
        return httpx.Response(200, content=b"private_image", headers={"content-type": "image/jpeg"})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    if stage != "preview_crop":
        monkeypatch.setattr(b, "_preview_parts", lambda _: (Image.new("L", (80, 45)), object()))
    request = AsyncMock(return_value={"content": "private_author" if stage != "ocr" else "private_url/"})
    if reason == "ocr_error":
        request.side_effect = httpx.ReadTimeout("private_exception")
    monkeypatch.setattr(b.ocr_client, "request_ocr", request)

    def ranks(_, covers):
        if reason == "unscorable_covers":
            return []
        score = 0.92206 if reason == "low_score" else 0.998
        error = 0.046 if reason == "high_error" else 0.01
        return [(score, error, covers[0][0]), (0.99 if reason == "ambiguous_cover" else 0.4, 0.1, covers[1][0])]
    monkeypatch.setattr(b, "_scores", ranks)
    result = asyncio.run(b.recover(PREVIEW + "?token=private_token"))
    assert bool(result) == (reason is None)
    record, = card_logs()
    assert (record["stage"], record.get("reason")) == (stage, reason)
    assert record["outcome"] == ("resolved" if result else "failed")
    assert record["elapsed_ms"] >= 0
    if reason == "low_score":
        assert record["score"] == 0.92206 and record["candidates"] == 2
    if reason == "api_rejected":
        assert record["api_code"] == -412
    if stage == "details_fallback":
        assert record["http_status"] == 412


def test_lookup_error_and_cache_are_correlated_with_public_ref(monkeypatch, card_logs):
    lookup = AsyncMock(side_effect=httpx.ConnectError("private_exception"))
    monkeypatch.setattr(bili_card_lookup, "_lookup", lookup)
    monkeypatch.setattr(conversation_events, "record", lambda *args, **kw: "a" * 16)
    monkeypatch.setattr(shared_cards, "_cards", lambda *args, **kw: [])
    for _ in range(2):
        card = shared_cards.SharedCard("哔哩哔哩", "private_title", preview_url=PREVIEW)
        session = shared_cards.CardSession(SimpleNamespace(event="private_event"), card, (), None, True)
        result, ref = asyncio.run(session.read(focus=False))
        assert ref and not result.url
    first, cached = card_logs()
    assert first["reason"] == "exception" and first["exception"] == "ConnectError"
    assert cached["reason"] == "negative_cache"
    assert first["ref"] == cached["ref"] == ref
    lookup.assert_awaited_once()


@pytest.mark.parametrize("top,mae,gap,expected", [
    # Anonymized post-mask measurements from the four production replays.
    (0.07928, 0.30067, 0.10264, False),
    (0.32897, 0.28726, 0.27679, False),
    (0.99539, 0.01826, 0.77516, True),
    (0.99761, 0.01271, 1.01406, True),
])
def test_replayed_match_decisions(top, mae, gap, expected, monkeypatch, card_logs):
    b = bili_card_lookup
    candidates = [b._Candidate(b.Video(f"BV{i}xx411c7mD", "private_title", "private_author", ""),
                               str(i), f"cover{i}") for i in (1, 2, 3)]
    monkeypatch.setattr(b, "_read", AsyncMock(return_value=b"cover"))
    monkeypatch.setattr(b, "_read_preview", AsyncMock(return_value=("author", object())))
    monkeypatch.setattr(b, "_author_covers", AsyncMock(return_value=candidates))
    ranks = [(top, mae, candidates[0]), (top - gap, 0.3, candidates[1]), (-0.5, 0.4, candidates[2])]
    monkeypatch.setattr(b, "_scores", lambda *_: ranks)
    details = AsyncMock(side_effect=b._DetailsBlocked)
    monkeypatch.setattr(b, "_api", details)
    result = asyncio.run(b.recover(PREVIEW))
    assert result == (candidates[0].video if expected else None)
    assert details.await_count == int(expected)
    entry, = card_logs()
    assert (entry["score"], entry["gap"], entry["error"]) == (top, gap, mae)
    assert entry.get("reason") == (None if expected else "low_score")


def test_direct_and_missing_link_diagnostics(monkeypatch, card_logs):
    monkeypatch.setattr(conversation_events, "record", lambda *args, **kw: "b" * 16)
    monkeypatch.setattr(shared_cards, "_cards", lambda *args, **kw: [])
    monkeypatch.setattr(builtin_tools, "_fetch_raw", AsyncMock(return_value="private_fetch_error"))
    for url in ("https://b23.tv/private_url", ""):
        card = shared_cards.SharedCard("哔哩哔哩", "private_title", url=url)
        session = shared_cards.CardSession(SimpleNamespace(event="private_event"), card, (), None, True)
        result, _ = asyncio.run(session.read(focus=False))
        assert not result.url
    direct, missing = card_logs()
    assert direct["stage"] == "direct_link" and direct["link_failure"] == "fetch_failed"
    assert missing["stage"] == "input" and missing["reason"] == "no_usable_link_or_preview"
