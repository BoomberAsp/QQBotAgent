"""Scoped web image search, content review and ranked delivery."""
import asyncio
import hashlib
import json
import re
import subprocess
import time
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from aiohttp import ClientError
from loguru import logger
from PIL import Image, ImageOps

from lib.button_spec import Btn
from lib.media_download import MediaError, download, read_source_page, validate_url

from . import conversation_events as events
from . import image_job_store as store
from . import image_moderation as moderation
from . import image_sources as sources
from . import media_ledger as ledger
from . import media_tools as media
from . import pixiv_search
from .outbound import OutImage, SendFailed

WAIT_SECONDS = 8
MAX_CANDIDATES = 6
MAX_SOURCE_PAGES = 2
_IMAGE_MIME_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_tasks = set()

_NUMBER = r"[0-9]+|[一二两三四五六七八九十几]"
_SEARCH = re.compile(
    r"(?:你\s*)?(?:(?:请|麻烦|能不能|可以|能|帮我|给我|帮忙)[，, ]*)*"
    rf"(?:(?:从网上|在网上|上网|网上)|(?:从|在|去|到)?\s*(?P<before>{sources.SITE_NAME_PATTERN})"
    r"\s*(?:站内|官网|上|里)?)?\s*"
    r"(?:搜索|查找|找一找|搜一搜|找|搜|(?P<colloquial>来|发(?:给?我)?))(?:一下)?\s*"
    rf"(?:(?P<count>{_NUMBER})?\s*(?P<measure>[张幅])\s*)?"
    rf"(?:(?P<after>{sources.SITE_NAME_PATTERN})\s*(?:(?:站内|官网|上|里)\s*的?|的)\s*)?"
    r"(?P<query>[^。！？!?\r\n]{1,180}?)(?:的)?(?:图片|照片|图像|插画|壁纸|图)"
    r"(?:[，, ]*(?:并)?(?:发给我|发过来|给我看看|给我))?[吧呀嘛吗呢。！!？? ]*"
)
_STATUS = re.compile(r"(?:查(?:一下)?(?:图片|搜图)?进度|搜图进度|(?:刚才(?:搜)?的?|那批)"
    r"(?:图|图片|照片)(?:呢|搜得怎么样了?|好了吗|有结果了吗)?)[啊呀呢？?！!。 ]*")
_SEND = re.compile(r"(?:发送|发(?:一下|过来)?)(?:已经|已)?通过(?:的(?:图|图片|照片))?[吧呀呢。！!？? ]*")
_COUNTS = dict(zip("一二两三四五六七八九十几", (1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10, 3)))


def request_for(view, text=None):
    if view.platform not in ("qq_official", "onebot") or not view.message_id:
        return None
    if view.is_group and view.addressed_elsewhere:
        return None
    text = (view.text if text is None else text).strip()
    command, *rest = text.split(maxsplit=1) or [""]
    arg = rest[0] if rest else ""
    if command in ("/图片进度", "/发送已通过"):
        return ("status" if command == "/图片进度" else "send", arg.strip(), 0)
    if _STATUS.fullmatch(text):
        return "status", "", 0
    if _SEND.fullmatch(text) or text == "发送已选图":
        return "send", "", 0
    if view.attachment_kinds or view.attachments or view.has_image_quote:
        return None
    if command == "/搜图":
        count, *query = arg.split(maxsplit=1) or [""]
        if count.isdecimal():
            return "search", query[0] if query else "", min(4, max(1, int(count[:6])))
        return "search", arg, 1
    if re.search(r"https?://|原图|出处|以图搜图|反查|表情包|教程|怎么找|怎[么样]搜", text):
        return None
    match = _SEARCH.fullmatch(text)
    suffix = ""
    if not match and re.search(r"pixiv", text, re.I):
        parts = re.split(r"[，,；;]", text, maxsplit=1)
        if len(parts) == 2:
            try:
                remainder, filters = pixiv_search.extract_natural(parts[1])
                if filters and not remainder:
                    match = _SEARCH.fullmatch(parts[0].strip())
                    suffix = parts[1].strip()
            except ValueError:
                pass
    if not match or (match["colloquial"] and not match["measure"]):
        return None
    query = match["query"].strip()
    if not query or query in {"好看", "好看的"}:
        return None
    named_site = match["before"] or match["after"]
    if named_site and not sources.requested_site(query):
        try:
            query = f"site:{sources.normalize_site(named_site)} {query}"
        except ValueError:
            return None
    if suffix:
        query = f"{query} {suffix}"
    count = match["count"]
    wanted = min(4, max(1, int(count[:6]))) if count and count.isascii() else min(4, _COUNTS.get(count, 1))
    return "search", query, wanted


