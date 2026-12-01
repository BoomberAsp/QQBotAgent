"""Scoped web image search, main-agent selection and confirmed delivery."""
import asyncio
import hashlib
import json
import re
import time
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from loguru import logger
from PIL import Image, ImageOps

from lib.button_spec import Btn
from lib.media_download import download, validate_url

from . import conversation_events as events
from . import image_job_store as store
from . import media_ledger as ledger
from . import media_tools as media
from .outbound import OutImage

WAIT_SECONDS = 8
JOB_TIMEOUT = 120
REVIEW_TIMEOUT = 22
MAX_CANDIDATES = 6
_IMAGE_MIME_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_review_slots = asyncio.Semaphore(3)
_tasks = set()

_SEARCH = re.compile(
    r"(?:你\s*)?(?:(?:请|麻烦|能不能|可以|能|帮我|给我|帮忙)[，, ]*)*"
    r"(?:从网上|在网上|上网|网上)?(?:搜索|查找|找一找|搜一搜|找|搜)(?:一下)?"
    r"\s*(?:([0-9]+|[一二两三四五六七八九十几])\s*[张幅]\s*)?"
    r"(.{1,180}?)(?:的)?(?:图片|照片|图像|图)(?:[，, ]*(?:并)?(?:发给我|发过来|给我看看|给我))?"
    r"[吧呀嘛吗呢。！!？? ]*"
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
    if match:
        count, query = match.groups()
        wanted = min(4, max(1, int(count[:6]))) if count and count.isascii() else min(4, _COUNTS.get(count, 1))
        return "search", query.strip(), wanted
    return None


@dataclass
class FetchSelection:
    candidates: dict[str, dict[str, str]] = field(default_factory=dict)
    count: int | None = None
    search_query: str = ""
    metadata: dict = field(default_factory=dict)

    def remember_candidates(self, result):
        for item in _entries(result):
            if item.get("candidate_id"):
                self.metadata[item["candidate_id"]] = {
                    "title": item.get("title", ""), "source_url": item.get("source_url", ""),
                }

    def request(self, text):
        query = text.strip()
        if self.search_query:
            query = f"搜图关键词：{self.search_query[:100]}。用户请求：{query}"
        return "fetch", query, self.count or min(4, len(self.candidates))

    def finalize_answer(self, answer):
        return "已收集候选图片，接下来查看画面并选图。" if self.candidates else answer


current_selection: ContextVar[FetchSelection | None] = ContextVar("image_fetch_selection", default=None)


@contextmanager
def collect_candidates():
    """Share one selection across all model tool calls for this incoming event."""
    selection = FetchSelection()
    token = current_selection.set(selection)
    try:
        yield selection
    finally:
        current_selection.reset(token)


async def fetch_image(url="", candidate_id="", candidate_ids=None, count=None):
    """Collect candidates for main-agent selection and confirmed delivery."""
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
    blocked = policy.get("blocked_image_hosts", [])
    rejected = 0
    accepted = 0
    for image_url, token in urls:
        if len(selection.candidates) >= MAX_CANDIDATES:
            break
        try:
            validate_url(image_url, blocked)
        except ValueError:
            rejected += 1
            continue
        if image_url not in selection.candidates:
            selection.candidates[image_url] = {
                **selection.metadata.get(token, {}), "candidate_id": token or ledger.candidate(scope, image_url),
            }
        accepted += 1
    if not accepted:
        if len(selection.candidates) >= MAX_CANDIDATES:
            return "本轮候选已收满，接下来由主代理看图选择，投递状态以系统回执为准。"
        return "[Error] 候选无效、已过期、属于其他会话，或图片地址不符合 HTTPS / 图片黑名单规则。"
    if count is not None:
        selection.count = count
    elif candidate_ids and selection.count is None:
        selection.count = 1
    result = f"已收集 {len(selection.candidates)} 个候选，接下来由主代理看图选择。投递以系统回执为准。"
    if rejected:
        result += f" 有 {rejected} 个候选不可用。"
    return result


def _entries(raw):
    try:
        values = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return [entry for entry in values if isinstance(entry, dict)] if isinstance(values, list) else []


async def _candidates(query, delivery_scope):
    raw = await media._search_images(query, limit=MAX_CANDIDATES, delivery_scope=delivery_scope)
    entries = _entries(raw)
    direct = [entry for entry in entries if entry.get("candidate_id")]
    pages = [entry["source_url"] for entry in entries if entry.get("source_url") and not entry.get("candidate_id")]
    return direct[:MAX_CANDIDATES], iter(pages[:2])


def _host(url):
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


async def _prepare(job, candidate, index, media_scope, seen, report):
    item = {"state": "download_failed", "source_host": _host(candidate.get("source_url", "")),
            "title": events.clean(candidate.get("title"), 100)}
    url = ledger.candidate_url(media_scope, candidate["candidate_id"])
    if not url:
        return item | {"reason": "候选图片已失效"}
    if not item["source_host"]:
        item["source_host"] = _host(url)
    policy, _ = media.registry()
    try:
        async with media._download_slots:
            source = candidate.get("source_url", "")
            if source:
                try:
                    validate_url(source, policy.get("blocked_page_hosts", []))
                except ValueError:
                    source = ""
            raw, mime, final = await download(url, policy.get("blocked_image_hosts", []), report=report)
            if mime not in _IMAGE_MIME_TYPES:
                report("unsupported_image_mime", index=index, mime=mime)
                return item | {"reason": "来源没有返回可用的图片格式"}
            data = await asyncio.to_thread(media.normalize, raw, mime)
            digest = hashlib.sha256(data).hexdigest()
            if digest in seen:
                return item | {"state": "duplicate", "reason": "与本批其它候选图片相同"}
            if not store.record_file(job["id"], index, data):
                return item | {"reason": "候选图片暂存已满"}
            seen.add(digest)
    except TimeoutError:
        report("prepare_failed", index=index, error="TimeoutError")
        return item | {"reason": "下载超时"}
    except Exception as exc:
        report("prepare_failed", index=index, error=type(exc).__name__)
        return item | {"reason": "未取得可解码的图片"}
    item.update(state="downloaded", source_url=source, image_url=url, final_url=final,
                sha256=digest, policy=policy.get("review_policy", "v1"))
    return item


async def _process(job, delivery_scope, selected=(), pick=None):
    media_scope, _, _, _, valid = delivery_scope
    ident = job["id"]
    report = media._diagnostic("image_job")
    report("begin", job=ident)
    items = job["items"]
    seen = set()
    try:
        async with asyncio.timeout(JOB_TIMEOUT - REVIEW_TIMEOUT):
            if selected:
                candidates, pages = list(selected), iter(())
            else:
                candidates, pages = await _candidates(job["query"], delivery_scope)
            offset = 0
            while offset < MAX_CANDIDATES and valid():
                if offset == len(candidates):
                    page = next(pages, None)
                    if page is None or sum(item["state"] == "downloaded" for item in items) >= job["wanted"]:
                        break
                    discovered = _entries(await media._discover_scoped_images(page, delivery_scope=delivery_scope))
                    candidates.extend(entry for entry in discovered[:MAX_CANDIDATES - offset]
                                      if entry.get("candidate_id"))
                    continue
                items.extend({"state": "queued"} for _ in range(len(candidates) - len(items)))
                store.update(ident, "working", "working", items)

                async def process_one(index):
                    items[index] = await _prepare(job, candidates[index], index, media_scope, seen, report)
                    store.update(ident, "working", "working", items)

                async with asyncio.TaskGroup() as batch:
                    for index in range(offset, len(candidates)):
                        batch.create_task(process_one(index))
                offset = len(candidates)
    except TimeoutError:
        report("timeout")
    except Exception as exc:
        report("job_failed", error=type(exc).__name__)

    available = [(index, store.image_path(ident, index),
                  {key: item.get(key, "") for key in ("title", "source_host", "source_url", "image_url")})
                 for index, item in enumerate(items) if item["state"] == "downloaded"]
    for item in items:
        if item["state"] == "queued":
            item["state"] = "not_processed"
    decision = None
    if available and valid():
        store.update(ident, "working", "working", items)
        events.record_image(job, "working", items)
        try:
            if pick is not None:
                async with _review_slots:
                    decision = await asyncio.wait_for(pick(job, available), REVIEW_TIMEOUT + 4)
        except Exception as exc:
            report("selection_failed", error=type(exc).__name__)

    if decision is None:
        for index, _, _ in available:
            items[index].update(state="uncertain", reason="主代理暂未完成选图")
    else:
        ordered, uncertain = decision
        for index, _, _ in available:
            items[index].update(state="uncertain" if index in uncertain else "skip",
                                reason="主代理暂无法确定" if index in uncertain else "主代理未选中")
        for position, (index, description, reason) in enumerate(ordered, 1):
            items[index].update(state="pass", description=description, reason=reason, selection_order=position)

    state = "interrupted"
    if valid():
        state = "ready" if any(item["state"] == "pass" for item in items) else "no_images"
    if store.update(ident, "working", state, items):
        events.record_image(job, state, items)
    report("complete", state=state)


def _eligible(path, item):
    policy, _ = media.registry()
    if item.get("policy") != policy.get("review_policy", "v1"):
        return False
    try:
        for field in ("image_url", "final_url"):
            validate_url(item[field], policy.get("blocked_image_hosts", []))
        if item.get("source_url"):
            validate_url(item["source_url"], policy.get("blocked_page_hosts", []))
        return hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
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
                item.update(state="ineligible", reason="图片文件或抓取规则已变化")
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
                       ("uncertain", "判定不确定"), ("ineligible", "已不符合当前处理规则")):
        if counts[key]:
            notes.append(f"{counts[key]} 张{label}")
    text = {
        "working": "还在找图，找到后会先看一下合不合适。",
        "ready": f"找到了 {counts['pass']} 张，现在可以发给你。",
        "no_images": "这次没找到可以发的图片。可以换个关键词再试试。",
        "interrupted": "刚才的搜图中断了，可以重新搜一次。",
        "sending": "图片正在发送，稍后可以查一下。",
        "sent": f"这批 {sent} 张图已经发给你了。",
        "send_failed": f"这批图没发出去，{counts['pass']} 张通过的图还在。可以稍后再试。",
        "uncertain": "QQ 没有确认收到这批图。为避免重复发送，请先看看聊天记录里有没有。",
    }[state]
    if notes:
        text += "\n" + "，".join(notes) + "。"
    rows = []
    if state in ("working", "sending") or step == "search":
        rows.append(Btn(label="查进度", data=f"/图片进度 {ident}", reply=group))
    if state in ("ready", "send_failed", "working"):
        rows.append(Btn(label="发送已选图", data=f"/发送已通过 {ident}", reply=group))
    if group and rows:
        prefix = "也可以回复这条消息并发送 " if keyboard else "请回复这条消息并发送 "
        text += "\n" + prefix + " 或 ".join(button.data for button in rows)
    elif not keyboard and rows:
        text += "\n" + "\n".join(button.data for button in rows)
    elif state == "working":
        text += "\n稍后也可以直接发「查进度」或「发送已选图」。"
    elif state in ("ready", "send_failed"):
        text += "\n也可以直接发「发送已选图」。"
    return text, [rows] if rows else []


