"""Bounded, transient queues for group wordplay. No turn or reply quota is consumed."""
import asyncio
import contextvars
import logging
import re
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field

from . import group_growth as growth, growth_judge, growth_policy, judge_metrics, judge_model
from .group_state import identity_for, scope_for

log = logging.getLogger(__name__)
INTERVAL = 300
MERGE_SECONDS = 15
DUP_SECONDS = 120
CONTEXT_SECONDS = 600
MAX_BATCH = 12
MAX_TOKENS = 1500
MAX_TEXT = 600
MAX_PENDING = 256
_workers = {}


def clean(text):
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[\u200b-\u200d\ufeff]", "", text)
    text = re.sub(r"https?://\S+|www\.\S+|<@!?[\w.-]+>|\[CQ:[^\]]+\]", " ", text, flags=re.I)
    text = re.sub(r"\S+@\S+|@\S+|\d{5,}|(?:sk-|Bearer\s+)[\w.-]+", " ", text, flags=re.I)
    return " ".join(text.split())[:MAX_TEXT]


def token_estimate(text):
    return sum(1 if ord(c) > 127 else .3 for c in text)


@dataclass
class Segment:
    actor: str
    day: str
    text: str
    first: float
    last: float
    ids: list
    quotes: set = field(default_factory=set)


class Buffer:
    def __init__(self):
        self.pending = deque()
        self.history = deque(maxlen=24)
        self.seen = {}
        self.duplicates = self.dropped = 0
        self.last_actor = None
        self.wake = asyncio.Event()
        self.task = None

    def push(self, actor, message_id, text, quote, now, day):
        previous, self.last_actor = self.last_actor, actor
        text = clean(text)
        if not text or not any(c.isalnum() for c in text):
            return
        while self.seen and (len(self.seen) >= 1024 or now - next(iter(self.seen.values())) >= DUP_SECONDS):
            del self.seen[next(iter(self.seen))]
        signature = (actor, re.sub(r"\s+", "", text).casefold())
        if signature in self.seen:
            self.duplicates += 1
            return
        tail = self.pending[-1] if self.pending else None
        if (tail and previous == actor == tail.actor and tail.day == day
                and now - tail.last <= MERGE_SECONDS and len(tail.ids) < 16
                and len(tail.text) + len(text) < MAX_TEXT):
            tail.text += "\n" + text
            tail.last = now
            tail.ids.append(message_id)
        else:
            if len(self.pending) >= MAX_PENDING:
                self.dropped += 1
                log.warning("Group judge backlog full, skipping segment")
                return
            tail = Segment(actor, day, text, now, now, [message_id])
            self.pending.append(tail)
        if quote:
            tail.quotes.add(quote)
        self.seen[signature] = now
        if self.ready(now):
            self.wake.set()

    def ready(self, now):
        return bool(self.trigger(now))

    def trigger(self, now):
        if not self.pending:
            return None
        if now - self.pending[0].first >= INTERVAL:
            return "timer"
        if len(self.pending) >= MAX_BATCH:
            return "segments"
        if sum(token_estimate(s.text) for s in self.pending) >= MAX_TOKENS:
            return "length"
        return None

    def take(self):
        batch, cases = [], []
        size = 0
        while self.pending and len(batch) < MAX_BATCH and size < MAX_TOKENS:
            item = self.pending.popleft()
            size += token_estimate(item.text)
            prior = [s for s in self.history if item.first - s.last <= CONTEXT_SECONDS]
            linked = [s for s in prior if item.quotes.intersection(s.ids)][-1:]
            recent = [s for s in prior if s not in linked][-5:]
            # Refer only to already received messages, never to following segments.
            context = "\n".join("引用 " + s.text[:100] for s in linked)
            context += "\n" + "\n".join(s.text[:55] for s in recent)
            cases.append((context.strip(), item.text))
            self.history.append(item)
            batch.append(item)
        self.wake.clear()
        return batch, cases


async def _run(store, scope, epoch, key, buffer):
    def allowed():
        with store.db() as db:
            return growth_judge.active(growth._config(db, scope), epoch)

    try:
        while True:
            now = time.monotonic()
            if not buffer.pending:
                # Retain a small context between batches, then release the idle worker.
                if not buffer.history or now - buffer.history[-1].last >= CONTEXT_SECONDS:
                    return
                timeout = CONTEXT_SECONDS - (now - buffer.history[-1].last)
            elif not (trigger := buffer.trigger(now)):
                timeout = INTERVAL - (now - buffer.pending[0].first)
            else:
                if not allowed():
                    return
                batch, cases = buffer.take()
                report = judge_metrics.Batch(
                    trigger, len(batch), wait_ms=round((now - batch[0].first) * 1000),
                    merged=sum(len(item.ids) - 1 for item in batch),
                    duplicates=buffer.duplicates, dropped=buffer.dropped)
                buffer.duplicates = buffer.dropped = 0
                stage = "评判"
                try:
                    scores = await judge_model.evaluate(cases, allowed, batch=report)
                    results = [(s.actor, s.day, points) for s, points in zip(batch, scores)
                               if points is not None]
                    if results:
                        stage = "成绩写入"
                        changed = growth_judge.record(store, scope, epoch, results)
                        report.completed = len(results)
                        report.hits = sum(points > 0 for _, _, points in results)
                        stage = "主页刷新"
                        if changed:
                            from . import growth_profiles
                            for actor in changed:
                                growth_profiles.schedule(store, scope, actor)
                except Exception as exc:
                    report.failure = stage + "异常"
                    log.warning("Group judge batch failed (%s)", type(exc).__name__)
                report.elapsed_ms = round((time.monotonic() - now) * 1000)
                try:
                    judge_metrics.save(store, scope, epoch, report)
                except Exception as exc:
                    log.warning("Group judge metrics unavailable (%s)", type(exc).__name__)
                continue
            buffer.wake.clear()
            try:
                await asyncio.wait_for(buffer.wake.wait(), timeout)
            except asyncio.TimeoutError:
                pass
    finally:
        _workers.pop(key, None)


def observe(store, view, config):
    from .group_commands import command_text, without_mention_prefix

    epoch = config.get("judge_epoch", 0)
    if (not growth_judge.active(config, epoch) or not view.is_group or view.author_is_bot
            or not view.message_id or not view.user_id or view.user_id == view.self_id
            or not (config.get("receive_all") or view.mentioned or view.reply_to_bot)
            or command_text(view.text)):
        return
    scope = scope_for(view)
    key = (str(store.path), scope, epoch)
    buffer = _workers.get(key)
    if buffer is None:
        buffer = Buffer()
    buffer.push(identity_for(view), view.message_id, without_mention_prefix(view.text),
                view.reply_message_id, time.monotonic(), str(growth_policy.day_at()))
    if buffer.pending and buffer.task is None:
        _workers[key] = buffer
        # Keep the sender and conversation context out of this long-lived task.
        buffer.task = contextvars.Context().run(asyncio.create_task, _run(store, scope, epoch, key, buffer))
    elif len(buffer.pending) == 1:
        buffer.wake.set()