@dataclass
class FetchSelection:
    candidates: dict[str, dict[str, str]] = field(default_factory=dict)
    count: int | None = None
    search_query: str = ""
    site: str = ""
    metadata: dict[str, dict] = field(default_factory=dict)
    available: dict[str, dict] = field(default_factory=dict)

    def remember_candidates(self, result):
        for item in _entries(result):
            token = item.get("candidate_id") or item.get("source_ref")
            url = item.get("image_url") or item.get("url") or item.get("source_url")
            if isinstance(url, str) and url and len(self.available) < 24:
                self.available[url] = item
                if token:
                    self.metadata[token] = item

    @property
    def has_work(self):
        return bool(self.candidates or (self.search_query and self.available))

    def delivery_candidates(self):
        if self.search_query and self.available and (
                not self.candidates or self.candidates.keys() & self.available.keys()):
            ranked = tuple(self.candidates.get(url, item) for url, item in self.available.items()
                           if sources.permits(self.site, item.get("source_url") or "",
                                              url if item.get("candidate_id") else ""))
            direct = tuple(item for url, item in self.candidates.items() if url not in self.available)
            return ranked, direct
        return tuple(self.candidates.values()), self.other_candidates()

    def other_candidates(self):
        if not self.site:
            return ()
        return tuple(item for url, item in self.available.items()
                     if url not in self.candidates and sources.permits(
                         self.site, item.get("source_url") or "", url if item.get("candidate_id") else ""))

    def request(self, text):
        query = text.strip()
        if self.search_query:
            query = f"搜图关键词：{self.search_query[:100]}。用户请求：{query}"
        return "fetch", query, self.count or min(4, len(self.candidates))

    def finalize_answer(self, answer):
        return "已收集候选图片，接下来按搜索顺序审核。" if self.has_work else answer


current_selection: ContextVar[FetchSelection | None] = ContextVar("image_fetch_selection", default=None)


@contextmanager
def collect_candidates(text=""):
    """Share one selection across all model tool calls for this incoming event."""
    selection = FetchSelection(site=sources.requested_site(text))
    token = current_selection.set(selection)
    try:
        yield selection
    finally:
        current_selection.reset(token)


