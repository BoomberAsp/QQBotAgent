"""Pixiv filtering, pagination and account visibility regressions."""
import asyncio
import json
import os
import sys
import unittest
from datetime import date
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer

from agent import pixiv_search as pixiv
from lib import pixiv_browser


def artwork(pid, rating=0, published="2026-11-24T23:15:00+09:00", **extra):
    return {"id": str(pid), "title": f"作品 {pid}", "xRestrict": rating, "createDate": published,
            "url": f"https://i.pximg.net/c/250x250/img-master/{pid}_p0_square1200.jpg"} | extra


class PixivFiltersTests(unittest.TestCase):
    def test_cli_and_natural_language_produce_the_same_filters(self):
        sample_day = date(2026, 12, 9)
        cmd = "向日葵 --days 30 --min-likes 100 --min-bookmarks 50 --sort popular --rating all-ages"
        natural = "近 30 天发布、至少 100 点赞、收藏数至少 50、按热度排序的全年龄向日葵"
        expected = pixiv.Filters(date(2026, 11, 10), sample_day, "popular", 100, 50)
        self.assertEqual(pixiv.parse(cmd, today=sample_day), ("向日葵", expected))
        self.assertEqual(pixiv.parse(natural, today=sample_day), ("向日葵", expected))
        self.assertEqual(pixiv.parse("向日葵", {"days": 30, "min_likes": 100, "min_bookmarks": 50,
                                              "sort": "popular"}, today=sample_day), ("向日葵", expected))

    def test_rejects_conflicting_missing_or_invalid_filters(self):
        for query in ("向日葵 --days 3 --from 2026-01-01", "向日葵 --from 2026-02-30",
                      "向日葵 --from 2026-03-01 --to 2026-02-01", "向日葵 --sort whatever",
                      "向日葵 --min-likes", "向日葵 --min-likes -1", "--rating r18"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                pixiv.parse(query)
        self.assertEqual(pixiv.parse("全年龄 彩虹")[1].rating, "all-ages")
        self.assertEqual(pixiv.parse("彩虹 --rating R-18G")[1].rating, "r18g")
        self.assertEqual(pixiv.parse("彩虹 不要R-18")[1].rating, "all-ages")


class PixivSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounds_pagination_ranking_uses_distinct_likes_and_bookmarks(self):
        paths = []

        async def get(session, path, params, proxy):
            paths.append((path, params))
            if path.startswith("/ajax/search/"):
                rows = ([artwork(1), artwork(2, rating=1), artwork(3, published="2026-09-01")]
                        if params["p"] == 1 else [artwork(4), artwork(5), artwork(1)])
                return {"illustManga": {"data": rows, "total": 5}}
            pid = int(path.rsplit("/", 1)[-1])
            likes, bookmarks = {1: (125, 90), 4: (106, 150), 5: (5, 300)}[pid]
            return artwork(pid, likeCount=likes, bookmarkCount=bookmarks,
                           urls={"regular": f"https://i.pximg.net/img-master/{pid}_p0_master1200.jpg"})

        filters = pixiv.Filters(date(2026, 11, 10), date(2026, 12, 9), "popular", 100, 50)
        with (patch.dict(os.environ, PIXIV_PHPSESSID="", PIXIV_PREMIUM_SEARCH="0"),
              patch.object(pixiv, "_get", side_effect=get)):
            result = await pixiv.search("向日葵", filters, 2)
        self.assertEqual(result.rank_scope, "candidate_bookmarks")
        self.assertEqual(result.scanned, 5)
        self.assertEqual([item["pixiv"]["id"] for item in result.entries], ["4", "1"])
        self.assertEqual([item["pixiv"]["likes"] for item in result.entries], [106, 125])
        self.assertTrue(result.entries[0]["img_src"].endswith("4_p0_master1200.jpg"))
        self.assertEqual([param["p"] for path, param in paths if path.startswith("/ajax/search/")], [1, 2])
        self.assertEqual(paths[0][1]["mode"], "safe")
        self.assertEqual((paths[0][1]["scd"], paths[0][1]["ecd"]), ("2026-11-10", "2026-12-09"))
        self.assertEqual([path for path, _ in paths[2:]], ["/ajax/illust/1", "/ajax/illust/4", "/ajax/illust/5"])

    async def test_missing_likes_and_restricted_detail_are_never_assumed_valid(self):
        responses = [
            {"illustManga": {"data": [artwork(1), artwork(2)], "total": 2}},
            artwork(1, bookmarkCount=1000),
            artwork(2, rating=2, bookmarkCount=120, likeCount=120),
        ]
        with (patch.dict(os.environ, PIXIV_PHPSESSID=""),
              patch.object(pixiv, "_get", AsyncMock(side_effect=responses))):
            found = await pixiv.search("向日葵", pixiv.Filters(min_likes=100), 4)
        self.assertEqual(found.entries, [])
        self.assertEqual(found.metadata_unavailable, 1)

    async def test_restricted_search_requires_session_and_respects_provider_http_denial(self):
        with (patch.dict(os.environ, PIXIV_PHPSESSID=""),
              patch.object(pixiv, "_get", new_callable=AsyncMock) as upstream):
            with self.assertRaises(pixiv.RestrictedSearch):
                await pixiv.search("测试", pixiv.Filters(rating="r18"), 1)
            upstream.assert_not_awaited()

        requests = []

        async def denied(request):
            requests.append((request.query["mode"], request.cookies.get("PHPSESSID")))
            return web.Response(status=403)

        app = web.Application()
        app.router.add_get("/ajax/search/artworks/{keyword}", denied)
        async with TestServer(app) as server:
            with (patch.object(pixiv, "_ORIGIN", str(server.make_url("/")).rstrip("/")),
                  patch.dict(os.environ, PIXIV_PHPSESSID="fixture", MEDIA_DOWNLOAD_PROXY="", PIXIV_BROWSER="ruyipage"),
                  patch.object(pixiv_browser.Session, "get", new_callable=AsyncMock) as browser):
                with self.assertRaises(pixiv.RestrictedSearch):
                    await pixiv.search("测试", pixiv.Filters(rating="r18"), 1)
                browser.assert_not_awaited()
        self.assertEqual(requests, [("r18", "fixture")])

    async def test_browser_challenge_is_reported_separately_from_age_denial(self):
        async def challenge(_request):
            return web.Response(status=403, headers={"cf-mitigated": "challenge"})

        app = web.Application()
        app.router.add_get("/ajax/search/artworks/{keyword}", challenge)
        async with TestServer(app) as server:
            with (patch.object(pixiv, "_ORIGIN", str(server.make_url("/")).rstrip("/")),
                  patch.dict(os.environ, PIXIV_PHPSESSID="fixture", MEDIA_DOWNLOAD_PROXY="", PIXIV_BROWSER="off")):
                with self.assertRaisesRegex(pixiv.RestrictedSearch, "要求浏览器验证"):
                    await pixiv.search("测试", pixiv.Filters(rating="r18"), 1)
                with self.assertRaisesRegex(pixiv.Unavailable, "browser_challenge"):
                    await pixiv.search("测试", pixiv.Filters(), 1)

    async def test_restricted_ratings_are_filtered_exactly(self):
        page = {"illustManga": {"data": [artwork(1, rating=1), artwork(2, rating=2)], "total": 2}}
        api = AsyncMock(side_effect=[page, artwork(2, rating=2, likeCount=18)])
        with (patch.dict(os.environ, PIXIV_PHPSESSID="fixture", PIXIV_PREMIUM_SEARCH="0"),
              patch.object(pixiv, "_get", api)):
            result = await pixiv.search("测试", pixiv.Filters(rating="r18g"), 1)
        self.assertEqual([entry["pixiv"]["rating"] for entry in result.entries], ["r18g"])
        self.assertEqual(api.await_args_list[1].args[1], "/ajax/illust/2")


    async def test_browser_fallback_reuses_authorized_session_for_search_and_details(self):
        received = []
        proxy = "http://127.0.0.1:1081"
        upstream = AsyncMock(side_effect=pixiv.Unavailable("browser_challenge"))

        async def provide(browser, path, params):
            received.append((browser, path, params))
            browser.active = True
            if path.startswith("/ajax/search/"):
                body = {"illustManga": {"data": [artwork(42, rating=1)], "total": 1}}
            else:
                body = artwork(42, rating=1, likeCount=18)
            return json.dumps({"error": False, "body": body})

        with (patch.dict(os.environ, PIXIV_PHPSESSID="fixture", PIXIV_BROWSER="ruyipage",
                         MEDIA_DOWNLOAD_PROXY=proxy),
              patch.object(pixiv, "_get", upstream),
              patch.object(pixiv_browser.Session, "get", provide)):
            result = await pixiv.search("测试", pixiv.Filters(rating="r18"), 1)
        upstream.assert_awaited_once()
        listing, details = received
        self.assertIs(listing[0], details[0])
        self.assertEqual(listing[0]._config, {"cookie": "fixture", "proxy": proxy})
        self.assertEqual(listing[2]["mode"], "r18")
        self.assertEqual(details[1:], ("/ajax/illust/42", {"full": 1}))
        self.assertEqual(result.entries[0]["pixiv"]["id"], "42")

    async def test_repeated_verification_and_login_redirect_stay_distinct(self):
        for code, message in (
                ("browser_challenge", "要求浏览器验证"),
                ("browser_timeout", "浏览器验证超时"),
                ("login_required", "未授予本轮分级搜索权限")):
            with (self.subTest(code=code),
                  patch.dict(os.environ, PIXIV_PHPSESSID="fixture", PIXIV_BROWSER="ruyipage",
                             MEDIA_DOWNLOAD_PROXY=""),
                  patch.object(pixiv, "_get", side_effect=pixiv.Unavailable("browser_challenge")),
                  patch.object(pixiv_browser.Session, "get", side_effect=pixiv_browser.BrowserError(code))):
                with self.assertRaisesRegex(pixiv.RestrictedSearch, message):
                    await pixiv.search("测试", pixiv.Filters(rating="r18"), 1)


class PixivBrowserTests(unittest.TestCase):
    def test_browser_setting_inherits_web_fetch_and_can_be_disabled(self):
        with patch.dict(os.environ, {"WEB_FETCH_BROWSER": "ruyipage"}, clear=True):
            self.assertTrue(pixiv_browser.enabled())
            with patch.dict(os.environ, PIXIV_BROWSER="off"):
                self.assertFalse(pixiv_browser.enabled())

    def test_accepts_only_the_requested_pixiv_ajax_result(self):
        page = Mock()
        request = {"path": "/ajax/search/artworks/%E6%B5%8B%E8%AF%95", "query": "mode=r18"}
        url = pixiv_browser.ORIGIN + request["path"] + "?" + request["query"]
        page.url = url
        page.run_js.return_value = {"url": url, "text": '{"error":false,"body":{}}'}
        self.assertEqual(pixiv_browser._request(page, request), {"text": '{"error":false,"body":{}}'})
        page.get.assert_called_once_with(url, wait="interactive", timeout=6)
        for target, reason in (
                (url.replace("mode=r18", "mode=safe"), "invalid_response"),
                (url.replace("www.pixiv.net", "example.com"), "invalid_response"),
                ("https://accounts.pixiv.net/login", "login_required"),
                ("about:neterror?e=proxyConnectFailure", "browser_network")):
            with self.subTest(target=target):
                page.url = target
                page.run_js.return_value["url"] = target
                with self.assertRaisesRegex(pixiv_browser.BrowserError, reason):
                    pixiv_browser._request(page, request)

@unittest.skipUnless(os.name == "posix", "RuyiPage workers run under xvfb-run on Linux")
class PixivBrowserProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_reads_results_from_a_pipe_separate_from_diagnostics(self):
        start_process = asyncio.create_subprocess_exec

        worker = """
import json
import os
import sys

json.loads(sys.stdin.readline())  # Session configuration
json.loads(sys.stdin.readline())  # AJAX request
print("browser diagnostic", flush=True)
with os.fdopen(int(sys.argv[1]), "w", encoding="utf-8") as result:
    print(json.dumps({"text": '{"error":false,"body":{}}'}), file=result, flush=True)
"""

        async def start_fixture(*args, **kwargs):
            return await start_process(sys.executable, "-c", worker, args[-1], **kwargs)

        with (patch.object(pixiv_browser.shutil, "which", return_value="/usr/bin/xvfb-run"),
              patch.object(pixiv_browser.asyncio, "create_subprocess_exec", start_fixture)):
            async with pixiv_browser.Session("", None) as browser:
                text = await browser.get("/ajax/illust/42", {"full": 1})
        self.assertEqual(json.loads(text), {"error": False, "body": {}})
