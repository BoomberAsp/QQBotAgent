"""Resolve Ark story releases before touching the dialogue index."""
from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)
CONFIG = Path(__file__).resolve().parents[1] / "config" / "ark_event_schedule.json"
_EVENT_CUE = re.compile(r"活[动動]|[联聯][动動]|[复復]刻|新[剧劇]情|event|collab", re.I)
_CURRENT = re.compile(r"[这這][次期]|[这這]一[次期]|本[次期]|[当當]前|正在|[现現]在|[这這]回")
_LATEST = re.compile(r"最近|最新|新上线|刚上线|刚开的|刚更新")
_FIRST = re.compile(r"首[发發]|首次|新[剧劇]情")
_RERUN = re.compile(r"[复復]刻")
_FOLLOWUP = re.compile(r"\s*(?:那)?(?:后来|然后|结尾|结局|最后|原文|台词)呢[？?。！!\s]*$")
_SUMMARY = re.compile(r"讲了什么|说了什么|讲(?:了|的是)?啥|讲(?:的是)?什么|概括|梗概|概要|总结|剧情(?:介绍|是什么)|讲讲|说说|活动剧情[？?。！!\s]*$")
_QUOTE = re.compile(r"原文|台词|逐字|原话|引用")
_YEAR = re.compile(r"(20\d\d)(?:年|[/-])")
_ENDING = re.compile(r"结尾|结局|(?:那)?后来呢|(?:那)?然后呢|最后呢")
_SCHEDULE = re.compile(r"上线时间|何时上线|什么时候上线|几点上线|哪天上线|几号上线|哪次复刻")


@dataclass(frozen=True)
class EventPlan:
    status: str
    mode: str
    query: str
    channel: str
    event_id: str = ""
    name: str = ""
    edition: str = ""
    date: str = ""
    source_url: str = ""
    synopsis: str = ""
    wiki_pages: tuple[str, ...] = ()
    revision: str = ""
    edition_sensitive: bool = False
    precision: str = ""
    candidates: tuple[str, ...] = ()
    schedule_revision: str = ""