async def fetch_image(url="", candidate_id="", candidate_ids=None, count=None):
    """Queue matching candidates for content review and delivery."""
    selection = current_selection.get()
    if selection is None:
        return "[Error] 当前没有可发送图片的聊天回合。"
    if not isinstance(url, str) or not isinstance(candidate_id, str):
        return "[Error] 图片地址或候选编号格式错误。"
    if candidate_ids is None:
        candidate_ids = []
    if not isinstance(candidate_ids, list) or len(candidate_ids) > MAX_CANDIDATES or any(
        not isinstance(token, str) or not token for token in candidate_ids
    ):
        return "[Error] 请提供至多 6 个有效的候选编号。"
    if count is not None and (type(count) is not int or not 1 <= count <= 4):
        return "[Error] 发送张数必须在 1 到 4 之间。"
    try:
        scope, _, _, _, valid = media.context()
    except (ValueError, KeyError):
        return "[Error] 当前缺少可验证的图片会话。"
    if not valid():
        return "[Error] 当前图片会话已失效。"

    tokens = [candidate_id] + candidate_ids if candidate_id else candidate_ids
    urls = [(ledger.candidate_url(scope, token), token) for token in tokens]
    if url and not tokens:
        urls.append((url, ""))
    if not urls:
        return "[Error] 请提供当前会话的候选编号或公网 HTTPS 图片直链。"
    policy, _ = media.registry()
    rejected = 0
    accepted = 0
    for target, token in urls:
        if len(selection.candidates) >= MAX_CANDIDATES:
            break
        metadata = selection.metadata.get(token) or selection.available.get(target) or {}
        source = metadata.get("source_url", "")
        is_page = metadata.get("kind") == "source_page" or sources.is_source_page(target)
        if is_page:
            source = source or target
        blocked = policy.get("blocked_page_hosts" if is_page else "blocked_image_hosts", [])
        try:
            validate_url(source if is_page else target, blocked)
        except ValueError:
            rejected += 1
            continue
        if not sources.permits(selection.site, source, "" if is_page else target):
            rejected += 1
            continue
        item = {"title": metadata.get("title", ""), "source_url": source}
        if "pixiv" in metadata:
            item["pixiv"] = metadata["pixiv"]
        if is_page:
            item["kind"] = "source_page"
        else:
            item.update(kind="image", candidate_id=token or ledger.candidate(scope, target))
        selection.candidates.setdefault(target, item)
        accepted += 1
    if not accepted:
        if len(selection.candidates) >= MAX_CANDIDATES:
            return "本轮候选已收满，接下来按顺序进行内容审核，投递状态以系统回执为准。"
        scope_note = f"本轮仅接受来自 {selection.site} 的候选。" if selection.site else ""
        return "[Error] 候选无效、已过期、属于其他会话，或图片地址不符合 HTTPS / 图片黑名单规则。" + scope_note
    if count is not None:
        selection.count = count
    elif candidate_ids and selection.count is None:
        selection.count = 1
    result = f"已收集 {len(selection.candidates)} 个候选，接下来按顺序进行内容审核。投递以系统回执为准。"
    if rejected:
        result += f" 有 {rejected} 个候选不可用。"
    return result


def _entries(raw):
    try:
        values = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return [entry for entry in values if isinstance(entry, dict)] if isinstance(values, list) else []


def _candidate_report(item, report, index):
    def update(stage, **details):
        if stage in ("request", "url_rejected"):
            item["download_host"] = details.get("host", item["download_host"])
            item.pop("http_status", None)
        if details.get("route"):
            item["route"] = details["route"]
        if stage == "http_response":
            item["http_status"] = details["status"]
        report(stage, index=index, **details)
    return update


async def _prepare(job, candidate, index, media_scope, report):
    site = job["site"]
    source = candidate.get("source_url") or ""
    url = ledger.candidate_url(media_scope, candidate["candidate_id"])
    item = {"state": "download_failed", "kind": "image", "source_host": sources.host(source),
            "download_host": sources.host(url), "site": site,
            "title": events.clean(candidate.get("title"), 100)}
    if "pixiv" in candidate:
        item["pixiv"] = candidate["pixiv"]
    if not url:
        return item | {"error_code": "expired", "reason": "候选图片已失效"}
    policy, _ = media.registry()
    if source:
        try:
            validate_url(source, policy.get("blocked_page_hosts", []))
        except ValueError:
            source = ""
    if not sources.permits(site, source, url):
        return item | {"error_code": "out_of_site", "reason": "候选不属于本轮指定网站"}

    async def check_target(target):
        if not sources.permits(site, source, target):
            raise MediaError("图片跳转到指定网站之外")

    report_item = _candidate_report(item, report, index)
    try:
        async with media._download_slots:
            options = {"before_request": check_target} if site else {}
            raw, mime, final = await download(url, policy.get("blocked_image_hosts", []),
                                              report=report_item, **options)
            await check_target(final)
            item["download_host"] = sources.host(final)
            if mime not in _IMAGE_MIME_TYPES:
                report_item("unsupported_image_mime", mime=mime)
                reason = "地址返回 HTML 页面" if mime in ("text/html", "application/xhtml+xml") else "来源没有返回可用的图片格式"
                return item | {"error_code": "not_image", "reason": reason}

            try:
                data = await asyncio.to_thread(media.normalize, raw, mime, opaque=True)
            except (ValueError, OSError, subprocess.TimeoutExpired) as error:
                report_item("prepare_failed", error=type(error).__name__, error_code="decode")
                return item | {"error_code": "decode", "reason": "图片解码失败或超限"}
    except Exception as error:
        failure = media.download_error(error)
        report_item("prepare_failed", error=type(error).__name__, error_code=failure["error_code"])
        return item | failure
    pixiv = sources.is_source_page(source) and sources.host(final) == "i.pximg.net"
    result = await moderation.moderate(data, pixiv=pixiv)
    item.update(moderation=result.state, moderation_code=result.code, moderation_policy=moderation.POLICY)
    report_item("moderation", outcome=result.state, code=result.code)
    if result.state in ("redacted", "link_only") or (result.state == "blocked" and result.code == "very_suggestive"):
        item["fallback_url"] = await _verified_source(source, url, final, site, policy)
    if result.state not in moderation.SENDABLE or result.data is None:
        if result.state == "blocked":
            reason = {
                "gore": "检测到血腥画面",
                "private_information": "检测到疑似私人信息",
                "very_suggestive": "检测到高度暗示内容",
            }.get(result.code, "内容审核未通过")
            return item | {"state": "moderation_blocked", "title": "", "reason": reason}
        if result.state == "link_only":
            return item | {"state": "moderation_link_only", "reason": "图片打码未通过复检"}
        reason = ("图片审核未配置" if result.code == "missing_credentials" else "图片审核暂不可用")
        return item | {"state": "moderation_unavailable", "reason": reason}

    item.update(source_url=source, image_url=url, final_url=final)
    digest = hashlib.sha256(result.data).hexdigest()
    if not store.record_file(job["id"], index, result.data):
        return item | {"error_code": "storage_limit", "reason": "候选图片暂存已满"}
    return item | {"state": "downloaded", "sha256": digest, "policy": policy.get("review_policy", "v1")}


