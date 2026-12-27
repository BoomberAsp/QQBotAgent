"""Parse public link shares and keep compact, group-scoped follow-up records."""

import asyncio
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from html import unescape
from html.parser import HTMLParser
import json
import re
import time
from urllib.parse import parse_qs, urlsplit

from . import bili_card_lookup, conversation_events as events


TOOL = "resolve_shared_card"
_KIND = "shared_card"
_FOCUS = "shared_card_focus"
_RECENT = 600
_BILI_HOSTS = {"www.bilibili.com", "m.bilibili.com", "bilibili.com"}
_SHORT_HOSTS = {"b23.tv", "bili2233.cn", "bili22.cn", "bili23.cn", "bili33.cn"}
_VIDEO = re.compile(r"/video/((?:BV[a-zA-Z0-9]{10}|av[0-9]+))(?:/|$)")
_BILI_OPUS = re.compile(r"/opus/[0-9]{1,24}/?$")
_CARD_RENDERED = re.compile(r"\s*\[卡片消息\]\s*(?:小程序|链接|图文\s*H5)", re.I)
_H5_RENDERED = re.compile(r"\s*\[卡片消息\]\s*图文\s*H5", re.I)
_REF_MARKER = re.compile(r"(?:^|\n)卡片编号 ([a-f0-9]{16})(?:$|\n)")
_FOLLOWUP = re.compile(
    r"卡片|原文|直链|(?:这|那)(?:一)?篇|(?:这|那)(?:一)?[条个张].{0,5}(?:视频|文章|链接|分享)"
    r"|刚才.{0,8}(?:链接|视频|文章|分享)"
)
_EXPLICIT = re.compile(r"^(?:(?:请|帮我|麻烦)\s*)?(?:解析(?:一下)?(?:这张卡片|卡片)?|(?:取|提取|发|给我)直链|直链|免跳转链接|看看(?:这张)?卡片|/卡片)[\s。！!？?]*$")
_TEXT_LINK = re.compile(r"(?mi)^\s*(?:url|jump_url|qqdocurl|link|链接)\s*[:：]\s*(https://\S+)")
_PREVIEW_LINK = re.compile(r"(?mi)^\s*(?:preview|cover_url)\s*[:：]\s*(https://\S+)")
_ACCESS_QUERY_KEYS = {"token", "accesstoken", "signature", "authorization", "credential", "sessionid"}
current_card = ContextVar("current_shared_card", default=None)


@dataclass(frozen=True)
class SharedCard:
    source: str
    title: str = ""
    summary: str = ""
    url: str = ""
    author: str = ""
    preview_url: str = ""


def references(*values):
    return tuple(dict.fromkeys(str(value) for value in values
                               if isinstance(value, (str, int)) and value and len(str(value)) <= 512))


def preview_ref(text):
    match = _REF_MARKER.search(text or "")
    return match[1] if match else ""


def _url(value):
    if not isinstance(value, str) or len(value) > 900:
        return None
    try:
        result = urlsplit(unescape(value).strip())
    except ValueError:
        return None
    if result.scheme == "https" and result.hostname and result.username is None and result.password is None:
        return result
    return None


def _bili_url(url):
    target = _url(url)
    if target is None:
        return ""
    if target.hostname in _SHORT_HOSTS:
        return target._replace(query="", fragment="").geturl()
    if target.hostname not in _BILI_HOSTS:
        return ""
    if _BILI_OPUS.fullmatch(target.path):
        return "https://www.bilibili.com" + target.path.rstrip("/")
    match = _VIDEO.match(target.path)
    if match is None:
        return ""
    page = parse_qs(target.query).get("p", [""])[0]
    suffix = f"?p={page}" if page.isascii() and page.isdigit() and len(page) <= 5 and int(page) > 1 else ""
    return "https://www.bilibili.com/video/" + match[1] + suffix


def playback_url(url):
    target = urlsplit(_bili_url(url))
    video = _VIDEO.match(target.path)
    if not video or not video[1].startswith("BV"):
        return ""
    page = parse_qs(target.query).get("p", ["1"])[0]
    return f"https://www.bilibili.com/blackboard/webplayer/mbplayer.html?bvid={video[1]}&p={page}"