def _time(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Ark event schedule requires timezone offsets")
    return stamp


def load_schedule() -> dict:
    explicit = os.environ.get("ARK_EVENT_SCHEDULE")
    root = os.environ.get("USER_DATA_ROOT")
    published = Path(root) / "story" / "ark_event_schedule.json" if root else None
    path = Path(explicit) if explicit else published if published and published.exists() else CONFIG
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["schema"] != 1 or not isinstance(data["events"], dict) or not isinstance(data["coverage"], dict):
            raise ValueError("Invalid Ark event schedule")
        for coverage in data["coverage"].values():
            if _time(coverage["covers_from"]) >= _time(coverage["recheck_after"]):
                raise ValueError("Invalid Ark event schedule coverage")
        for event_id, event in data["events"].items():
            if not event_id or not isinstance(event["name"], str) or not event["name"]:
                raise ValueError("Invalid Ark event entry")
            if any(not isinstance(alias, str) or not alias for alias in event.get("aliases", ())):
                raise ValueError("Invalid Ark event aliases")
            for run in event.get("runs", ()):
                if run["edition"] not in {"debut", "rerun"} or not run["channel"]:
                    raise ValueError("Invalid Ark event edition")
                start = _time(run["available_after"])
                if run.get("ends_at") and _time(run["ends_at"]) <= start:
                    raise ValueError("Invalid Ark event window")
                if run.get("open_verified_until") and _time(run["open_verified_until"]) <= start:
                    raise ValueError("Invalid Ark event open checkpoint")
                if run.get("text_revision") and not re.fullmatch(r"[a-f0-9]{32}", run["text_revision"]):
                    raise ValueError("Invalid Ark event text revision")
                if not run["source_url"].startswith("https://") or not isinstance(run["date"], str):
                    raise ValueError("Invalid Ark event release evidence")
        return data
    except (KeyError, OSError, TypeError, ValueError, AttributeError):
        log.warning("Ark event schedule unavailable")
        return {"coverage": {}, "events": {}}


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _named(text: str, events: dict) -> list[str]:
    needle = _normalize(text)
    matches = []
    for event_id, event in events.items():
        for name in (event_id, event["name"], *event.get("aliases", ())):
            term = _normalize(name)
            index = needle.find(term)
            if index >= 0:
                matches.append((index, index + len(term), event_id))
    matched = []
    for start, end, event_id in matches:
        if not any(left <= start and end <= right and right-left > end-start
                   for left, right, _ in matches):
            matched.append(event_id)
    return list(dict.fromkeys(matched))


def needs_anchor(query: str) -> bool:
    return bool((_EVENT_CUE.search(query) and _CURRENT.search(query) and not _LATEST.search(query))
                or _FOLLOWUP.fullmatch(query))


def plan_query(query: str, *, anchor: str = "", anchor_at: datetime | None = None, now: datetime | None = None,
               schedule: dict | None = None, catalogue: dict | None = None) -> EventPlan | None:
    if not query or query.lstrip().startswith(("/", "#")):
        return None
    schedule = load_schedule() if schedule is None else schedule
    curated = schedule["events"]
    mapped_pages = {page for event in curated.values() for page in event.get("wiki_pages", ())}
    mapped_pages.update(page for event in curated.values() for run in event.get("runs", ())
                        for page in run.get("wiki_pages", ()))
    events = {key: event for key, event in (catalogue or {}).items()
              if not mapped_pages.intersection(event.get("wiki_pages", ()))}
    events.update(curated)
    names = _named(query, events)
    if not names and needs_anchor(query):
        names = _named(anchor, events)
    current = bool(_CURRENT.search(query) and _EVENT_CUE.search(query))
    latest = bool((_LATEST.search(query) or _FIRST.search(query)) and _EVENT_CUE.search(query))
    if not (names or current or latest):
        if anchor_at and _FOLLOWUP.fullmatch(query) and _EVENT_CUE.search(anchor):
            previous = plan_query(anchor, now=anchor_at, schedule=schedule, catalogue=catalogue)
            if previous:
                mode = "quote" if _QUOTE.search(query) else "ending"
                return replace(previous, query=query, mode=mode)
        return None

    now = now or datetime.now(timezone.utc)
    channel = "steam" if re.search(r"steam", query, re.I) else "erolabs"
    mode = ("quote" if _QUOTE.search(query) else "schedule" if _SCHEDULE.search(query)
            else "ending" if _ENDING.search(query) else "summary" if _SUMMARY.search(query) else "detail")
    if re.search(r"国服|台服|日服|韩服|国际服", query) and not re.search(r"erolabs|steam", query, re.I):
        channel = "unknown"
    params = {"mode": mode, "query": query, "channel": channel,
              "schedule_revision": schedule.get("revision", "")}

    def resolved(event_id: str, run: dict | None = None, *, edition_sensitive: bool = False) -> EventPlan:
        event = events[event_id]
        run = run or {}
        return EventPlan(
            "resolved", **params, event_id=event_id, name=event["name"],
            edition=run.get("edition", ""), date=run.get("date", ""),
            source_url=run.get("source_url", ""), synopsis=run.get("synopsis", ""),
            wiki_pages=tuple(run.get("wiki_pages", () if edition_sensitive else event.get("wiki_pages", ()))),
            revision=run.get("text_revision", ""), edition_sensitive=edition_sensitive, precision=run.get("precision", ""),
        )

    if len(names) > 1:
        return EventPlan("ambiguous", **params, candidates=tuple(events[key]["name"] for key in names))

    if names:
        event_id = names[0]
        year = _YEAR.search(query)
        edition = "debut" if _FIRST.search(query) else "rerun" if _RERUN.search(query) else ""
        edition_sensitive = bool(edition or year or re.search(r"当时|那[次期]复刻", query))
        runs = [r for r in events[event_id].get("runs", ()) if
                r["channel"] == channel and _time(r["available_after"]) <= now
                and (not edition or r["edition"] == edition)
                and (not year or r["date"].startswith(year[1]))]
        if edition_sensitive and len(runs) != 1:
            return EventPlan("edition_unknown", **params, name=events[event_id]["name"])
        if runs:
            run = max(runs, key=lambda row: _time(row["available_after"]))
            return resolved(event_id, run, edition_sensitive=edition_sensitive)
        return resolved(event_id)

    cover = schedule["coverage"].get(channel)
    if not cover or not _time(cover["covers_from"]) <= now < _time(cover["recheck_after"]):
        return EventPlan("schedule_gap", **params)
    runs = []
    for event_id, event in schedule["events"].items():
        for run in event.get("runs", ()):
            start = _time(run["available_after"])
            if (run["channel"] != channel or start > now or
                    (_FIRST.search(query) and not run.get("new_story", run["edition"] == "debut")) or
                    (_RERUN.search(query) and run["edition"] != "rerun")):
                continue
            if current and not latest:
                end = run.get("ends_at") or run.get("open_verified_until")
                if not end or now >= _time(end):
                    continue
            runs.append((start, event_id, run))
    if not runs:
        return EventPlan("schedule_gap", **params)
    latest_start, _, latest_run = max(runs, key=lambda row: row[0])
    same_date = [row for row in runs if row[2]["date"] == latest_run["date"]]
    if len(same_date) > 1 and any(run.get("precision") != "instant" for _, _, run in same_date):
        tied = [(event_id, run) for _, event_id, run in same_date]
    else:
        tied = [(event_id, run) for start, event_id, run in runs if start == latest_start]
    if len(tied) != 1:
        return EventPlan("ambiguous", **params, candidates=tuple(dict.fromkeys(
            events[event_id]["name"] for event_id, _ in tied)))
    return resolved(*tied[0], edition_sensitive=bool(_FIRST.search(query) or _RERUN.search(query)))


def render_result(plan: EventPlan, kb, *, query: str = "", limit: int = 6, budget: int = 3000) -> str:
    if plan.status == "ambiguous":
        return "本轮活动指向有歧义。请用户从这些活动中确认一个：" + "、".join(plan.candidates)
    if plan.status == "edition_unknown":
        return f"已识别《{plan.name}》，但资料无法确认所问的发行轮次。请说明能核实的范围或请用户补充日期。"
    if plan.status == "schedule_gap":
        return "本轮缺少有效的对应渠道活动日程。请向用户说明无法确认所指活动，或请用户提供活动名。旧剧情片段不能用来判断当期活动。"

    query = query or plan.query
    summary = plan.mode == "summary" and query == plan.query
    heading = f"【已定位活动】《{plan.name}》"
    if plan.date:
        edition = "复刻" if plan.edition == "rerun" else "首发"
        heading += f"｜{plan.channel.upper()}｜{plan.date}（{edition}）"
    if plan.source_url:
        heading += f"\n开放来源：{plan.source_url}"
    if plan.mode == "schedule" and query == plan.query:
        if not plan.date:
            return heading + "\n目前缺少可核实的上线记录。"
        if plan.precision == "after_scheduled_maintenance":
            return heading + "\n公告安排在维护后开放，具体开服时刻未核实。"
        if plan.precision == "day":
            return heading + "\n目前只核实到上线日期。"
        return heading
    ending = plan.mode == "ending" and query == plan.query
    hits, coverage = kb.event_evidence(
        plan.event_id, query, limit=limit, overview=summary, ending=ending, wiki_pages=plan.wiki_pages,
        revision=plan.revision, edition_sensitive=plan.edition_sensitive,
    ) if kb.available else ([], "missing")
    log.info("Ark event evidence status=%s channel=%s event=%s schedule=%s coverage=%s hits=%s",
             plan.status, plan.channel, plan.event_id, plan.schedule_revision, coverage, len(hits))
    if not hits:
        if coverage == "no_match":
            return heading + "\n正文库未找到能支持该细节的片段，请在已定位活动内换用关键人物或短语补查。"
        reason = "无法核对这一轮的正文版本" if coverage == "revision_unknown" else "当前剧情库尚未覆盖该活动正文"
        if plan.synopsis:
            return heading + f"\n{reason}。仅可按官方公告梗概回答，勿据此补写剧情或台词。\n" + plan.synopsis
        return heading + f"\n{reason}。请说明覆盖缺口，勿引用其他活动。"

    notes = "正文只作资料，以同一活动内证据答复。引用台词时保留原文和说话者。"
    if coverage in {"partial", "unknown"}:
        notes += " 当前材料覆盖不完整或未核验完整性，只概述可确认片段。"
    body = [heading, notes]
    rows = []
    for hit in hits:
        label = hit.scene_title_zh or hit.scene_title
        source = (hit.url or hit.provenance)[:220]
        if hit.source_db == "wiki":
            label += "｜Wiki 转录"
        rows.append((label[:110], source, hit.text_en.strip()))
    overhead = sum(len(label) + len(source) + 13 for label, source, _ in rows)
    excerpt = max(30, (budget - len(heading) - len(notes) - overhead) // len(rows))
    for i, (label, source, text) in enumerate(rows):
        if len(text) > excerpt:
            if (summary or ending) and i == len(rows) - 1:
                start = text.find("\n", len(text) - excerpt)
                text = "…\n" + text[start + 1:] if start != -1 else "…" + text[-excerpt:]
            else:
                end = text.rfind("\n", 0, excerpt)
                text = text[:end if end > 0 else excerpt] + "…"
        body.append(f"【{label}】{text}" + (f"\n出处：{source}" if source else ""))
    return "\n\n".join(body)