async def _verified_source(source, image, final_image, site, policy):
    if not source or source in (image, final_image):
        return ""
    blocked = policy.get("blocked_page_hosts", [])
    try:
        validate_url(source, blocked)
        async with asyncio.timeout(5):
            _, mime, final = await read_source_page(source, blocked, site=site)
        validate_url(final, blocked)
    except (ValueError, OSError, TimeoutError, ClientError):
        return ""
    if (mime not in ("text/html", "application/xhtml+xml") or sources.host(final) != sources.host(source)
            or not sources.permits(site, source=final)):
        return ""
    return source


async def _process(job, delivery_scope, selected=(), fallback=()):
    remaining = max(0, store.PROCESSING_TIMEOUT - (time.time() - job["created"]))
    deadline = asyncio.get_running_loop().time() + remaining
    media_scope, _, _, _, valid = delivery_scope
    ident = job["id"]
    site = job["site"]
    report = media._diagnostic("image_job")
    report("begin", job=ident)
    items = job["items"]
    seen_urls, seen_pages = set(), set()
    search_state = "no_images"

    def persist():
        store.update(ident, "working", "working", items)

    async def prepare_one(index, candidate):
        items[index] = await _prepare(job, candidate, index, media_scope, report)
        persist()

    async def prepare_images(entries):
        if not entries or not valid() or len(items) >= MAX_CANDIDATES:
            return
        pending = []
        for entry in entries:
            token = entry.get("candidate_id")
            if not token:
                continue
            key = ledger.candidate_url(media_scope, token) or token
            if key in seen_urls:
                continue
            seen_urls.add(key)
            pending.append(entry)
            if len(items) + len(pending) >= MAX_CANDIDATES:
                break
        start = len(items)
        items.extend({"state": "queued"} for _ in pending)
        if not pending:
            return
        persist()
        for offset in range(0, len(pending), 3):
            if not valid():
                break
            batch = pending[offset:offset + 3]
            first = start + offset
            async with asyncio.TaskGroup() as tasks:
                for index, entry in enumerate(batch, first):
                    tasks.create_task(prepare_one(index, entry))

    async def prepare_source(entry):
        page = entry["source_url"]
        item = {"state": "source_failed", "kind": "source_page", "source_host": sources.host(page),
                "download_host": sources.host(page), "title": events.clean(entry.get("title"), 100)}
        details_for_index = _candidate_report(item, report, len(items))

        def report_source(stage, **details):
            details_for_index(stage, **details)
            if stage == "result":
                item["error_code"] = details.get("error_code", details["outcome"])
                if details.get("http_status"):
                    item["http_status"] = details["http_status"]

        raw = await media._discover_scoped_images(page, delivery_scope=delivery_scope,
                                                   site=site, report=report_source)
        discovered = _entries(raw)
        if discovered:
            await prepare_images(discovered)
        elif valid():
            items.append(item | {"reason": events.clean(raw, 140)})
            persist()

    try:
        async with asyncio.timeout_at(deadline):
            if selected:
                batches = (selected, fallback)
            else:
                search_report = media._diagnostic("search_images")

                def note_search(stage, **details):
                    nonlocal search_state
                    search_report(stage, **details)
                    if stage == "result":
                        search_state = {"upstream_unavailable": "search_unavailable", "search_failed": "search_unavailable",
                                        "filters_no_results": "search_filtered", "pixiv_restricted": "search_restricted",
                                        "invalid_filters": "search_invalid"}.get(details["outcome"], "no_images")

                result = await media._search_images(job["query"], limit=MAX_CANDIDATES,
                                                     delivery_scope=delivery_scope, site=site, report=note_search)
                batches = (_entries(result),)
                if search_state in ("search_invalid", "search_restricted"):
                    items.append({"state": search_state, "reason": events.clean(result, 180)})
            for batch in batches:
                direct = []
                for entry in batch:
                    if not valid() or len(items) >= MAX_CANDIDATES:
                        break
                    if entry.get("candidate_id"):
                        direct.append(entry)
                        continue
                    page = entry.get("source_url")
                    if not page or page in seen_pages or len(seen_pages) >= MAX_SOURCE_PAGES:
                        continue
                    await prepare_images(direct)
                    direct.clear()
                    if not valid() or len(items) >= MAX_CANDIDATES:
                        break
                    seen_pages.add(page)
                    await prepare_source(entry)
                await prepare_images(direct)
    except TimeoutError:
        report("timeout")
    except Exception as exc:
        report("job_failed", error=type(exc).__name__)

    selected_hashes = set()
    for index, item in enumerate(items):
        if item["state"] == "queued":
            item["state"] = "not_processed"
        if item["state"] != "downloaded":
            continue
        if not _eligible(store.image_path(ident, index), item):
            item.update(state="ineligible", reason="图片文件或抓取规则已变化")
        elif item["sha256"] in selected_hashes:
            item.update(state="duplicate", reason="与顺序更靠前的候选图片相同")
        elif len(selected_hashes) < job["wanted"]:
            selected_hashes.add(item["sha256"])
            item.update(state="pass", description=sources.public_title(item.get("title")),
                        reason="通过内容审核，按候选顺序发送", selection_order=len(selected_hashes))
        else:
            item.update(state="skip", reason="已达到本次请求的图片数量")

    state = "interrupted"
    if valid():
        state = search_state
        if any(item["state"] == "pass" for item in items):
            state = "ready"
    if store.update(ident, "working", state, items):
        events.record_image(job, state, items)
    report("complete", state=state)


