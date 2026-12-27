"""Recover a Bilibili video from a rendered QQ mini-app preview."""

import asyncio
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
from html import unescape
from importlib.util import find_spec
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
from threading import Lock
import time
import unicodedata
from urllib.parse import urlencode, urlsplit

import httpx
from nonebot import logger
import numpy as np
from PIL import Image, ImageOps

from lib import ocr_client


_API = "https://api.bilibili.com/"
_QQ_PREVIEW_HOST = "qq.ugcimg.cn"
_COVER_SUFFIXES = (".hdslb.com", ".biliimg.com")
_BV = re.compile(r"BV[0-9A-Za-z]{10}")
_WBI_ORDER = (46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
              27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
              37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
              22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52)
_HEADERS = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/130.0.0.0 Mobile Safari/537.36",
            "Accept-Encoding": "identity"}
_PREVIEW_SIZE = (716, 528)
_COMPARE_SIZE = (160, 90)
_MAX_IMAGE_BYTES = 2 * 1024 * 1024
_MAX_COVERS = 9
_AUTHOR_PROMPT = "逐字转写这张图中唯一一行 B 站 UP 主昵称，保留下划线等符号，只输出昵称。看不清时输出空文本。"
_OCR_LOCK = Lock()
_LOOKUP_LOCK = asyncio.Lock()
_CACHE = OrderedDict()
_wbi_cache = (0.0, "")
_next_ocr_warning = 0.0
_diagnostic = ContextVar("bili_card_diagnostic", default=None)


@contextmanager
def diagnostics():
    """One safe summary per resolution. The Host can attach the generated card ref."""
    current = _diagnostic.get()
    if current is not None:
        yield current
        return
    fields = {}
    token = _diagnostic.set(fields)
    started = time.monotonic()
    try:
        yield fields
    finally:
        _diagnostic.reset(token)
        if "stage" in fields:
            fields["elapsed_ms"] = round((time.monotonic() - started) * 1000)
            logger.info("[bili_card] {}", json.dumps(fields, separators=(",", ":"), allow_nan=False))


def _step(stage, **counts):
    trace = _diagnostic.get()
    if trace is not None:
        trace.update(stage=stage, **counts)
        trace.pop("reason", None)


def link_failure(reason, status=None):
    _step("direct_link", link_failure=reason, link_status=status)


def _problem(reason, **metrics):
    # Never log URLs, names, titles, OCR output, API payloads or exception messages.
    trace = _diagnostic.get()
    if trace is not None:
        trace.setdefault("reason", reason)
        trace.update(metrics)


@dataclass(frozen=True)
class Video:
    bvid: str
    title: str
    author: str
    summary: str
    duration: int = 0
    category: str = ""


@dataclass(frozen=True)
class _Candidate:
    video: Video
    owner_id: str
    cover_url: str


class _DetailsBlocked(Exception):
    """Bilibili's public video detail endpoint is restricted or rate-limited."""


def _https_url(value):
    if not isinstance(value, str) or len(value) > 2048 or "\\" in value:
        return None
    try:
        url = urlsplit(unescape(value).strip())
        if url.scheme == "https" and url.hostname and url.port in (None, 443) and url.username is None:
            return url
    except ValueError:
        pass
    return None


def preview_url(value):
    url = _https_url(value)
    return url._replace(fragment="").geturl() if url and url.hostname == _QQ_PREVIEW_HOST else ""


def _cover_url(value):
    if not isinstance(value, str):
        return ""
    if value.startswith("//"):
        value = "https:" + value
    elif value.startswith("http://"):
        value = "https://" + value[7:]
    url = _https_url(value)
    if not url or not url.hostname.endswith(_COVER_SUFFIXES):
        return ""
    path = url.path.partition("@")[0]
    if not re.search(r"\.(?:jpe?g|png|webp)$", path, re.I):
        return ""
    # Request a small CDN rendition so oversized originals do not exclude candidates.
    return url._replace(path=path + "@320w.webp", query="", fragment="").geturl()


async def _read(client, url, content_type, limit, *, report_block=False):
    async with client.stream("GET", url) as response:
        if response.status_code != 200:
            _problem("http_status", http_status=response.status_code)
            if report_block and response.status_code in (412, 429):
                raise _DetailsBlocked
            return b""
        if not response.headers.get("content-type", "").lower().startswith(content_type):
            _problem("unexpected_content_type")
            return b""
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > limit:
                _problem("response_too_large")
                return b""
            data.extend(chunk)
        if not data:
            _problem("empty_response")
        return bytes(data)


