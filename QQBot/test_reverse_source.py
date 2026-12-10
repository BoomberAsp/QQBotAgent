"""Offline case replay for the reverse-image search pipeline."""
import asyncio
from hashlib import sha256
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from loguru import logger
from PIL import Image, ImageDraw

from agent.inbound import InboundMessage
from lib.reverse_search import accounts, consensus, engines, lens, quota, service, source_verification
from lib.reverse_search.browser import BrowserError, CdpBrowser
from lib.reverse_search.engines import Candidate
from lib.reverse_search.profile_transport import ProfileProxyError, ProfileResponse, _headers
from lib.reverse_search.source_evidence import SourceEvidence, merge_sources
from lib.reverse_search.vlm import parse_clues
from tools import image_source_followup as followup, image_source_tools as tool


POST = "https://x.com/creator/status/2122151597283422308"


def photo(fmt="PNG", size=96):
    image = Image.new("RGB", (size, size), "#4ba8cb")
    draw = ImageDraw.Draw(image)
    draw.rectangle((size // 10, size // 8, size // 3, size // 2), fill="#386800")
    draw.ellipse((size // 2, size // 2, size * 7 // 8, size * 7 // 8), fill="#eeee55")
    buf = io.BytesIO()
    image.save(buf, format=fmt)
    data = buf.getvalue()
    return data if len(data) >= 512 else data + bytes(512 - len(data))


class SampleReplay(unittest.TestCase):
    def test_facebook_posts_and_low_similarity_artwork(self):
        rows = [{"url": "https://www.facebook.com/admin.neko/photos/1135385805387172/"},
                {"url": "https://www.facebook.com/animeloversII/posts/title/122211562898223321/"}]
        candidates = lens.rows_to_candidates(rows)
        self.assertEqual([candidate.author_url for candidate in candidates], ["", ""])
        self.assertTrue(all(accounts.is_post_page(row["url"]) for row in rows))
        self.assertIsNone(candidates[0].similarity)
        for post in (1, 2, 3):
            candidates.append(Candidate(
                "SauceNAO", f"https://pixiv.net/artworks/{post}", similarity=45.07,
                author_url="https://www.pixiv.net/users/15928518"))
        accepted, rejected = consensus.build_consensus(candidates)
        self.assertEqual(accepted, [])
        self.assertIn("weak_artwork", {item.rejection_reason for item in rejected})
        sources = merge_sources([], candidates)
        self.assertEqual(sum(source.match == "similar_art" for source in sources), 3)

    def test_roses_watermark_stays_visible_with_vlm_and_post_clues(self):
        candidates = lens.rows_to_candidates([
            {"url": "https://x.com/example_a/status/1"},
            {"url": "https://www.instagram.com/reel/First_Reel/"},
            {"url": "https://x.com/example_b/status/2"},
        ])
        visual = parse_clues(json.dumps({
            "image_type": "角色照片", "work": "示例作品",
            "watermarks": ["水印@ChocoQAQ", "@chocoqaq", "一段原文"],
        }))
        accepted, rejected = consensus.build_consensus(candidates)
        result = service.FindResult(accounts=accepted, rejected=rejected,
                                    vlm_text=visual.text, visual=visual,
                                    sources=merge_sources([], candidates))
        self.assertFalse(accepted)
        self.assertEqual(visual.watermarks, ["@ChocoQAQ"])
        self.assertNotIn("视觉识别", result.render())
        self.assertIn("instagram.com/reel/First_Reel", result.render())
        self.assertNotIn("@ChocoQAQ", result.render())

    def test_command_output_prioritizes_exact_post_and_omits_work_guess(self):
        url = "https://x.com/example/status/2115756993977708771"
        visual = parse_clues('{"work":"错误作品","character":"错误角色","watermarks":["@ChocoQAQ"]}')
        result = service.FindResult(
            visual=visual, vlm_text=visual.text, lens_overview="第二个错误猜测",
            sources=[SourceEvidence(url, kind="post", match="exact", verification="unavailable")])
        summary = result.render()
        self.assertTrue(summary.startswith("完全匹配候选（待核实）"))
        self.assertIn(url, summary)
        self.assertNotIn("页面暂未读到", summary)
        self.assertNotIn("@ChocoQAQ", summary)
        self.assertNotIn("错误", summary)
        self.assertNotIn("首发", summary)
        query = tool.SearchQuery("fixture", photo(), result, time.monotonic() + 30)
        response = json.loads(query.response())
        self.assertNotIn("visual", response)
        self.assertNotIn("engine_errors", response)
        self.assertNotIn("错误", query.response())

    def test_duplicate_post_cannot_promote_author(self):
        variants = [POST, POST + "?utm_source=one",
                    POST.replace("x.com", "twitter.com") + "/photo/1"]
        candidates = [Candidate(engine, url) for engine, url in
                      zip(("Lens", "SauceNAO", "Lens"), variants)]
        accepted, dropped = consensus.build_consensus(candidates)
        self.assertFalse(accepted)
        self.assertEqual(dropped[0].evidence_count, 1)
        self.assertEqual(dropped[0].engines, {"Lens", "SauceNAO"})
        self.assertEqual(len(merge_sources([], candidates)), 1)

    def test_verified_work_url_is_still_shown_as_matching_page(self):
        sources = merge_sources([], [Candidate("trace.moe", POST, similarity=98)])
        sources[0].verification = "same_image"
        sources[0].attribution = "Credit example"
        result = service.FindResult(work={"title": "Example", "url": POST}, sources=sources)
        self.assertIn("同图页面", result.render())
        self.assertNotIn("Credit example", result.render())

    def test_cache_versions_and_partial_expiry(self):
        data = photo()
        state = quota._fresh()
        old_key = sha256(data).hexdigest()
        quota.cache_put(state, old_key, {"legacy": True}, 100)
        key = quota.cache_key(data)
        self.assertIsNone(quota.cache_get(state, key, 101))
        quota.cache_put(state, key, {"partial": True}, 100, ttl=quota.PARTIAL_CACHE_TTL_S)
        self.assertEqual(quota.cache_get(state, key, 101), {"partial": True})
        self.assertIsNone(quota.cache_get(state, key, 101 + quota.PARTIAL_CACHE_TTL_S))


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_with_attachment_skips_visual_model_and_hides_diagnostics(self):
        from lib.reverse_search import vlm

        sources = [Candidate("Lens", POST + str(index), similarity=None) for index in range(5)]
        model = AsyncMock(side_effect=AssertionError("visual model must not run"))
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(service, "_store", quota.QuotaStore(Path(directory, "quota.json"))), \
             patch.object(service, "run_engines", AsyncMock(return_value=([], {"IQDB": "secret traceback"}))), \
             patch.object(service, "_lens_leg", AsyncMock(return_value=(sources, "错误的 AI 概览", None))), \
             patch.object(vlm, "identify_work", model):
            result = await service.run(photo(), image_path="/tmp/upload.png", user_id="tester")
        model.assert_not_awaited()
        self.assertIsNone(result.vlm_text)
        self.assertEqual(result.visual.watermarks, [])
        self.assertEqual(result.engine_errors["IQDB"], "secret traceback")
        summary = result.render()
        self.assertEqual(summary.count("https://"), 3)
        for excluded in ("traceback", "用时", "缓存", "引擎", "错误", "视觉"):
            self.assertNotIn(excluded, summary)
        query = tool.SearchQuery("current", photo(), result, time.monotonic() + 10)
        payload = json.loads(query.response())
        self.assertEqual(payload["summary"], summary)
        self.assertNotIn("engine_errors", payload)

    def test_legacy_visual_only_cache_returns_no_source_message(self):
        result = service.FindResult.from_payload({
            "vlm_text": "错误角色", "lens_overview": "错误概览",
            "visual": {"work": "错误作品", "watermarks": ["@fake"]},
            "engine_errors": {"IQDB": "secret traceback"}})
        self.assertEqual(result.render(), "暂未找到来源，可以换一张更清晰的原图再试。")
        self.assertIsNone(result.vlm_text)
        self.assertFalse(result.visual.watermarks)
        self.assertNotIn("visual", result.to_payload())

    async def test_first_search_reports_engine_outcomes_and_caches_partial_results(self):
        candidate = Candidate("SauceNAO", POST, similarity=91)
        with tempfile.TemporaryDirectory() as directory:
            store = quota.QuotaStore(Path(directory, "quota.json"))
            with patch.object(service, "_store", store), \
                 patch.object(lens, "lens_enabled", return_value=False), \
                 patch.object(service, "run_engines", AsyncMock(return_value=(
                     [candidate], {"IQDB": "引擎超时"}))):
                first = await service.run(photo(), user_id="one")
                replay = await service.run(photo(), user_id="two")
        self.assertEqual(first.engine_status["SauceNAO"], {"status": "found", "candidates": 1})
        self.assertEqual(first.engine_status["IQDB"]["status"], "error")
        self.assertEqual(first.engine_status["trace.moe"]["status"], "empty")
        self.assertEqual(first.engine_status["Lens"]["status"], "disabled")
        self.assertTrue(replay.cached)
        self.assertEqual(replay.engine_status, first.engine_status)


class FollowupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.addCleanup(followup._recent.clear)
        self.view = InboundMessage(user_id="tester", self_id="bot", platform="qq_official")

    async def test_two_pages_share_one_deadline_and_return_known_links(self):
        urls = ["https://x.com/ChocoQAQ", "https://www.instagram.com/ChocoQAQ"]
        found = service.FindResult(
            visual=parse_clues('{"watermarks":["@ChocoQAQ"]}'),
            sources=[SourceEvidence(url, kind="profile") for url in urls] +
                    [SourceEvidence("https://twitter.com/chocoqaq", kind="profile")])
        followup.remember(self.view, "scope", "", photo(), found)
        intent = followup.resolve(self.view, "scope", "根据水印爬取一下")

        async def slow(url):
            await asyncio.sleep(60)

        read = AsyncMock(side_effect=slow)
        with patch.object(followup, "_TOTAL_SECONDS", .08), patch.object(followup, "_PAGE_SECONDS", .03), \
             patch.object(source_verification, "read_public_profile", read):
            summary = await asyncio.wait_for(followup.run(intent, ""), .3)
        self.assertNotIn("超时", summary)
        self.assertTrue(all(url in summary for url in urls))
        self.assertEqual([call.args[0] for call in read.await_args_list], urls)

    async def test_ambiguous_handle_requires_selection_and_scopes_expire(self):
        found = service.FindResult(sources=[SourceEvidence("https://x.com/ChocoQAQ/status/1", kind="post"),
                                               SourceEvidence("https://x.com/another/status/2", kind="post")])
        followup.remember(self.view, "scope", "", photo(), found)
        intent = followup.resolve(self.view, "scope", "帮我查那个账号")
        lookup = AsyncMock(return_value=[])
        with patch.object(source_verification, "lookup_watermark", lookup):
            self.assertIn("想查哪一个", await followup.run(intent, ""))
            lookup.assert_not_awaited()
            selected = followup.resolve(self.view, "scope", "@ChocoQAQ")
            self.assertIn("@ChocoQAQ", await followup.run(selected, ""))
            lookup.assert_awaited_once_with("@ChocoQAQ")
            self.assertIsNone(followup.resolve(self.view, "elsewhere", "帮我查那个账号"))
            with patch.object(followup.time, "monotonic", return_value=time.monotonic() + 301):
                self.assertIsNone(followup.resolve(self.view, "scope", "帮我查那个账号"))

    async def test_an_older_in_flight_search_cannot_replace_a_newer_upload(self):
        later = InboundMessage(user_id=self.view.user_id, self_id=self.view.self_id,
                               platform=self.view.platform, received_at=self.view.received_at + 1)
        found = service.FindResult(visual=parse_clues('{"watermarks":["@ChocoQAQ"]}'))
        followup.forget(later, "scope")
        followup.remember(self.view, "scope", "", photo(), found)
        self.assertIsNone(followup.resolve(later, "scope", "帮我查这个账号"))

    async def test_original_prefers_post_media_and_uses_original_attachment_only(self):
        data = photo()
        profile = "https://x.com/ChocoQAQ"
        post = profile + "/status/125"
        found = service.FindResult(sources=[
            SourceEvidence(profile, kind="profile", match="exact"),
            SourceEvidence("https://example.com/profile", kind="page", match="watermark"),
            SourceEvidence(post, kind="post", match="watermark")])
        verify = AsyncMock(return_value=source_verification.Verification("same_image", "@ChocoQAQ"))
        with tempfile.TemporaryDirectory() as directory, patch.object(source_verification, "verify_source", verify):
            image = Path(directory, "input.png")
            image.write_bytes(data)
            followup.remember(self.view, "scope", str(image), data, found)
            intent = followup.resolve(self.view, "scope", "继续查原帖")
            answer = await followup.run(intent, directory)
            verify.assert_awaited_once_with(post, data)
            self.assertIn("找到含同图", answer)
            self.assertIn("首发出处仍需核实", answer)
            image.write_bytes(photo(fmt="JPEG"))
            changed = "scope-after-file-replacement"
            followup.remember(self.view, changed, str(image), data, found)
            intent = followup.resolve(self.view, changed, "继续查原帖")
            self.assertIn("请重新发图", await followup.run(intent, directory))
            verify.assert_awaited_once()


class HttpStageTests(unittest.IsolatedAsyncioTestCase):
    def test_proxy_precedence_keeps_unverified_engines_direct(self):
        with patch.dict("os.environ", {"FIND_SOURCE_LENS_PROXY": "http://127.0.0.1:1083"}, clear=True):
            self.assertEqual(engines._proxy_for("trace.moe"), "http://127.0.0.1:1083")
            self.assertIsNone(engines._proxy_for("IQDB"))
            with patch.dict("os.environ", {"FIND_SOURCE_PROXY": "http://fallback.test:8080",
                                           "FIND_SOURCE_IQDB_PROXY": "http://dedicated.test:8080",
                                           "FIND_SOURCE_TRACEMOE_PROXY": "direct"}):
                self.assertEqual(engines._proxy_for("IQDB"), "http://dedicated.test:8080")
                self.assertEqual(engines._proxy_for("SauceNAO"), "http://fallback.test:8080")
                self.assertIsNone(engines._proxy_for("trace.moe"))

    async def test_iqdb_total_body_timeout_keeps_other_engine_candidates(self):
        open_writers = set()
        finished = asyncio.Event()

        async def serve(reader, writer):
            open_writers.add(writer)
            try:
                await reader.readuntil(b"\r\n\r\n")
                writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
                await writer.drain()
                for _ in range(30):
                    writer.write(b"1\r\na\r\n")
                    await writer.drain()
                    await asyncio.sleep(.015)
            except (ConnectionError, asyncio.IncompleteReadError):
                pass
            finally:
                writer.close()
                open_writers.discard(writer)
                finished.set()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        async def reading(_):
            await engines._engine_client.get().get(f"http://127.0.0.1:{port}/")
            return []

        async def succeeds(_):
            return [Candidate("trace.moe", POST)]

        async with server:
            try:
                with patch.dict("os.environ", {}, clear=True), patch.object(engines, "IQDB_BODY_TIMEOUT", .06), \
                     patch.object(engines, "_ENGINES", (("IQDB", reading), ("trace.moe", succeeds))):
                    candidates, errors = await engines.run_engines(b"fixture", timeout=1)
            finally:
                for writer in open_writers:
                    writer.close()
                if open_writers:
                    await asyncio.wait_for(finished.wait(), 1)
        self.assertEqual([item.page_url for item in candidates], [POST])
        self.assertEqual(errors, {"IQDB": "IQDB 响应体读取超时"})

    async def test_engine_traces_connect_upload_and_response_without_query_data(self):
        async def serve(reader, writer):
            wire = (await reader.readuntil(b"\r\n\r\n")).lower()
            size = next((int(line.split(b":", 1)[1]) for line in wire.splitlines()
                         if line.startswith(b"content-length:")), 0)
            await reader.readexactly(size)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        logs = []
        sink = logger.add(lambda line: logs.append(str(line)))
        self.addCleanup(logger.remove, sink)
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        async def upload(data):
            client = engines._engine_client.get()
            await client.post(f"http://127.0.0.1:{port}/search?token=SECRET", content=data)
            return []

        async with server:
            with patch.object(engines, "_ENGINES", (("test", upload),)), \
                 patch.dict("os.environ", {"FIND_SOURCE_PROXY": "", "NO_PROXY": "127.0.0.1"}):
                _, errors = await engines.run_engines(b"test-body", timeout=2)
        self.assertEqual(errors, {})
        text = "".join(logs)
        for stage in ("connect", "upload", "response_headers", "response_body", "response_status"):
            self.assertIn(f"stage={stage}", text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("test-body", text)


class LensReplay(unittest.IsolatedAsyncioTestCase):
    async def test_home_returns_interactive_dom_only_after_matching_root_commit(self):
        browser = CdpBrowser(Path("/tmp/test-browser"), exe="fake", proxy="fake", ua="fake")
        url = "https://www.google.com/?sensitive=test"

        async def navigate(method, params, timeout):
            self.assertEqual(method, "Page.navigate")
            listener = browser._listeners[0]
            listener({"method": "Page.frameNavigated", "params": {"frame": {
                "id": "frame", "loaderId": "stale"}}})
            listener({"method": "Page.frameNavigated", "params": {"frame": {
                "id": "frame", "loaderId": "next", "parentId": "other"}}})
            # The new top-level document commits after the command resolves.
            asyncio.get_running_loop().call_later(.02, listener, {
                "method": "Page.frameNavigated", "params": {"frame": {
                    "id": "frame", "loaderId": "next"}}})
            return {"frameId": "frame", "loaderId": "next"}

        browser.send = AsyncMock(side_effect=navigate)
        browser.evaluate = AsyncMock(return_value={"url": url, "body": True, "ready": "interactive"})
        self.assertEqual(await browser.navigate_dom(url, lens._google_home, timeout=.8), url)
        browser.evaluate.assert_awaited_once()
        self.assertFalse(browser._listeners)

    async def test_home_retries_at_most_once_under_shared_deadline(self):
        browser = unittest.mock.MagicMock()
        browser.navigate_dom = AsyncMock(side_effect=[BrowserError("navigation"), lens._HOME_URL])
        self.assertEqual(await lens._open_home(browser, time.monotonic() + 20), lens._HOME_URL)
        self.assertEqual(browser.navigate_dom.await_count, 2)
        self.assertLessEqual(browser.navigate_dom.await_args_list[0].kwargs["timeout"], 7)
        browser.navigate_dom = AsyncMock(return_value="")
        with self.assertRaisesRegex(lens.EngineError, "主文档未就绪"):
            await lens._open_home(browser, time.monotonic() + 20)
        self.assertEqual(browser.navigate_dom.await_count, 2)

    async def test_lens_upload_navigation_timeout_and_separate_network_failure(self):
        browser = unittest.mock.MagicMock()
        browser.start = AsyncMock()
        browser.send = AsyncMock(return_value={"success": True})
        browser.navigate_dom = AsyncMock(return_value="https://www.google.com/")
        browser.evaluate_object = AsyncMock(return_value="file-picker")
        browser.wait_for = AsyncMock(return_value=False)

        async def evaluate(expr, timeout):
            if expr == lens.PREPARE_JS:
                return "ok"
            if expr == lens.SUBMIT_JS:
                notify = browser.add_listener.call_args.args[0]
                notify({"method": "Network.requestWillBeSent", "params": {
                    "requestId": "42", "request": {"url": "https://lens.google.com/v3/upload?secret=token",
                                                   "method": "POST"}}})
                notify({"method": "Network.loadingFailed", "params": {
                    "requestId": "42", "errorText": "net::ERR_TIMED_OUT"}})
                return "submitted"
            return {"url": "https://www.google.com/"}

        browser.evaluate = AsyncMock(side_effect=evaluate)
        logs = []
        sink = logger.add(lambda line: logs.append(str(line)))
        self.addCleanup(logger.remove, sink)
        with patch.object(lens, "user_cookies", return_value=[]):
            with self.assertRaisesRegex(lens.EngineError, "上传后未进入结果页"):
                await lens._search_once(browser, Path("/tmp/test.png"), "UA", time.monotonic() + 2)
        text = "".join(logs)
        self.assertIn("network=upload outcome=failed error=net::ERR_TIMED_OUT", text)
        self.assertIn("stage=result_extract", text)
        self.assertNotIn("secret=token", text)

    async def test_duplicate_cards_advance_and_exact_tab_reuses_upload(self):
        default = "https://www.google.com/search?udm=26&vsrid=same-upload"
        exact = "https://www.google.com/search?udm=48&vsrid=same-upload&gsessionid=fixture"
        wrappers = [f"https://www.google.com/goto?url={i}" for i in range(5)]
        pages = {
            default: {"url": default, "exactUrl": exact, "results": [],
                      "cards": [{"wrapper": wrapper, "title": "@ChocoQAQ" if index == 3 else "X 示例"}
                                for index, wrapper in enumerate(wrappers)]},
            exact: {"url": exact, "results": [{"url": "https://example.com/exact-post"}], "cards": []},
        }
        destinations = dict(zip(wrappers, (
            POST, POST + "?utm_source=copy", POST.replace("x.com", "twitter.com"),
            "https://x.com/second/status/100", "https://x.com/third/status/200")))

        class Browser:
            location = default
            navigate = AsyncMock()
            navigate_dom = AsyncMock(return_value="https://www.google.com/")
            start = AsyncMock()
            send = AsyncMock(return_value={"success": True})
            wait_for = AsyncMock(return_value=True)
            evaluate_object = AsyncMock(return_value="file-picker")
            add_listener = unittest.mock.MagicMock()

            async def evaluate(self, code, timeout=0):
                if code == lens.EXTRACT_JS:
                    return pages[self.location]
                if code == lens.PREPARE_JS:
                    return "ok"
                if code == lens.SUBMIT_JS:
                    self.location = default
                    return "submitted"
                return ""

            async def url(self):
                return self.location

        browser = Browser()

        async def go(url, **kwargs):
            browser.location = url
            return url

        browser.navigate.side_effect = go
        resolve = AsyncMock(side_effect=lambda client, url, timeout: destinations[url])
        with patch.object(lens, "resolve_goto_http", resolve), patch.object(lens, "user_cookies", return_value=[]):
            candidates, _ = await lens._search_once(
                browser, Path("/tmp/test.png"), "FakeUA", time.monotonic() + 30,
                watermarks=lambda: ["@ChocoQAQ"])
        self.assertEqual(resolve.await_count, 5)
        self.assertEqual(resolve.await_args_list[0].args[1], wrappers[3])
        self.assertEqual(browser.navigate.await_args.args[0], exact)
        self.assertEqual(candidates[0].extra["match"], "exact")
        self.assertEqual(candidates[0].extra["exact_status"], "success")
        self.assertEqual(len(candidates), 4)
        inputs = [call for call in browser.send.await_args_list if call.args[0] == "DOM.setFileInputFiles"]
        self.assertEqual(len(inputs), 1)

    async def test_exact_page_timeout_preserves_default_results(self):
        await self._assert_exact_failure_preserves_default(asyncio.TimeoutError())

    async def test_exact_page_failure_preserves_default_results(self):
        await self._assert_exact_failure_preserves_default(lens.BrowserError("offline"))

    async def _assert_exact_failure_preserves_default(self, error):
        url = "https://www.google.com/search?udm=26&vsrid=fixture"
        page = {"results": [{"url": POST}], "cards": []}
        browser = unittest.mock.MagicMock()
        browser.start = AsyncMock()
        browser.send = AsyncMock(return_value={"success": True})
        browser.navigate_dom = AsyncMock(return_value="https://www.google.com/")
        browser.navigate = AsyncMock(return_value=url)
        browser.wait_for = AsyncMock(return_value=True)
        browser.evaluate_object = AsyncMock(return_value="input")
        browser.url = AsyncMock(return_value=url)
        browser.evaluate = AsyncMock(side_effect=lambda expr, timeout: (
            "ok" if expr == lens.PREPARE_JS else "submitted" if expr == lens.SUBMIT_JS
            else page if expr == lens.EXTRACT_JS else ""))
        with patch.object(lens, "_fetch_exact_page", AsyncMock(side_effect=error)):
            candidates, _ = await lens._search_once(browser, Path("/tmp/test.png"), "FakeUA", time.monotonic() + 30)
        self.assertEqual([candidate.page_url for candidate in candidates], [POST])
        self.assertEqual(candidates[0].extra["exact_status"], "unavailable")


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_redirect_resolves_again_and_public_request_pins_ip(self):
        requests = []

        async def respond(request):
            requests.append((request.url.host, request.headers["Host"], request.extensions["sni_hostname"]))
            return httpx.Response(302, headers={"Location": "https://redirect.test/path"})

        client = httpx.AsyncClient

        async def dns(host, port, **kwargs):
            return [(None, None, None, None, ("127.0.0.1" if host == "redirect.test"
                                              else "93.184.216.34", port))]

        with patch.object(asyncio.get_running_loop(), "getaddrinfo", side_effect=dns), \
             patch.object(source_verification.httpx, "AsyncClient",
                          side_effect=lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs)):
            with self.assertRaises(source_verification.PublicPageUnavailable):
                await source_verification._public_get(
                    "https://public.test/post", limit=500, content="text/html")
        self.assertEqual(requests, [("93.184.216.34", "public.test", "public.test")])

    async def test_proxy_headers_skip_interim_status_and_preserve_location(self):
        pipe = asyncio.StreamReader()
        pipe.feed_data(b"HTTP/1.1 103 Early Hints\r\nLink: </fast>\r\n\r\n"
                       b"HTTP/1.1 302 Found\r\nLocation: https://twitter.com/ChocoQAQ\r\n\r\n")
        pipe.feed_eof()
        status, response = await _headers(pipe)
        self.assertEqual(status, 302)
        self.assertEqual(response["Location"], "https://twitter.com/ChocoQAQ")

    async def test_x_profile_retries_tls_once_then_revalidates_alias_redirect(self):
        html = b'<meta property="og:title" content="Public (@ChocoQAQ)"><meta name="description" content="Bio">'
        target = "https://x.com/ChocoQAQ"
        proxied = AsyncMock(side_effect=[
            ProfileProxyError(35),
            ProfileResponse(302, httpx.Headers({"location": "https://twitter.com/ChocoQAQ"})),
            ProfileResponse(200, httpx.Headers({"content-type": "text/html; charset=utf-8"}), html),
        ])
        resolver = AsyncMock(side_effect=[["93.184.216.34"], ["8.8.8.8"]])
        direct = AsyncMock()
        with patch.dict("os.environ", {"FIND_SOURCE_LENS_PROXY": "http://localhost:1083"}, clear=True), \
             patch.object(source_verification, "fetch_pinned", proxied), \
             patch.object(source_verification, "_public_addresses", resolver), \
             patch.object(source_verification, "_public_get", direct):
            profile = await source_verification.read_public_profile(target)
        self.assertEqual(profile, source_verification.PublicProfile("Public (@ChocoQAQ)", "Bio"))
        self.assertEqual([call.args[0] for call in resolver.await_args_list], ["x.com", "twitter.com"])
        self.assertEqual([call.args[1] for call in proxied.await_args_list],
                         ["93.184.216.34", "93.184.216.34", "8.8.8.8"])
        direct.assert_not_awaited()

    async def test_proxy_blocks_private_redirect_and_does_not_retry_certificate_error(self):
        target = "https://x.com/ChocoQAQ"
        resolver = AsyncMock(return_value=["93.184.216.34"])
        proxied = AsyncMock(return_value=ProfileResponse(
            302, httpx.Headers({"location": "https://127.0.0.1/ChocoQAQ"})))
        with patch.dict("os.environ", {"FIND_SOURCE_X_PROFILE_PROXY": "http://localhost:1083"}, clear=True), \
             patch.object(source_verification, "_public_addresses", resolver), \
             patch.object(source_verification, "fetch_pinned", proxied):
            self.assertIsNone(await source_verification.read_public_profile(target))
            proxied.assert_awaited_once()
            resolver.assert_awaited_once_with("x.com")
            proxied.reset_mock()
            proxied.side_effect = ProfileProxyError(60)
            self.assertIsNone(await source_verification.read_public_profile(target))
            proxied.assert_awaited_once()

    async def test_x_photo_viewer_uses_post_and_ignores_avatar_metadata(self):
        post = "https://x.com/example/status/123"
        avatar = "https://pbs.twimg.com/profile_images/123/photo.jpg"
        media = "https://pbs.twimg.com/media/example?format=jpg&name=large"
        meta = '<meta property="og:image" content="{}">'
        header = httpx.Headers({"content-type": "text/html"})
        resolver = AsyncMock(return_value=["93.184.216.34"])
        with patch.dict("os.environ", {"FIND_SOURCE_LENS_PROXY": "http://localhost:1083"}, clear=True), \
             patch.object(source_verification, "_public_addresses", resolver):
            fetch = AsyncMock(return_value=ProfileResponse(200, header, meta.format(avatar).encode()))
            with patch.object(source_verification, "fetch_pinned", fetch):
                checked = await source_verification.verify_source(post + "/photo/1", photo())
                self.assertEqual(checked.status, "no_media")
                self.assertEqual([str(call.args[0]) for call in fetch.await_args_list], [post])
            fetch = AsyncMock(side_effect=[
                ProfileResponse(200, header, (meta.format(avatar) + meta.format(media)).encode()),
                ProfileResponse(200, httpx.Headers({"content-type": "image/jpeg"}), photo("JPEG")),
            ])
            with patch.object(source_verification, "fetch_pinned", fetch):
                checked = await source_verification.verify_source(post + "/photo/1", photo())
                self.assertEqual(checked.status, "same_image")
                self.assertEqual([str(call.args[0]) for call in fetch.await_args_list], [post, media])

    async def test_public_profile_checks_metadata_identity_and_post_redirect_is_rejected(self):
        url = "https://x.com/ChocoQAQ"
        html = b'<meta property="og:title" content="Example (@ChocoQAQ)"><meta name="description" content="Creator">'
        get = AsyncMock(return_value=(html, "https://twitter.com/ChocoQAQ"))
        with patch.object(source_verification, "_public_get", get):
            result = await source_verification.read_public_profile(url)
            self.assertEqual(result, source_verification.PublicProfile("Example (@ChocoQAQ)", "Creator"))
            redirected_post = await source_verification.verify_source(url + "/status/123", photo())
            self.assertEqual(redirected_post.status, "unavailable")
        get.return_value = (b'<meta property="og:title" content="Log in">', url)
        with patch.object(source_verification, "_public_get", get):
            self.assertIsNone(await source_verification.read_public_profile(url))

    async def test_metadata_and_reencoded_image_prove_a_matching_page(self):
        html = b'<meta property="og:image" content="/photo.jpg"><meta name="author" content="Example credit">'
        get = AsyncMock(side_effect=[(html, "https://public.test/post"), (photo("JPEG"), "")])
        with patch.object(source_verification, "_public_get", get):
            result = await source_verification.verify_source("https://public.test/post", photo())
        self.assertEqual(result, source_verification.Verification("same_image", "Example credit"))
        blank = io.BytesIO()
        Image.new("RGB", (96, 96), "blue").save(blank, "PNG")
        self.assertFalse(source_verification._same_image(photo(), blank.getvalue()))


class AgentRefinementTests(unittest.IsolatedAsyncioTestCase):
    def test_intent_binds_current_or_quoted_image_without_confirmation(self):
        from agent.inbound import Attachment

        with tempfile.TemporaryDirectory() as workspace, patch.dict("os.environ", {"FIND_SOURCE_ENABLED": "on"}):
            current_image = Path(workspace, "current.png")
            quoted_image = Path(workspace, "quoted.png")
            current_image.write_bytes(photo())
            quoted_image.write_bytes(photo())
            view = InboundMessage(user_id="tester")
            for phrase in ("查来源", "帮我查这张图的出处", "这张图谁画的", "我想知道这张图的出处", "这张图的作者是谁"):
                turn = tool.prepare(view, workspace, [Attachment("image", str(current_image))], "", text=phrase)
                self.assertTrue(turn.authorized)
                self.assertFalse(turn.question)
            quoted = Attachment("image", str(quoted_image), quoted=True)
            turn = tool.prepare(view, workspace, [quoted], "", text="找作者")
            self.assertTrue(turn.authorized)
            turn = tool.prepare(view, workspace, [quoted, Attachment("image", str(current_image))], "", text="找图")
            self.assertEqual(turn.path, str(current_image))
            for phrase in ("", "可以", "同意", "它怎么趴键盘上了"):
                self.assertFalse(tool.prepare(view, workspace, [quoted], "", text=phrase).authorized)
            self.assertFalse(tool.prepare(view, workspace, [], str(quoted_image), text="可以").authorized)
            multiple = tool.prepare(view, workspace, [Attachment("image", str(current_image)), quoted,
                Attachment("image", str(quoted_image))], "", text="查来源")
            self.assertFalse(multiple.authorized)
            self.assertIn("哪一张", multiple.question)

    async def test_buffered_agent_response_and_history_keep_the_tool_evidence(self):
        from types import SimpleNamespace
        from agent.agent import Agent
        from agent.session import SessionManager
        from agent.tool_registry import ToolRegistry

        quote = SourceEvidence(POST, kind="post", match="exact", verification="unavailable")
        result = service.FindResult(sources=[quote], vlm_text="错误角色")
        image_turn = tool.ImageSearchTurn("tester", "", query=tool.SearchQuery(
            "fixture", photo(), result, time.monotonic() + 10))
        incorrect = "找不到 X 原帖，角色是错误角色"
        client = SimpleNamespace(
            chat_completion_with_tools=AsyncMock(return_value={"content": incorrect}),
            chat_completion_with_tools_stream=AsyncMock(return_value={"content": incorrect}))
        deltas = AsyncMock()
        with tempfile.TemporaryDirectory() as directory:
            sessions = SessionManager()
            agent = Agent(client, ToolRegistry(), directory, session_manager=sessions)
            with patch.object(agent, "_build_messages", return_value=[{"role": "user", "content": "查来源"}]):
                response = await agent.run("查来源", "tester", content_callback=deltas,
                                           finalize_answer=image_turn.finalize_answer)
        self.assertIn(POST, response)
        self.assertNotIn("错误角色", response)
        self.assertEqual(sessions.get("tester").context[-1]["content"], response)
        client.chat_completion_with_tools_stream.assert_not_awaited()
        deltas.assert_not_awaited()

    async def test_same_turn_reuses_first_search_and_dedups_refinements(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory, "input.png")
            image.write_bytes(photo())
            result = service.FindResult(
                sources=merge_sources([], [Candidate("Lens", POST, similarity=None)]),
                visual=parse_clues('{"watermarks":["@ChocoQAQ"]}'))
            first = AsyncMock(return_value=result)
            extra = AsyncMock(return_value=[Candidate(
                "SearXNG", "https://x.com/ChocoQAQ/status/123",
                similarity=None, extra={"match": "watermark"})])
            verify = AsyncMock(return_value=source_verification.Verification("same_image", "署名"))
            with patch.object(service, "run", first), patch.dict("os.environ", {"FIND_SOURCE_ENABLED": "on"}), \
                 patch.object(source_verification, "lookup_watermark", extra), \
                 patch.object(source_verification, "verify_source", verify):
                token = tool.current.set(tool.ImageSearchTurn("tester", directory, str(image), authorized=True))
                try:
                    initial = json.loads(await tool.find_image_source())
                    self.assertEqual(initial, json.loads(await tool.find_image_source()))
                    first.assert_awaited_once_with(photo(), image_path=str(image), user_id="tester")
                    self.assertIn("[Error]", await tool.find_image_source("verify_source", "foreign-id"))
                    watermark = initial["watermarks"][0]["id"]
                    more = json.loads(await tool.find_image_source("lookup_watermark", watermark))
                    await tool.find_image_source("lookup_watermark", watermark)
                    extra.assert_awaited_once_with("@ChocoQAQ")
                    page_id = next(row["id"] for row in more["sources"] if "ChocoQAQ" in row["url"])
                    checked = json.loads(await tool.find_image_source("verify_source", page_id))
                    self.assertIn("同图页面", checked["summary"])
                    self.assertEqual(checked["remaining_refinements"], 0)
                    self.assertEqual(checked["available_actions"], {})
                    await tool.find_image_source("verify_source", initial["sources"][0]["id"])
                    verify.assert_awaited_once()
                finally:
                    tool.current.reset(token)
            self.assertIn("[Error]", await tool.find_image_source("verify_source", page_id))


if __name__ == "__main__":
    unittest.main()