def _eligible(path, item):
    policy, _ = media.registry()
    if item.get("policy") != policy.get("review_policy", "v1") or not moderation.verify_file(path, item):
        return False
    try:
        for field in ("image_url", "final_url"):
            validate_url(item[field], policy.get("blocked_image_hosts", []))
        if item.get("source_url"):
            validate_url(item["source_url"], policy.get("blocked_page_hosts", []))
        return sources.permits(item.get("site", ""), item.get("source_url", ""), item["final_url"])
    except (KeyError, ValueError, OSError):
        return False


def approve(ident, index):
    return store.approve(ident, index, _eligible)


def _collage(paths):
    if len(paths) == 1:
        return paths[0]
    tile, padding = 720, 10
    rows = (len(paths) + 1) // 2
    canvas = Image.new("RGB", (tile * 2 + padding * 3, tile * rows + padding * (rows + 1)), "#eeeeee")
    for index, path in enumerate(paths):
        with Image.open(path) as image:
            cropped = ImageOps.contain(image.convert("RGBA"), (tile, tile), Image.Resampling.LANCZOS)
        row, col = divmod(index, 2)
        x = padding + col * (tile + padding) + (tile - cropped.width) // 2
        y = padding + row * (tile + padding) + (tile - cropped.height) // 2
        canvas.paste(cropped, (x, y), cropped)
    output = paths[0].with_name("batch.jpg")
    canvas.save(output, quality=88, optimize=True)
    return output