async def _api(client, path, query="", *, guest_nav=False, report_block=False):
    body = await _read(client, _API + path + ("?" + query if query else ""), "application/json",
                       512 * 1024, report_block=report_block)
    payload = json.loads(body) if body else {}
    if not isinstance(payload, dict):
        _problem("invalid_api_payload")
        return {}
    if report_block and payload.get("code") in (-412, -429):
        _problem("details_restricted", api_code=payload["code"])
        raise _DetailsBlocked
    if payload.get("code") == 0 or guest_nav:
        data = payload.get("data")
        if isinstance(data, dict):
            return data
    code = payload.get("code")
    _problem("api_rejected", api_code=code if type(code) is int else None)
    return {}


async def _wbi_key(client):
    global _wbi_cache
    expires, key = _wbi_cache
    if expires > time.monotonic():
        return key
    nav = await _api(client, "x/web-interface/nav", guest_nav=True)
    images = nav.get("wbi_img") or {}
    if not isinstance(images, dict):
        return ""
    names = [PurePosixPath(urlsplit(str(images.get(field) or "")).path).stem
             for field in ("img_url", "sub_url")]
    if not all(re.fullmatch(r"[0-9a-f]{32}", name) for name in names):
        return ""
    combined = "".join(names)
    key = "".join(combined[index] for index in _WBI_ORDER)[:32]
    _wbi_cache = (time.monotonic() + 900, key)
    return key


def _author_key(name):
    plain = unicodedata.normalize("NFKC", unescape(re.sub(r"<[^>]*>", "", str(name or ""))))
    return re.sub(r"[\s_!'()*]+", "", plain).casefold()


def _open_image(body):
    if not body:
        return None
    try:
        with Image.open(BytesIO(body), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height <= 4_000_000:
                return image.convert("RGB")
    except (OSError, Image.DecompressionBombError):
        pass
    return None


def _pixels(image):
    return np.asarray(ImageOps.fit(image, _COMPARE_SIZE), dtype=np.float32) / 255


def _warn_ocr_unavailable(reason):
    global _next_ocr_warning
    now = time.monotonic()
    if now >= _next_ocr_warning:
        _next_ocr_warning = now + 600
        logger.warning("[bili_card] Preview OCR unavailable ({}). Check OCR_MODEL or the local EasyOCR installation.", reason)


def _preview_parts(body):
    image = _open_image(body)
    if image is None or image.width < 320 or abs(image.width / image.height - 716 / 528) > 0.04:
        return None, None
    image = image.resize(_PREVIEW_SIZE, Image.Resampling.LANCZOS)
    strip = np.asarray(image.crop((92, 49, 550, 94)))
    pink = (strip[:, :, 0] > 225) & (strip[:, :, 1] < 180) & (strip[:, :, 2] > 75)
    columns = np.flatnonzero(pink.sum(axis=0) > 16)
    if not len(columns) or columns[0] < 22:
        return None, None
    name = image.crop((92, 49, 88 + int(columns[0]), 94)).convert("L")
    name = ImageOps.expand(name, border=4, fill=255)
    return name, _pixels(image.crop((29, 111, 686, 481)))


def _nickname(value):
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKC", value.strip())
    if (not re.fullmatch(r"[\w .·・-]{2,50}", value)
            or value.casefold() in {"无法识别", "看不清", "未识别", "没有文字", "null", "none"}):
        return ""
    author = _author_key(value)
    return author if 2 <= len(author) <= 35 else ""


def _qwen_nickname(message):
    if not isinstance(message, dict):
        return ""
    result = message.get("ocr_result")
    processed = result.get("processed_text") if isinstance(result, dict) else None
    for value in (processed, message.get("content")):
        if not isinstance(value, str) or len(value) > 8000:
            continue
        value = value.strip()
        if fenced := re.fullmatch(r"```(?:json|text)?\s*(.*?)\s*```", value, re.I | re.S):
            value = fenced[1]
        if value.startswith("["):
            try:
                entries = json.loads(value)
            except ValueError:
                continue
            if not 1 <= len(entries) <= 4 or not all(
                isinstance(row, dict) and isinstance(row.get("text"), str) for row in entries
            ):
                continue
            value = "".join(row["text"] for row in entries)
        if nickname := _nickname(value):
            return nickname
    return ""


def _missing_local_ocr():
    return [package for package in ("easyocr", "torch") if find_spec(package) is None]


def _recognize_local(name):
    from lib.ocr_engine import _get_reader
    if not _OCR_LOCK.acquire(blocking=False):
        _problem("local_ocr_busy")
        return ""
    try:
        rows = _get_reader(download_enabled=False).recognize(np.asarray(name), detail=1)
    except (ImportError, OSError, RuntimeError) as exc:
        _problem("local_ocr_error", exception=type(exc).__name__)
        _warn_ocr_unavailable(type(exc).__name__)
        return ""
    finally:
        _OCR_LOCK.release()
    if len(rows) != 1 or rows[0][2] < 0.45:
        _problem("local_ocr_unreliable", rows=len(rows))
        return ""
    return _nickname(rows[0][1])


async def _read_preview(body, config):
    name, cover = await asyncio.to_thread(_preview_parts, body)
    if name is None:
        _problem("invalid_image_or_layout")
        return "", None
    _step("ocr")
    if config:
        try:
            crop = name.resize((name.width * 2, name.height * 2), Image.Resampling.LANCZOS)
            response = await ocr_client.request_ocr(crop, config, _AUTHOR_PROMPT, timeout=6, max_tokens=160)
            if author := _qwen_nickname(response):
                return author, cover
            _problem("invalid_nickname")
        except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            _problem("ocr_error", exception=type(exc).__name__, ocr_status=status)
            if _missing_local_ocr():
                _warn_ocr_unavailable("OCR_MODEL " + type(exc).__name__)
                return "", None
    if not _missing_local_ocr():
        _step("local_ocr")
        return await asyncio.to_thread(_recognize_local, name), cover
    return "", None


def _duration(value):
    if type(value) is int:
        return max(value, 0)
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,4}(?::[0-9]{1,2}){1,2}", value):
        return 0
    seconds = 0
    for part in value.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds


