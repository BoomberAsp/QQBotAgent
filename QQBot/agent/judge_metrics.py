"""Per-batch operational metrics. Never store chat text, model bodies or member IDs here."""
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
import json
import math
import statistics
import time

from . import group_growth as growth, growth_judge as judge


@dataclass
class Batch:
    trigger: str
    segments: int
    wait_ms: int = 0
    merged: int = 0
    duplicates: int = 0
    dropped: int = 0
    screened: int = 0
    reviews: int = 0
    completed: int = 0
    hits: int = 0
    elapsed_ms: int = 0
    failure: str = ""
    calls: list = field(default_factory=list)

    def observe(self, stage, attempt, seconds, usage, error):
        def tokens(*names):
            for name in names:
                value = usage.get(name) if isinstance(usage, dict) else None
                if type(value) is int and 0 <= value < 10**9:
                    return value
            return None

        incoming = tokens("input_tokens", "prompt_tokens")
        outgoing = tokens("output_tokens", "completion_tokens")
        total = tokens("total_tokens")
        if total is None and incoming is not None and outgoing is not None:
            total = incoming + outgoing
        self.calls.append(dict(stage=stage, retry=attempt > 0, ms=round(seconds * 1000),
                               incoming=incoming, outgoing=outgoing, total=total, error=error))


def save(store, scope, epoch, batch):
    # Keep telemetry independent from the score transaction.
    now = time.time()
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if not judge.active(growth._config(db, scope), epoch):
            return
        db.execute("INSERT INTO growth_judge_batches(scope,finished,metrics) VALUES (?,?,?)",
                   (scope, now, json.dumps(asdict(batch), ensure_ascii=False, separators=(",", ":"))))
        db.execute("DELETE FROM growth_judge_batches WHERE finished<?", (now - 31 * 86400,))


def _summary(scores):
    if not scores:
        return None
    return dict(min=round(min(scores), 3), median=round(statistics.median(scores), 3),
                max=round(max(scores), 3))


def _scores(db, scope, start, end):
    rows = db.execute("""SELECT SUM(samples), SUM(hits), SUM(points), judge_listed
        FROM growth_judge_days JOIN growth_members USING(scope,actor)
        WHERE scope=? AND day BETWEEN ? AND ? GROUP BY actor""", (scope, start, end))
    members = [(judge.Stats(n, h, s), listed) for n, h, s, listed in rows]
    values = [v for v, _ in members]
    bins = [0] * 6
    for item in values:
        index = 0 if item.score == 0 else min(5, int(item.score // 20) + 1)
        bins[index] += 1
    ranked = [v for v, listed in members if listed and v.qualified]
    return dict(people=len(values), positive=sum(v.hits > 0 for v in values),
                samples=sum(v.samples for v in values), hits=sum(v.hits for v in values),
                enough_samples=sum(v.samples >= judge.MIN_SAMPLES for v in values),
                qualified=sum(v.qualified for v in values), listed=len(ranked), bins=bins,
                positive_raw=_summary([v.raw_score for v in values if v.hits]),
                positive_display=_summary([v.score for v in values if v.hits]),
                listed_display=_summary([v.score for v in ranked]))


def _operations(db, scope, start, end):
    rows = db.execute("""SELECT finished,metrics FROM growth_judge_batches
        WHERE scope=? AND finished>=? AND finished<? ORDER BY finished DESC,id DESC""",
                      (scope, start, end))
    counters = Counter()
    errors = Counter()
    triggers = Counter()
    latencies = []
    recent = []
    first = last = None
    for finished, encoded in rows:
        batch = json.loads(encoded)
        first = finished
        if last is None:
            last = finished
        counters["batches"] += 1
        triggers[batch["trigger"]] += 1
        for key in ("segments", "merged", "duplicates", "dropped", "screened", "reviews", "completed", "hits"):
            counters[key] += batch[key]
        failed = batch["segments"] - batch["completed"]
        counters["skipped"] += failed
        counters["failed_batches"] += int(failed > 0)
        issues = []
        if batch["failure"]:
            issues.append(batch["failure"])
        for call in batch["calls"]:
            latencies.append(call["ms"])
            counters["calls"] += 1
            counters["retries"] += call["retry"]
            if call["error"]:
                counters["failed_calls"] += 1
                label = "初筛" if call["stage"] == "screen" else "复判"
                issues.append(f"{label} · {call['error']}")
            for key in ("incoming", "outgoing", "total"):
                if call[key] is not None:
                    counters[key] += call[key]
                    counters[key + "_reported"] += 1
        errors.update(issues)
        if len(recent) < 20:
            recent.append(dict(finished=finished, trigger=batch["trigger"], segments=batch["segments"],
                               reviews=batch["reviews"], hits=batch["hits"], skipped=failed,
                               calls=len(batch["calls"]), elapsed_ms=batch["elapsed_ms"],
                               wait_ms=batch["wait_ms"], issues=list(dict.fromkeys(issues))))
    latencies.sort()
    summary = {key: counters[key] for key in (
        "batches", "segments", "merged", "duplicates", "dropped", "screened", "reviews", "completed",
        "hits", "skipped", "failed_batches", "calls", "retries", "failed_calls")}
    usage = {key: dict(tokens=counters[key] if counters[key + "_reported"] else None,
                       reported=counters[key + "_reported"]) for key in ("incoming", "outgoing", "total")}
    return dict(**summary, first=first, last=last, usage=usage, triggers=dict(triggers),
                issues=errors.most_common(), recent=recent,
                median_ms=statistics.median(latencies) if latencies else None,
                p95_ms=latencies[math.ceil(.95 * len(latencies))-1] if latencies else None)


def snapshot(store, scope, period, when=None):
    now = time.time() if when is None else when
    start, end = judge.interval(period, now)

    def midnight(day):
        return datetime.combine(day, datetime.min.time(), tzinfo=growth.LOCAL_TIME).timestamp()

    with store.db() as db:
        db.execute("BEGIN")
        config = growth._config(db, scope)
        scores = _scores(db, scope, start, end)
        operations = _operations(db, scope, midnight(date.fromisoformat(start)),
                                 midnight(date.fromisoformat(end) + timedelta(days=1)))
        days = [dict(day=day, people=n, samples=samples, hits=hits)
                for day, n, samples, hits in db.execute("""SELECT day,COUNT(*),SUM(samples),SUM(hits)
                    FROM growth_judge_days WHERE scope=? AND day BETWEEN ? AND ?
                    GROUP BY day ORDER BY day DESC""", (scope, start, end))]
    return dict(period=period, start=start, end=end, now=now, enabled=bool(judge.active(config)),
                min_samples=judge.MIN_SAMPLES, min_hits=judge.MIN_HITS,
                scores=scores, days=days, operations=operations)