async def _deliver(job, view, delivery_scope, send_batch):
    media_scope, actor, persona, event, valid = delivery_scope
    if not valid() or time.time() - view.received_at > 270:
        return "ready"
    if not store.claim_delivery(job, event):
        return "sending"
    items = job["items"]
    indices, paths, hashes = [], [], []
    status, ticket = "dropped", ""
    state = "send_failed"
    image = None
    try:
        chosen = sorted((item.get("selection_order", 6 + index), index)
                        for index, item in enumerate(items) if item["state"] == "pass")
        for _, index in chosen:
            item = items[index]
            path = store.image_path(job["id"], index)
            if not _eligible(path, item):
                item.update(state="ineligible", reason="图片文件或审核规则已变化，请重新搜图")
                continue
            indices.append(index)
            paths.append(path)
            hashes.append(item["sha256"])
        if not paths:
            state = "no_images"
            return state
        official = view.platform == "qq_official"
        image = await asyncio.to_thread(_collage, paths) if official else None
        if not valid() or time.time() - view.received_at > 270:
            return state
        if not all(_eligible(path, items[index]) for path, index in zip(paths, indices)):
            return state
        batch_hash = hashes[0] if len(hashes) == 1 else hashlib.sha256("".join(sorted(hashes)).encode()).hexdigest()
        ticket = ledger.reserve(media_scope, actor, persona, event, "image:" + batch_hash)
        if not ticket:
            return state

        status = "uncertain"
        payload = [OutImage(path=str(path)) for path in ([image] if official else paths)]
        status = await asyncio.wait_for(send_batch(payload), 25)
        state = {"sent": "sent", "failed": "send_failed", "dropped": "send_failed"}.get(status, "uncertain")
        return state
    except asyncio.CancelledError:
        if status == "uncertain":
            state = "uncertain"
        raise
    except Exception as exc:
        if status == "uncertain":
            state = "uncertain"
        logger.warning("[image_job] delivery failed job={} error={}", job["id"], type(exc).__name__)
        return state
    finally:
        if state in ("sent", "send_failed", "uncertain"):
            for position, index in enumerate(indices, 1):
                items[index]["delivery"] = state
                if state == "sent":
                    items[index]["display_order"] = position
        confirmed = status if status in ("sent", "failed", "dropped") else "uncertain"
        store.finish_delivery(job, state, items, ticket, confirmed)
        if image is not None and len(paths) > 1:
            try:
                image.unlink(missing_ok=True)
            except OSError:
                logger.warning("[image_job] collage cleanup failed job={}", job["id"])
        logger.info("[image_job] delivery job={} state={} images={}", job["id"], state, len(paths))