async def _author_covers(client, author):
    _step("navigation")
    key = await _wbi_key(client)
    if not key:
        _problem("missing_navigation_data")
        return []
    params = {"search_type": "bili_user", "keyword": author, "page": 1, "wts": int(time.time())}
    query = urlencode(sorted(params.items()))
    signature = hashlib.md5((query + key).encode(), usedforsecurity=False).hexdigest()
    _step("author_search")
    search = await _api(client, "x/web-interface/wbi/search/type", query + "&w_rid=" + signature)
    users = [row for row in (search.get("result") or []) if isinstance(row, dict) and row.get("mid")
             and isinstance(row.get("uname"), str) and _author_key(row["uname"]) == author]
    if not 1 <= len(users) <= 3:
        _problem("author_not_found" if not users else "ambiguous_author", exact_authors=len(users))
        return []
    _step("candidates", exact_authors=len(users))
    covers = {}
    for user in users:
        for row in (user.get("res") or [])[:3]:
            if not isinstance(row, dict):
                continue
            bvid = str(row.get("bvid") or "")
            url = _cover_url(row.get("pic"))
            if _BV.fullmatch(bvid) and url:
                title = row.get("title")
                video = Video(bvid, title.strip() if isinstance(title, str) else "", user["uname"],
                              row.get("desc") or "", _duration(row.get("duration")))
                covers.setdefault(bvid, _Candidate(video, str(user["mid"]), url))
    return list(covers.values())[:_MAX_COVERS]


def _scores(preview, covers):
    # Coordinates refer to the normalized 160 x 90 cover, not the full card.
    mask = np.ones(preview.shape[:2], dtype=bool)
    mask[25:58, 62:98] = False  # central play button
    mask[:15, 118:] = False     # top-right QQ badge
    mask[:4] = mask[-15:] = False
    mask[:, :3] = mask[:, -3:] = False
    target = preview[mask].ravel()
    if target.std() <= 0.01:
        return []
    scores = []
    for candidate, body in covers:
        image = _open_image(body)
        if image is None:
            continue
        sample = _pixels(image)[mask].ravel()
        if sample.std() > 0.01:
            scores.append((float(np.corrcoef(target, sample)[0, 1]), float(np.abs(target - sample).mean()), candidate))
    return sorted(scores, key=lambda score: score[0], reverse=True)


