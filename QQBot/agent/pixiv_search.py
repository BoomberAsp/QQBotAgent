"""Bounded read-only search against Pixiv's web endpoints."""
import asyncio
import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

import aiohttp

from lib import pixiv_browser
from lib.media_download import _configured_proxy, validate_url

_ORIGIN = pixiv_browser.ORIGIN
RESTRICTED_EMPTY = "Pixiv 本轮未返回受限作品。请确认账号已通过年龄要求并允许显示所选分级。"
_BROWSER_CHALLENGE_NOTICE = "Pixiv 对当前登录请求要求浏览器验证，暂时无法确认账号的分级查看权限"
_BROWSER_NOTICES = {
    "browser_challenge": _BROWSER_CHALLENGE_NOTICE,
    "browser_unavailable": "Pixiv 要求浏览器验证，但当前浏览器回退不可用",
    "browser_network": "Pixiv 要求浏览器验证，但当前浏览器未能连接到 Pixiv",
    "browser_timeout": "Pixiv 浏览器验证超时，暂时无法确认账号的分级查看权限",
}
_TOKYO = timezone(timedelta(hours=9))
_MAX_PAGES = 3
_MAX_DETAILS = 12
_SLOTS = asyncio.Semaphore(3)
_ID = re.compile(r"[0-9]{1,16}")
_RATINGS = {"all-ages": 0, "r18": 1, "r18g": 2}
_SORTS = {"latest", "oldest", "popular", "likes", "bookmarks"}
_STATISTICS = {"bookmarks": "bookmarkCount", "likes": "likeCount", "views": "viewCount"}
_FLAGS = {"days": "days", "from": "start_date", "to": "end_date", "sort": "sort",
          "min-likes": "min_likes", "min-bookmarks": "min_bookmarks", "rating": "rating"}
_SORT_ZH = {"热度": "popular", "热门度": "popular", "点赞": "likes", "收藏": "bookmarks",
            "时间": "latest", "发布时间": "latest"}
_NATURAL = (
    ("dates", re.compile(r"(\d{4}-\d{2}-\d{2})\s*(?:至|到|~|～)\s*(\d{4}-\d{2}-\d{2})(?:期间|内)?(?:发布|上传)?")),
    ("days", re.compile(r"(?:最近|过去|近)\s*([0-9]{1,4}|一|两|三|七|十|三十)\s*(天|周|个月)(?:内)?(?:发布|上传)?")),
    ("min_likes", re.compile(r"(?:点赞(?:数|量)?\s*(?:至少|不少于)|(?:至少|不少于)\s*(?=[0-9]+\s*(?:个)?(?:点赞|赞)))\s*([0-9]+)(?:\s*(?:个)?(?:点赞(?:数|量)?|赞))?|([0-9]+)\s*(?:个)?(?:点赞|赞)(?:以上|起)")),
    ("min_bookmarks", re.compile(r"(?:收藏(?:数|量)?\s*(?:至少|不少于)|(?:至少|不少于)\s*(?=[0-9]+\s*(?:个)?收藏))\s*([0-9]+)(?:\s*(?:个)?收藏(?:数|量)?)?|([0-9]+)\s*(?:个)?收藏(?:以上|起)")),
    ("sort", re.compile(r"按\s*(热度|热门度|点赞|收藏|发布时间|时间)(?:数|量)?(?:从高到低|降序|排序)?|最新")),
    ("rating", re.compile(r"(?:不要|排除|不含)\s*R-?18G?(?![a-z0-9])|全年龄|(?<![a-z0-9])R-?18G?(?![a-z0-9])", re.I)),
)


class Unavailable(Exception):
    """A bounded, safe-to-log upstream failure code."""


class RestrictedSearch(ValueError):
    """The provider requires the operator's authorized Pixiv session."""


@dataclass(frozen=True)
class Filters:
    start_date: date | None = None
    end_date: date | None = None
    sort: str = "latest"
    min_likes: int | None = None
    min_bookmarks: int | None = None
    rating: str = "all-ages"

    def summary(self):
        return {"start_date": self.start_date.isoformat() if self.start_date else "",
                "end_date": self.end_date.isoformat() if self.end_date else "",
                "sort": self.sort, "min_likes": self.min_likes, "min_bookmarks": self.min_bookmarks,
                "rating": self.rating}