def _receipt(job, keyboard, step="", *, group=False):
    ident = job["id"]
    state = job["state"]
    counts = Counter(item["state"] for item in job["items"])
    sent = sum(item.get("delivery") == "sent" for item in job["items"])
    notes = []
    for key, label in (("download_failed", "取图失败"), ("skip", "已跳过"),
                       ("uncertain", "判定不确定"), ("ineligible", "已不符合当前处理规则"),
                       ("moderation_blocked", "内容审核未通过"),
                       ("moderation_unavailable", "暂不能完成内容审核"),
                       ("moderation_link_only", "仅可返回经核验的来源页")):
        if counts[key]:
            notes.append(f"{counts[key]} 张{label}")
    if counts["source_failed"]:
        notes.append(f"{counts['source_failed']} 个来源页未能取图")
    text = {
        "working": "还在找图，通过内容审核后会按搜索顺序发送。",
        "ready": f"找到了 {counts['pass']} 张，现在可以发给你。",
        "no_images": "这次没找到可以发的图片。可以换个关键词再试试。",
        "search_unavailable": media.image_search_unavailable(job["site"]),
        "search_filtered": "本轮 Pixiv 搜索未找到符合条件的作品。",
        "search_invalid": "搜图筛选参数有误。",
        "search_restricted": "Pixiv 受限分级暂不可用。",
        "interrupted": "刚才的搜图中断了，可以重新搜一次。",
        "sending": "图片正在发送，稍后可以查一下。",
        "sent": f"这批 {sent} 张图已经发给你了。",
        "send_failed": f"这批图没发出去，{counts['pass']} 张通过的图还在。可以稍后再试。",
        "uncertain": "QQ 没有确认收到这批图。为避免重复发送，请先看看聊天记录里有没有。",
    }[state]
    if state in ("search_invalid", "search_restricted") and job["items"]:
        text = job["items"][0].get("reason") or text
    if state == "no_images" and job["wanted"] == 0:
        text = "本次搜图已核对原链接。" if _source_links(job) else "这次没有找到可分享的图片来源。"
    elif state == "no_images" and job["site"]:
        text = f"这次在 {job['site']} 没找到能发的图片。可以换关键词，或告诉我可以看看其他网站。"
    if notes:
        text += "\n" + "，".join(notes) + "。"
    rows = []
    if state in ("working", "sending") or step == "search":
        rows.append(Btn(label="查进度", data=f"/图片进度 {ident}", reply=group))
    if job["wanted"] and state in ("ready", "send_failed", "working"):
        rows.append(Btn(label="发送已通过", data=f"/发送已通过 {ident}", reply=group))
    if group and rows:
        prefix = "也可以回复这条消息并发送 " if keyboard else "请回复这条消息并发送 "
        text += "\n" + prefix + " 或 ".join(button.data for button in rows)
    elif not keyboard and rows:
        text += "\n" + "\n".join(button.data for button in rows)
    elif state == "working":
        hint = "「查进度」或「发送已通过」" if job["wanted"] else "「查进度」"
        text += f"\n稍后也可以直接发{hint}。"
    elif state in ("ready", "send_failed"):
        text += "\n也可以直接发「发送已通过」。"
    return text, [rows] if rows else []


def _source_links(job):
    policy, _ = media.registry()
    links = {}
    for item in job["items"]:
        if item.get("moderation_policy") != moderation.POLICY:
            continue
        verdict = item.get("moderation")
        candidates = ()
        if verdict == "clean":
            candidates = ((item.get("image_url", ""), True), (item.get("source_url", ""), False))
        elif verdict in ("redacted", "link_only") or (
                verdict == "blocked" and item.get("moderation_code") == "very_suggestive"):
            candidates = ((item.get("fallback_url", ""), False),)
        for url, image in candidates:
            blocked = policy.get("blocked_image_hosts" if image else "blocked_page_hosts", [])
            try:
                validate_url(url, blocked)
                if image:
                    validate_url(item["final_url"], blocked)
            except (KeyError, ValueError):
                continue
            scoped_url = {"image": url, "source": item.get("source_url", "")} if image else {"source": url}
            if sources.permits(job["site"], **scoped_url):
                links[url] = None
                break
    return list(links)


async def _send_source_links(job, view, delivery_scope, send_links):
    _, _, _, event, valid = delivery_scope
    if not job or job["state"] in ("working", "interrupted") or not valid():
        return
    if view.platform == "qq_official" and time.time() - view.received_at > 270:
        return
    urls = _source_links(job)
    if not urls or not store.claim_links(job["id"], event):
        return
    text = "本次搜图原链接（为避免自动预览，请将 [:] 和 [.] 恢复为冒号和点）\n"
    text += "\n".join(url.replace(":", "[:]").replace(".", "[.]") for url in urls)
    status = "uncertain"
    try:
        result = await asyncio.wait_for(send_links(text), 25)
        status = {"sent": "sent", "failed": "failed", "dropped": "failed"}.get(result, "uncertain")
    except SendFailed:
        status = "failed"
    except Exception as error:
        logger.warning("[image_job] link receipt not confirmed job={} error={}", job["id"], type(error).__name__)
    finally:
        store.finish_links(job["id"], event, status)
    return status == "sent"