async def _lookup(url, ocr_config=None):
    async with httpx.AsyncClient(headers=_HEADERS, trust_env=False, follow_redirects=False, timeout=4,
                                 limits=httpx.Limits(max_connections=4)) as client:
        _step("preview_download")
        body = await _read(client, url, "image/", _MAX_IMAGE_BYTES)
        if not body:
            _problem("empty_preview")
            return None
        _step("preview_crop")
        author, preview = await _read_preview(body, ocr_config)
        if not author:
            _problem("unreadable_author")
            return None
        candidates = await _author_covers(client, author)
        if len(candidates) < 2:
            _problem("insufficient_candidates", candidates=len(candidates))
            return None
        _step("cover_download", candidates=len(candidates))
        bodies = await asyncio.gather(*(_read(client, item.cover_url, "image/", _MAX_IMAGE_BYTES) for item in candidates),
                                      return_exceptions=True)
        available = [(item, data) for item, data in zip(candidates, bodies) if isinstance(data, bytes) and data]
        if len(available) != len(candidates):
            failures = [type(data).__name__ for data in bodies if isinstance(data, Exception)]
            _problem("incomplete_downloads", downloaded=len(available), exceptions=failures)
            return None
        _step("cover_match", downloaded=len(available))
        ranked = await asyncio.to_thread(_scores, preview, available)
        if len(ranked) != len(candidates):
            _problem("unscorable_covers", ranked=len(ranked))
            return None
        score, error, selected = ranked[0]
        gap = score - ranked[1][0]
        metrics = dict(score=round(score, 5), error=round(error, 5), gap=round(gap, 5))
        for rejected, reason in ((score < 0.98, "low_score"), (error > 0.04, "high_error"),
                                 (gap < 0.1, "ambiguous_cover")):
            if rejected:
                _problem(reason, **metrics)
                return None
        _step("details", **metrics)
        bvid = selected.video.bvid
        try:
            video = await _api(client, "x/web-interface/view", urlencode({"bvid": bvid}), report_block=True)
        except _DetailsBlocked:
            # The exact author and unique cover already match a video in Bilibili's public results.
            if not selected.video.title:
                _problem("restricted_missing_title", missing_title=True)
                return None
            _step("details_fallback")
            return selected.video
        account = video.get("owner") or {}
        title = video.get("title")
        if (not isinstance(account, dict) or video.get("bvid") != bvid or str(account.get("mid")) != selected.owner_id
                or not isinstance(title, str) or not title.strip() or _author_key(account.get("name")) != author):
            _problem("identity_mismatch" if video else "missing_details")
            return None
        return Video(bvid, title, account["name"], video.get("desc") or "",
                     _duration(video.get("duration")), video.get("tname") or "")


async def recover(url):
    """Bound network and OCR work and reuse recent resolutions across triggers."""
    with diagnostics() as trace:
        _step("preview_url")
        trace["outcome"] = "failed"
        try:
            result = await _recover(url)
        except asyncio.CancelledError:
            trace["outcome"] = "cancelled"
            raise
        if result is not None:
            trace["outcome"] = "resolved"
        else:
            trace.setdefault("reason", "no_match")
        return result


async def _recover(url):
    url = preview_url(url)
    if not url:
        _problem("invalid_preview_url")
        return None
    try:
        _step("queue")
        async with asyncio.timeout(13):
            async with _LOOKUP_LOCK:
                cached = _CACHE.get(url)
                if cached and cached[0] > time.monotonic():
                    _CACHE.move_to_end(url)
                    _step("cache")
                    if cached[1] is None:
                        _problem("negative_cache")
                    return cached[1]
                _step("ocr_config")
                config = ocr_client.configured_ocr()
                if not config and (missing := _missing_local_ocr()):
                    _problem("ocr_unavailable")
                    _warn_ocr_unavailable("OCR_MODEL unconfigured; missing " + ", ".join(missing))
                    return None
                try:
                    result = await _lookup(url, config)
                except (httpx.HTTPError, ValueError, TypeError, RuntimeError, OSError) as exc:
                    _problem("exception", exception=type(exc).__name__)
                    result = None
                _CACHE[url] = (time.monotonic() + (600 if result else 30), result)
                _CACHE.move_to_end(url)
                if len(_CACHE) > 128:
                    _CACHE.popitem(last=False)
                return result
    except TimeoutError:
        _problem("timeout")
        return None