def has_job(scope, ident):
    if ident and not store.ID.fullmatch(ident):
        return False
    return store.get(scope, ident) is not None


async def handle_private_turn(view, scope, sender, receipt, request, *, selected=(), pick=None,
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

    scoped = json.dumps([media_scope, scope, generation] if generation else [media_scope, scope], ensure_ascii=False)
    await handle_turn(view, scoped, (media_scope, actor, json.loads(scope)[2], event, lambda: valid() and still_current()),
                      send_batch, receipt, request, keyboard=sender.supports_keyboard, selected=selected, pick=pick)


async def handle_turn(view, scoped, delivery_scope, send_batch, receipt, request, *, keyboard, selected=(), pick=None):
    from lib.token_ledger import set_usage_context

    action, arg, wanted = request
    media_scope, _, _, event, valid = delivery_scope
    if not valid():
        await receipt("当前会话已变更，请重新发一次。", [])
        return
    if action in ("search", "fetch"):
        if action == "fetch" and not ledger.attempt(media_scope):
            await receipt("图片处理额度已用完，可以稍后再试。", [])
            return
        if action == "search" and not arg:
            await receipt("发 /搜图 关键词，或告诉我想找几张，比如“找三张长城照片”。", [])
            return
        try:
            store.cleanup()
        except OSError as exc:
            logger.warning("[image_job] cleanup failed error={}", type(exc).__name__)
        job, created = store.create(scoped, event, arg[:180], wanted)
        if created:
            set_usage_context(view.user_id, view.group_id, "group" if view.is_group else "private")
            events.record_image(job, "working", [])
            task = asyncio.create_task(_process(job, delivery_scope, selected=selected, pick=pick))
            _tasks.add(task)
            task.add_done_callback(_tasks.discard)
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
        if result == "sent":
            return
        job = store.get(scoped, job["id"]) or job
    if valid():
        text, rows = _receipt(job, keyboard, action, group=view.is_group)
        await receipt(text, rows)
