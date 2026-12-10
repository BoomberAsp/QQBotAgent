"""Regression tests for public X post fetching through the normal tool."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from tools import builtin_tools as tools
from plugins import redeem_x_source as source
from lib.reverse_search.profile_transport import ProfileResponse


URL = "https://x.com/example/status/1234567890123456789/photo/1?s=20"
POST = {"__typename": "Tweet", "id_str": "1234567890123456789",
        "user": {"screen_name": "example", "name": "Example"},
        "created_at": "2026-12-10T01:00:00.000Z", "text": "正文第一行\n正文第二行"}


class XWebFetchTests(unittest.IsolatedAsyncioTestCase):
    def test_recognizes_post_aliases_without_matching_lookalike_hosts(self):
        for url in (URL, URL.replace("x.com", "mobile.twitter.com"),
                    "https://x.com/i/web/status/1234567890123456789"):
            self.assertEqual(tools._x_status_id(url), POST["id_str"])
        for url in ("https://x.com.evil.test/example/status/1",
                    "https://evil.test/x.com/example/status/1",
                    "https://x.com@example.test/example/status/1",
                    "https://x.com:8443/example/status/1",
                    "https://x.com/example", "https://x.com/example/status/nope"):
            self.assertFalse(tools._x_status_id(url))

    async def test_tool_uses_shared_token_and_proxy_transport_and_returns_full_text(self):
        content = json.dumps(POST).encode()
        raw = AsyncMock(return_value=(content, 200, "application/json", "", len(content)))
        with patch.object(tools, "_fetch_raw", raw), \
             patch.object(tools, "_archive_tool_result", return_value=""), \
             patch.dict("os.environ", {"REDEEM_CODE_PROXY": "http://127.0.0.1:1083"}, clear=True):
            answer = await tools.web_fetch(URL)
        self.assertIn(POST["text"], answer)
        self.assertIn("@example", answer)
        raw.assert_awaited_once()
        requested = raw.await_args.args[0]
        self.assertIn("/tweet-result?id=" + POST["id_str"], requested)
        self.assertIn("token=" + source.tweet_token(POST["id_str"]), requested)
        self.assertEqual(raw.await_args.kwargs, {"proxy": "http://127.0.0.1:1083", "timeout": 10})

    async def test_missing_deleted_and_mismatched_posts_do_not_return_login_shell(self):
        for payload in ({}, {**POST, "id_str": "999"},
                        {"__typename": "TweetTombstone"}, {**POST, "text": "", "photos": []}):
            body = json.dumps(payload).encode()
            with patch.object(tools, "_fetch_raw", AsyncMock(
                    return_value=(body, 200, "application/json", "", len(body)))):
                self.assertTrue((await tools.web_fetch(URL)).startswith("[WebFetch]"))

    async def test_timeout_and_non_json_stop_without_repeating_generic_fetch(self):
        for result in ("[WebFetch] 抓取超时", (b"<html>Log in</html>", 200, "text/html", "", 20)):
            raw = AsyncMock(return_value=result)
            with patch.object(tools, "_fetch_raw", raw):
                answer = await tools.web_fetch(URL)
            self.assertTrue(answer.startswith("[WebFetch]"))
            self.assertNotIn("Log in", answer)
            raw.assert_awaited_once()

    async def test_proxy_response_is_already_decompressed_and_private_redirect_is_rejected(self):
        reply = ProfileResponse(302, httpx.Headers({"location": "https://127.0.0.1/private"}))
        target = httpx.URL("https://cdn.syndication.twimg.com/tweet-result?id=1")
        def resolve(url):
            if "127.0.0.1" in url:
                raise ValueError("拒绝访问非公网地址")
            return target, "93.184.216.34"
        with patch.object(tools, "_resolve_x_api_target", AsyncMock(return_value=(target, "93.184.216.34"))), \
             patch.object(tools, "_resolve_web_target", side_effect=resolve), \
             patch("lib.reverse_search.profile_transport.fetch_pinned", AsyncMock(return_value=reply)) as fetch:
            result = await tools._fetch_raw(str(target), proxy="http://proxy.test:8080")
        self.assertTrue(result.startswith("[SSRF]"))
        fetch.assert_awaited_once()
        reply = ProfileResponse(200, httpx.Headers({"content-encoding": "gzip",
                    "content-type": "application/json"}), b'{"text":"ok"}')
        with patch("lib.reverse_search.profile_transport.fetch_pinned", AsyncMock(return_value=reply)):
            response = await tools._fetch_web_hop(target, "93.184.216.34", 3, proxy="http://proxy.test:8080")
        self.assertEqual(response.json(), {"text": "ok"})

    async def test_fixed_x_api_dns_uses_pinned_resolver_and_rejects_private_answers(self):
        target = httpx.URL("https://cdn.syndication.twimg.com/tweet-result?id=20")
        reply = ProfileResponse(200, httpx.Headers(), json.dumps({
            "Answer": [{"type": 1, "data": "93.184.216.34"}]}).encode())
        fetch = AsyncMock(return_value=reply)
        with patch("lib.reverse_search.profile_transport.fetch_pinned", fetch):
            resolved, address = await tools._resolve_x_api_target(str(target), "http://proxy.test")
            self.assertEqual((resolved, address), (target, "93.184.216.34"))
            self.assertEqual(fetch.await_args.args[1], "8.8.8.8")
            self.assertEqual(fetch.await_args.args[0].host, "dns.google")
            fetch.return_value = ProfileResponse(200, httpx.Headers(), json.dumps({
                "Answer": [{"type": 1, "data": "127.0.0.1"}]}).encode())
            with self.assertRaises(ValueError):
                await tools._resolve_x_api_target(str(target), "http://proxy.test")

    async def test_general_pages_still_use_existing_static_html_path(self):
        content = b"<html><body><p>General article</p></body></html>"
        raw = AsyncMock(return_value=(content, 200, "text/html", "", len(content)))
        with patch.object(tools, "_fetch_raw", raw), patch.object(tools, "_archive_tool_result", return_value=""):
            text = await tools.web_fetch("https://example.com/article")
        self.assertIn("General article", text)
        raw.assert_awaited_once_with("https://example.com/article")

    async def test_redeem_code_default_fetcher_contract_is_preserved(self):
        from types import SimpleNamespace
        fetch = AsyncMock(return_value=json.dumps(POST))
        with patch.object(source, "_crc", return_value=SimpleNamespace(_fetch_url=fetch)):
            self.assertEqual(await source.fetch_tweet(POST["id_str"]), POST)
        self.assertTrue(fetch.await_args.kwargs["use_proxy"])


if __name__ == "__main__":
    unittest.main()