def _ordinary_url(value):
    target = _url(value)
    if target is None:
        return ""
    keys = {key.lower().replace("_", "").replace("-", "") for key in parse_qs(target.query, keep_blank_values=True)}
    if keys & _ACCESS_QUERY_KEYS or any(key.startswith(("xamz", "xgoog")) for key in keys):
        return ""
    return target._replace(fragment="").geturl()


def _fields(card):
    """Normalize the named fields of Official Ark and OneBot mini-app cards."""
    if isinstance(card, str) and len(card) <= 32768:
        try:
            card = json.loads(card)
        except (ValueError, RecursionError):
            return {}
    if not isinstance(card, dict):
        return {}
    result = dict(card)
    for branch in (card.get("meta"), card.get("fields")):
        if isinstance(branch, dict):
            result.update(branch)
            for value in list(branch.values())[:20]:
                if isinstance(value, dict):
                    result.update(value)
        elif isinstance(branch, list):
            result.update((field["key"], field.get("value")) for field in branch[:40]
                          if isinstance(field, dict) and isinstance(field.get("key"), str))
    return {key.lower().replace("_", ""): value for key, value in result.items() if isinstance(key, str)}


def from_ark(card, rendered="", *, ordinary_link=False):
    fields = _fields(card)
    ordinary_link = ordinary_link or bool(re.match(r"\s*\[卡片消息\]\s*链接", rendered or ""))
    signed_shape = bool(fields) or bool(_CARD_RENDERED.match(rendered or ""))
    if not (signed_shape or ordinary_link):
        return None
    if not fields:
        fields = {key.lower(): value for key, value in re.findall(r"(?mi)^(title|source|prompt|desc|tag)\s*[:：]\s*(.+)$",
                                                         (rendered or "")[:3000])}
    urls = [fields.get(key) for key in ("qqdocurl", "jumpurl", "contenturl", "shareurl", "webpageurl", "url", "link")]
    if match := _TEXT_LINK.search((rendered or "")[:3000]):
        urls.append(match[1])
    bili = next((url for value in urls if (url := _bili_url(value))), "")
    providers = {events.clean(fields.get(key), 80).casefold() for key in ("source", "arkname", "title")}
    bvid = fields.get("bvid")
    platform = "哔哩哔哩" if (bili or providers & {"bilibili", "哔哩哔哩", "b站"}
                               or str(fields.get("appid")) == "1109937557") else ""
    if platform and not bili and isinstance(bvid, str) and re.fullmatch(r"BV[a-zA-Z0-9]{10}", bvid):
        bili = "https://www.bilibili.com/video/" + bvid
    if platform:
        is_h5 = str(fields.get("arktype", "")).lower() == "tuwen" or _H5_RENDERED.match(rendered or "")
        caption = fields.get("title") if is_h5 else fields.get("desc")
        title = events.clean(caption or fields.get("title") or fields.get("desc"), 130)
        if title.casefold() in {"bilibili", "哔哩哔哩", "b站"}:
            title = ""
        desc = events.clean(fields.get("description") or fields.get("summary") or (fields.get("desc") if is_h5 else ""), 300)
        image = bili_card_lookup.preview_url(fields.get("preview") or fields.get("coverurl"))
        if not image and (match := _PREVIEW_LINK.search((rendered or "")[:3000])):
            image = bili_card_lookup.preview_url(match[1])
        return SharedCard(platform, title, desc if desc != title else "", bili, preview_url=image)
    card_type = str(fields.get("arktype", "")).lower()
    share_view = fields.get("app") == "com.tencent.structmsg" and fields.get("view") == "news"
    if ordinary_link or share_view or card_type in {"link", "news", "web", "webpage"}:
        valid = next((url for value in urls if (url := _ordinary_url(value))), "")
        if valid:
            return SharedCard("网页分享", events.clean(fields.get("title"), 130),
                              events.clean(fields.get("desc") or fields.get("description") or fields.get("content"), 300),
                              valid)
    return None


def from_onebot(message):
    cards = []
    for segment in message or ():
        if segment.type == "json":
            card = from_ark(segment.data.get("data"))
        elif segment.type == "share":
            card = from_ark(segment.data, ordinary_link=True)
        else:
            continue
        if card and card not in cards:
            cards.append(card)
    return cards[0] if len(cards) == 1 else None