async def _links_after_processing(task, scoped, ident, view, delivery_scope, send_links):
    try:
        await task
        await _send_source_links(store.get(scoped, ident), view, delivery_scope, send_links)
    except Exception as error:
        logger.warning("[image_job] final link receipt failed job={} error={}", ident, type(error).__name__)


def _start_task(work):
    task = asyncio.create_task(work)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


def has_job(scope, ident):
    if ident and not store.ID.fullmatch(ident):
        return False
    return store.get(scope, ident) is not None


async def handle_private_turn(view, scope, sender, receipt, request, *, selection=None,
                              generation=0, still_current=lambda: True):
    try:
        delivery_scope = media.context()
    except (ValueError, KeyError):
        await receipt("现在无法处理搜图，请稍后再试。", [])
        return
    media_scope, actor, _, event, valid = delivery_scope

    async def send_batch(images):
        if view.platform == "qq_official":
            return await sender.send_media_confirmed(images[0])
        return await sender.send_images_confirmed(images)

    async def send_links(text):
        confirmed = getattr(sender, "send_text_confirmed", None)
        if confirmed is not None:
            return await confirmed(text)
        await sender.send_text(text)
        return "sent"

    scoped = json.dumps([media_scope, scope, generation] if generation else [media_scope, scope], ensure_ascii=False)
    await handle_turn(view, scoped, (media_scope, actor, json.loads(scope)[2], event, lambda: valid() and still_current()),
                      send_batch, send_links, receipt, request, keyboard=sender.supports_keyboard, selection=selection)


async def handle_turn(view, scoped, delivery_scope, send_batch, send_links, receipt, request, *, keyboard, selection=None):
    from lib.token_ledger import set_usage_context

    action, arg, wanted = request
    task = None
    media_scope, _, _, event, valid = delivery_scope
    if not valid():
        await receipt("当前会话已变更，请重新发一次。", [])
        return
    if action in ("search", "fetch"):
        if action == "fetch" and wanted and not ledger.attempt(media_scope):
            await receipt("图片处理额度已用完，可以稍后再试。", [])
            return
        if action == "search" and not arg:
            await receipt("发 /搜图 关键词，或告诉我想找几张，比如“找三张长城照片”。", [])
            return
        try:
            store.cleanup()
        except OSError as exc:
            logger.warning("[image_job] cleanup failed error={}", type(exc).__name__)
        site = sources.requested_site(view.text)
        if action == "search":
            site = site or sources.requested_site(arg)
        elif selection:
            site = site or selection.site
        query_limit = 180
        if action == "search" and site == "pixiv.net":
            query_limit = 300
            if len(arg) > query_limit:
                await receipt("Pixiv 搜图关键词和筛选条件合计请控制在 300 字内。", [])
                return
        job, created = store.create(scoped, event, arg[:query_limit], wanted, site=site)
        if created:
            set_usage_context(view.user_id, view.group_id, "group" if view.is_group else "private")
            events.record_image(job, "working", [])
            selected, fallback = selection.delivery_candidates() if selection else ((), ())
            task = _start_task(_process(job, delivery_scope, selected, fallback))
            await asyncio.wait({task}, timeout=WAIT_SECONDS)
        job = store.get(scoped, job["id"])
        attempt_send = created
    else:
        if arg and not store.ID.fullmatch(arg):
            await receipt("没找到这次搜图记录。", [])
            return
        job = store.get(scoped, arg)
        attempt_send = action == "send"
    if not valid():
        return
    if not job:
        await receipt("没找到这次搜图记录。", [])
        return
    if attempt_send and job["state"] in ("ready", "send_failed"):
        result = await _deliver(job, view, delivery_scope, send_batch)
        job = store.get(scoped, job["id"]) or job
        if result == "sent":
            await _send_source_links(job, view, delivery_scope, send_links)
            return
    if valid():
        links_sent = await _send_source_links(job, view, delivery_scope, send_links)
        if links_sent and not job["wanted"]:
            return
        text, rows = _receipt(job, keyboard, action, group=view.is_group)
        try:
            await receipt(text, rows)
        finally:
            if task is not None and job["state"] == "working":
                _start_task(_links_after_processing(task, scoped, job["id"], view, delivery_scope, send_links))