def _set_option(values, key, value):
    if key in values and str(values[key]).lower() != str(value).lower():
        raise ValueError("同一项 Pixiv 筛选条件有多个不同的值")
    values[key] = value


def extract_natural(text):
    """Extract only explicit filters; leave the remaining search words intact."""
    found = {}
    for key, pattern in _NATURAL:
        def remove(match):
            if key == "dates":
                _set_option(found, "start_date", match[1])
                _set_option(found, "end_date", match[2])
            elif key == "days":
                number = {"一": 1, "两": 2, "三": 3, "七": 7, "十": 10, "三十": 30}.get(match[1], match[1])
                _set_option(found, key, int(number) * {"天": 1, "周": 7, "个月": 30}[match[2]])
            elif key == "rating":
                value = match[0].lower()
                _set_option(found, key, ("all-ages" if not value.startswith("r") else value.replace("-", "")))
            elif key == "sort":
                _set_option(found, key, _SORT_ZH.get(match[1], "latest"))
            else:
                _set_option(found, key, match[1] or match[2])
            return " "
        text = pattern.sub(remove, text)
    if found:
        text = re.sub(r"(?:^|[\s，、,；;])的(?=\s|[\u3400-\u9fff]|$)", " ", text)
        text = re.sub(r"[\s，、,；;]+", " ", text).strip(" 。！!？?")
    return text, found


def _integer(value, maximum, label):
    if value is None:
        return None
    if type(value) is int and 0 <= value <= maximum:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value) and int(value) <= maximum:
        return int(value)
    raise ValueError(f"{label}须为 0 到 {maximum} 的整数")