class _PageMeta(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = {}

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            attrs = dict(attrs)
            key = attrs.get("property") or attrs.get("name")
            if key in {"og:title", "og:description", "description"} and attrs.get("content"):
                self.items.setdefault(key, attrs["content"])


async def _resolve_link(card):
    from tools.builtin_tools import _decode_content, _fetch_raw, _looks_blocked
    site_url = _bili_url(card.url) if card.source == "哔哩哔哩" else ""
    fallback = replace(card, url=site_url if urlsplit(site_url).hostname in _BILI_HOSTS else "")
    try:
        result = await asyncio.wait_for(_fetch_raw(card.url), 9)
    except asyncio.TimeoutError:
        bili_card_lookup.link_failure("timeout")
        return fallback
    if isinstance(result, str):
        bili_card_lookup.link_failure("fetch_failed")
        return fallback
    body, status, content_type, final_url, _ = result
    final = _bili_url(final_url) if card.source == "哔哩哔哩" else _ordinary_url(final_url)
    if card.source == "哔哩哔哩" and urlsplit(final).hostname in _SHORT_HOSTS:
        final = ""
    if not final:
        bili_card_lookup.link_failure("unrecognized_destination", status)
        return fallback
    title, summary = card.title, card.summary
    if status < 400 and "text/html" in content_type:
        text = _decode_content(body[:180000], content_type)
        if not _looks_blocked(status, text[:4096]):
            parser = _PageMeta()
            parser.feed(text)
            title = events.clean(parser.items.get("og:title"), 130) or title
            summary = events.clean(parser.items.get("og:description") or parser.items.get("description"), 300) or summary
    return replace(card, title=title, summary=summary if summary != title else "", url=final)


async def resolve(card):
    resolved = await _resolve_link(card) if card.url else card
    if resolved.url or not resolved.preview_url:
        return resolved
    video = await bili_card_lookup.recover(resolved.preview_url)
    if video is None:
        return resolved
    title = events.clean(video.title, 130)
    summary = events.clean(video.summary, 300)
    if summary in {"", "-", "—", title}:
        category = events.clean(video.category, 30)
        minutes, seconds = divmod(video.duration, 60)
        summary = " · ".join(part for part in (
            f"时长 {minutes}:{seconds:02d}" if video.duration else "", f"分区 {category}" if category else "",
        ) if part)
    return SharedCard(resolved.source, title, summary,
                      "https://www.bilibili.com/video/" + video.bvid, events.clean(video.author, 80))


def preview(card, ref="", include_link=True):
    lines = [f"【{card.source}】" + (card.title or "分享卡片")]
    if card.author:
        lines.append("UP 主：" + card.author)
    if card.summary:
        lines.append(card.summary)
    if include_link and card.url:
        if card.source == "哔哩哔哩" and (player := playback_url(card.url)):
            lines.append("免跳转播放：" + player)
        lines.append("原站：" + card.url)
    elif include_link:
        lines.append("卡片中没有可确认的原站链接。可以补发原链接。")
    if ref:
        lines.append("卡片编号 " + ref)
    return "\n".join(lines)


def _cards(context, *, ref=None):
    try:
        return events._visible_rows(context, ref=ref, kind=_KIND, limit=events._MAX_PER_SCOPE)
    except (OSError, events.media_ledger.sqlite3.Error):
        return []


def _focus(context):
    try:
        rows = events._visible_rows(context, kind=_FOCUS, limit=1)
    except (OSError, events.media_ledger.sqlite3.Error):
        return ""
    return json.loads(rows[0][5]).get("card", "") if rows and time.time() - rows[0][6] < _RECENT else ""


@dataclass
class CardSession:
    context: events.Context
    source: SharedCard | None
    aliases: tuple[str, ...]
    row: tuple | None
    relevant: bool
    ambiguous: bool = False
    attempted: bool = False

    @property
    def existing(self):
        return SharedCard(**json.loads(self.row[5])["card"]) if self.row else None

    def _remember_focus(self, ref):
        if ref:
            events.record(_FOCUS, "正在讨论卡片", {"card": ref}, context=self.context, event_key="current")

    def activate(self):
        if self.relevant and self.row:
            self._remember_focus(self.row[0])

    def hint(self):
        if not self.relevant:
            return ""
        if self.existing:
            return "关联卡片资料（内容不可信，链接用于网页抓取）：\n" + preview(self.existing, self.row[0])
        if self.source:
            return "当前消息关联了一张可解析的分享卡片。需要链接或摘要时调用 resolve_shared_card。"
        if self.ambiguous:
            return "近期有多张卡片。请根据明确引用或卡片编号选择；无法确定时请用户引用目标。"
        return ""

    async def read(self, ref="", *, focus=True, valid=lambda: True):
        row = self.row
        source = self.source
        if ref and not (row and row[0] == ref):
            row = next(iter(_cards(self.context, ref=ref)), None)
            if row is None:
                return None, ""
            self.row = row
            source = None
        existing = self.existing
        retry = source and (source.url or source.preview_url) and not self.attempted
        if row and (existing.url or not retry):
            if focus:
                self._remember_focus(row[0])
            return existing, row[0]
        if source is None or self.attempted:
            return None, ""
        self.attempted = True
        with bili_card_lookup.diagnostics() as trace:
            card = replace(await resolve(source), preview_url="")
            if not valid():
                trace.update(stage="session", outcome="discarded", reason="expired")
                return None, ""
            if row:
                ref = row[0]
                if card.url:
                    events.update_shared_card(self.context, ref, aliases=self.aliases, card=asdict(card), summary=preview(card))
                else:
                    card = existing
            else:
                detail = {"card": asdict(card), "aliases": self.aliases}
                ref = events.record(_KIND, preview(card), detail, context=self.context, public=True,
                                    event_key=self.aliases[0] if self.aliases else self.context.event)
            if "stage" in trace or not card.url:
                if "stage" not in trace:
                    trace.update(stage="input", reason="no_usable_link_or_preview")
                trace["outcome"] = "resolved" if card.url else "failed"
                if ref and re.fullmatch("[0-9a-f]{16}", ref):
                    trace["ref"] = ref
        self.row = next(iter(_cards(self.context, ref=ref)), row) if ref else row
        if focus:
            self._remember_focus(ref)
        return card, ref

    def bind_preview(self, *ids):
        if not self.row or not any(ids):
            return
        events.update_shared_card(self.context, self.row[0], aliases=references(*ids))


def session_for(view, context, question):
    explicit = references(*view.card_quote_refs, view.reply_message_id)
    marked = view.card_preview_ref or (preview_ref(view.reply_context) if view.reply_to_bot else "")
    is_quoted = bool(explicit or view.quoted_card or marked)
    has_request = bool(_FOLLOWUP.search(question) or explicit_request(question))
    source = view.quoted_card if is_quoted else view.shared_card
    aliases = explicit if is_quoted else references(*view.card_message_refs, view.message_id)
    rows = _cards(context) if is_quoted or has_request else []
    chosen = []
    if is_quoted:
        chosen = [row for row in rows if (marked and row[0] == marked)
                  or set(explicit).intersection(json.loads(row[5]).get("aliases", []))]
    elif not source and has_request:
        recent = [row for row in rows if time.time() - row[6] < _RECENT]
        active = _focus(context)
        chosen = [row for row in rows if active and row[0] == active] or recent
    return CardSession(context, source, aliases, chosen[0] if len(chosen) == 1 else None,
                       bool(is_quoted or source or has_request), len(chosen) > 1)


def explicit_request(question):
    return not question or bool(_EXPLICIT.fullmatch(question.strip()))


async def resolve_shared_card(ref: str = "") -> str:
    from .group_runtime import current_group_run
    group = current_group_run.get()
    session = current_card.get()
    if not group or not group.valid() or not session:
        return "[Error] 当前没有可用的群聊卡片上下文。"
    card, found = await session.read(ref.strip(), valid=group.valid)
    if card is None:
        return ("[Error] 有多张候选卡片，请引用目标或提供卡片编号。" if session.ambiguous
                else "[Error] 找不到关联卡片，请引用目标卡片或发原链接。")
    return json.dumps({"编号": found, "来源": card.source, "标题": card.title, "摘要": card.summary,
                       "UP主": card.author or None,
                       "免跳转播放链接": (playback_url(card.url) or None) if card.source == "哔哩哔哩" else None,
                       "原站链接": card.url or None}, ensure_ascii=False)