def _date(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日期请使用 YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("Pixiv 筛选日期无效") from None


def parse(query, options=None, *, today=None):
    # /搜图 options follow the keyword. Structured tool options share validation.
    parts = re.split(r"(?<!\S)(?=--)", query.strip())
    words, values = extract_natural(parts[0].strip())
    for part in parts[1:]:
        match = re.fullmatch(r"--([a-z-]+)(?:=|\s+)(\S+)\s*", part)
        if not match or match[1] not in _FLAGS:
            raise ValueError("Pixiv 筛选参数格式无效")
        _set_option(values, _FLAGS[match[1]], match[2])
    if options is not None:
        if not isinstance(options, dict) or not options.keys() <= set(_FLAGS.values()):
            raise ValueError("Pixiv 筛选参数无效")
        for key, value in options.items():
            _set_option(values, key, value)
    if not words or words in (".", ".."):
        raise ValueError("请提供 Pixiv 搜图关键词")
    start, end = _date(values.get("start_date")), _date(values.get("end_date"))
    days = _integer(values.get("days"), 3650, "最近天数")
    if days is not None:
        if not days or start or end:
            raise ValueError("最近天数须大于 0，且不能与起止日期同时使用")
        end = today or datetime.now(_TOKYO).date()
        start = end - timedelta(days=days - 1)
    if start and end and start > end:
        raise ValueError("起始日期不能晚于截止日期")
    sort, rating = values.get("sort", "latest"), values.get("rating", "all-ages")
    if isinstance(rating, str):
        rating = {"r-18": "r18", "r-18g": "r18g", "全年龄": "all-ages"}.get(rating.lower(), rating.lower())
    if not isinstance(sort, str) or sort not in _SORTS:
        raise ValueError("排序请选择 latest、oldest、popular、likes 或 bookmarks")
    if not isinstance(rating, str) or rating not in _RATINGS:
        raise ValueError("年龄分级请选择 all-ages、r18 或 r18g")
    return words, Filters(start, end, sort, _integer(values.get("min_likes"), 999999999, "点赞数"),
                          _integer(values.get("min_bookmarks"), 999999999, "收藏数"), rating)


@dataclass
class Results:
    entries: list
    scanned: int
    metadata_unavailable: int
    rank_scope: str


async def _get(session, path, params, proxy):
    async with _SLOTS:
        async with session.get(_ORIGIN + path, params=params, proxy=proxy, allow_redirects=False) as response:
            if response.status != 200:
                if response.headers.get("cf-mitigated", "").lower() == "challenge":
                    raise Unavailable("browser_challenge")
                if 300 <= response.status < 400:
                    if urlsplit(response.headers.get("Location", "")).hostname == "accounts.pixiv.net":
                        raise Unavailable("login_required")
                raise Unavailable(f"http_{response.status}")
            data = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                data.extend(chunk)
                if len(data) > pixiv_browser.MAX_BYTES:
                    raise Unavailable("response_too_large")
    return _parse_body(data)


def _parse_body(data):
    try:
        result = json.loads(data)
        if result["error"] is not False or not isinstance(result["body"], dict):
            raise Unavailable("api_rejected")
        return result["body"]
    except (ValueError, KeyError, TypeError) as exc:
        raise Unavailable("invalid_response") from exc


def _metadata(item):
    result = {"id": item["id"]}
    timestamp = item.get("createDate")
    if isinstance(timestamp, str):
        try:
            dt = datetime.fromisoformat(timestamp)
            result["published_date"] = (dt.astimezone(_TOKYO).date() if dt.tzinfo else dt.date()).isoformat()
        except (ValueError, OverflowError):
            pass
    if type(item.get("xRestrict")) is int:
        result["rating"] = next((key for key, number in _RATINGS.items() if number == item["xRestrict"]), "")
    for key, field in _STATISTICS.items():
        value = item.get(field)
        if type(value) is int and value >= 0:
            result[key] = value
    return result


def _passes(meta, filters, *, details=False, ranking=""):
    """Return None when a required field is missing."""
    if "rating" not in meta:
        return None
    if meta["rating"] != filters.rating:
        return False
    if filters.start_date or filters.end_date:
        published = meta.get("published_date")
        if not published:
            return None
        if ((filters.start_date and published < filters.start_date.isoformat())
                or (filters.end_date and published > filters.end_date.isoformat())):
            return False
    if details:
        for field, minimum in (("likes", filters.min_likes), ("bookmarks", filters.min_bookmarks)):
            if minimum is not None:
                if field not in meta:
                    return None
                if meta[field] < minimum:
                    return False
        if ranking and ranking not in meta:
            return None
    return True


def _image(item):
    urls = item.get("urls")
    candidates = [urls.get("regular"), urls.get("original")] if isinstance(urls, dict) else []
    for url in (*candidates, item.get("url")):
        try:
            if (validate_url(url) == "i.pximg.net"
                    and urlsplit(url).path.rsplit("/", 1)[-1].startswith(item["id"] + "_p")):
                return url
        except ValueError:
            continue
    return ""


async def search(keyword, filters, limit):
    cookie = os.environ.get("PIXIV_PHPSESSID", "").strip()
    if cookie and not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", cookie):
        raise Unavailable("invalid_session_configuration")
    if filters.rating != "all-ages" and not cookie:
        raise RestrictedSearch("所选 Pixiv 分级需要服务端配置有查看权限的 Pixiv 会话")
    premium = bool(cookie) and os.environ.get("PIXIV_PREMIUM_SEARCH") == "1"
    local_sort = {"likes": "likes", "bookmarks": "bookmarks",
                  "popular": "" if premium else "bookmarks"}.get(filters.sort, "")
    order = "popular_d" if premium and filters.sort == "popular" else "date" if filters.sort == "oldest" else "date_d"
    params = {"word": keyword, "order": order, "mode": "safe" if filters.rating == "all-ages" else "r18",
              "type": "all", "s_mode": "s_tag_tc"}
    if filters.start_date:
        params["scd"] = filters.start_date.isoformat()
    if filters.end_date:
        params["ecd"] = filters.end_date.isoformat()
    if premium and filters.min_bookmarks is not None:
        params["blt"] = filters.min_bookmarks
    headers = {"Accept": "application/json", "Referer": _ORIGIN + "/", "User-Agent": "QQBotAgent-Media/1.0"}
    if filters.rating != "all-ages" or (premium and (filters.sort == "popular" or filters.min_bookmarks is not None)):
        headers["Cookie"] = "PHPSESSID=" + cookie
    items, seen, scanned, missing = [], set(), 0, 0
    path = "/ajax/search/artworks/" + quote(keyword, safe="")
    proxy = _configured_proxy()
    browser = pixiv_browser.Session(cookie if "Cookie" in headers else "", proxy)
    browser_enabled = pixiv_browser.enabled()
    request_errors = (Unavailable, aiohttp.ClientError, OSError, TimeoutError)

    async def get(path, params):
        if not browser.active:
            try:
                return await _get(session, path, params, proxy)
            except Unavailable as error:
                if not browser_enabled or str(error) != "browser_challenge":
                    raise
        try:
            return _parse_body(await browser.get(path, params))
        except pixiv_browser.BrowserError as error:
            raise Unavailable(str(error)) from error

    async with asyncio.timeout(35):
        async with aiohttp.ClientSession(headers=headers, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
                                         timeout=aiohttp.ClientTimeout(total=8)) as session, browser:
            for page in range(1, _MAX_PAGES + 1):
                try:
                    body = await get(path, params | {"p": page})
                except Unavailable as error:
                    if filters.rating != "all-ages" and str(error) in _BROWSER_NOTICES:
                        raise RestrictedSearch(_BROWSER_NOTICES[str(error)]) from error
                    if filters.rating != "all-ages" and str(error) in {"http_401", "http_403", "api_rejected", "login_required"}:
                        raise RestrictedSearch("Pixiv 未授予本轮分级搜索权限，请检查登录和年龄显示设置") from error
                    raise
                except aiohttp.ClientError as error:
                    raise Unavailable("network") from error
                listing = body.get("illustManga")
                rows = listing.get("data") if isinstance(listing, dict) else None
                if not isinstance(rows, list):
                    raise Unavailable("invalid_search_results")
                for item in rows[:60]:
                    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not _ID.fullmatch(item["id"]):
                        continue
                    if item["id"] in seen:
                        continue
                    seen.add(item["id"])
                    scanned += 1
                    matched = _passes(_metadata(item), filters)
                    if matched is not False:
                        items.append(item)
                total = listing.get("total")
                if not rows or (type(total) is int and scanned >= total) or len(items) >= _MAX_DETAILS:
                    break
            ranked = []
            denied = 0
            browser_error = ""
            for offset in range(0, min(len(items), _MAX_DETAILS), 3):
                batch = items[offset:offset + 3]
                details = await asyncio.gather(
                    *(get("/ajax/illust/" + item["id"], {"full": 1}) for item in batch),
                    return_exceptions=True,
                )
                for item, detail in zip(batch, details):
                    if isinstance(detail, request_errors):
                        missing += 1
                        if isinstance(detail, Unavailable):
                            denied += str(detail) in {"http_401", "http_403", "login_required", "api_rejected"}
                            if str(detail) in _BROWSER_NOTICES:
                                browser_error = str(detail)
                        continue
                    if isinstance(detail, BaseException):
                        raise detail
                    if detail.get("id") != item["id"]:
                        missing += 1
                        continue
                    full = item | detail
                    meta = _metadata(full)
                    matched = _passes(meta, filters, details=True, ranking=local_sort)
                    if matched is None:
                        missing += 1
                    elif matched:
                        image = _image(full)
                        if image:
                            ranked.append({"title": full.get("title"), "url": _ORIGIN + "/artworks/" + meta["id"],
                                           "img_src": image, "pixiv": meta})
                        else:
                            missing += 1
                if not local_sort and len(ranked) >= limit:
                    break
    if not ranked and filters.rating != "all-ages":
        if browser_error:
            raise RestrictedSearch(_BROWSER_NOTICES[browser_error])
        if denied:
            raise RestrictedSearch("Pixiv 未返回当前账号可查看的作品详情，请检查登录和年龄显示设置")
    if local_sort:
        ranked.sort(key=lambda entry: entry["pixiv"][local_sort], reverse=True)
    rank_scope = ("candidate_" + local_sort if local_sort else "pixiv_order")
    return Results(ranked[:limit], scanned, missing, rank_scope)
