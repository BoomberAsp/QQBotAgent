"""Owner-scoped business receipts for group growth, separate from QQ delivery."""
import asyncio
import json
import logging
import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .group_state import identity_for, scope_for
from .outbound import SendFailed

log = logging.getLogger(__name__)

OPERATIONS = {
    "群签到": "checkin",
    "抽卡": "draw",
    "发布主页": "profile",
    "兑换配额": "quota",
    "生图": "image",
}
LABELS = {code: label for label, code in OPERATIONS.items()}
BUSINESS = {
    "waiting": "等待本人确认",
    "running": "处理中",
    "completed": "已完成",
    "already_claimed": "今日已领取",
    "rejected": "未执行",
    "failed": "执行失败",
    "superseded": "已被新预览替换",
    "cancelled": "已取消",
}
DELIVERY = {
    "not_sent": "尚未确认发送",
    "failed": "发送失败或被丢弃",
    "uncertain": "送达情况未确认",
    "sent": "QQ 接口已确认发送",
}
DELIVERY_SCORE = {key: index for index, key in enumerate(DELIVERY)}
GROUP_TIME = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class Handle:
    ref: str
    phase: str


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS growth_receipts (
        ref TEXT PRIMARY KEY, scope TEXT NOT NULL, actor TEXT NOT NULL,
        operation TEXT NOT NULL, origin TEXT NOT NULL, status TEXT NOT NULL,
        detail TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
        deadline REAL,
        reply_delivery TEXT NOT NULL DEFAULT 'not_sent',
        image_delivery TEXT NOT NULL DEFAULT 'not_sent',
        UNIQUE(scope, actor, operation, origin)
    );
    CREATE INDEX IF NOT EXISTS growth_receipts_recent ON growth_receipts(scope, actor, updated DESC);
    """)


def find(db, scope, actor, operation, origin):
    row = db.execute("""SELECT ref,status FROM growth_receipts
                        WHERE scope=? AND actor=? AND operation=? AND origin=?""",
                     (scope, actor, operation, origin)).fetchone()
    return Handle(row["ref"], row["status"]) if row else None


def record(db, scope, actor, operation, origin, status, detail, *, deadline=None, when=None):
    """Insert/update the receipt in the caller's business transaction."""
    now = time.time() if when is None else when
    db.execute("""INSERT INTO growth_receipts
                  (ref,scope,actor,operation,origin,status,detail,created,updated,deadline)
                  VALUES (?,?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(scope,actor,operation,origin) DO UPDATE SET
                    status=excluded.status,detail=excluded.detail,deadline=excluded.deadline,
                    updated=excluded.updated,reply_delivery='not_sent',image_delivery='not_sent'
                  WHERE growth_receipts.status<>excluded.status""",
               (secrets.token_hex(8), scope, actor, operation, origin, status,
                json.dumps(detail, ensure_ascii=False), now, now, deadline))
    return find(db, scope, actor, operation, origin)


def get_handle(store, scope, actor, operation, origin):
    with store.db() as db:
        return find(db, scope, actor, operation, origin)


def delivered(store, handle, outcome, *, image=False):
    if handle is None:
        return
    field = "image_delivery" if image else "reply_delivery"
    if outcome == "sent":
        status = "sent"
    elif outcome in ("failed", "dropped", "expired", "skipped"):
        status = "failed" if outcome != "skipped" else "not_sent"
    else:
        status = "uncertain"
    try:
        with store.db() as db:
            weaker = tuple(value for value, score in DELIVERY_SCORE.items() if score < DELIVERY_SCORE[status])
            if weaker:
                placeholders = ",".join("?" for _ in weaker)
                db.execute(f"""UPDATE growth_receipts SET {field}=?
                               WHERE ref=? AND status=? AND {field} IN ({placeholders})""",
                           (status, handle.ref, handle.phase, *weaker))
    except (OSError, sqlite3.Error):
        log.warning("Could not record growth receipt delivery", exc_info=True)


async def send(store, handle, reply, sender):
    try:
        outcome = await reply.send(sender)
    except SendFailed:
        outcome = "failed"
    except asyncio.CancelledError:
        delivered(store, handle, "uncertain")
        raise
    except Exception as exc:
        log.warning("Could not confirm growth receipt delivery (%s)", type(exc).__name__)
        outcome = "uncertain"
    delivered(store, handle, outcome)
    return outcome


def _reason(error):
    # Translate known validation failures, never archive arguments or reply text.
    for needle, summary in (
        ("余额不足", "群币余额不足"),
        ("关闭抽卡", "本群已关闭抽卡"),
        ("开启群币", "本群尚未开启群币"),
        ("关闭生图", "本群已关闭生图"),
        ("配额", "可用配额不足或未通过配额校验"),
        ("过期", "确认已过期或当前成员无权使用"),
        ("不属于", "确认已过期或当前成员无权使用"),
        ("卡池", "卡池或 UP 角色校验未通过"),
        ("队列已满", "生图队列已满"),
        ("服务当前未配置", "生图服务当前不可用"),
    ):
        if needle in str(error):
            return summary
    return "请求未通过检查"


def record_rejection(store, view, operation, error):
    scope, actor = scope_for(view), identity_for(view)
    with store.db() as db:
        return record(db, scope, actor, operation, "rejected:" + view.message_id, "rejected",
                      {"原因": _reason(error)})


async def reject(store, view, operation, reply, sender, error):
    return await send(store, record_rejection(store, view, operation, error), reply, sender)


def query(store, scope, actor, operation="", ref=""):
    if operation == "签到":
        operation = "群签到"
    if operation and operation not in OPERATIONS:
        raise ValueError("操作可选群签到、抽卡、发布主页、兑换配额或生图")
    where = ["scope=?", "actor=?"]
    args = [scope, actor]
    if operation:
        where.append("operation=?")
        args.append(OPERATIONS[operation])
    if ref:
        where.append("ref=?")
        args.append(ref)
    with store.db() as db:
        rows = db.execute(
            "SELECT * FROM growth_receipts WHERE " + " AND ".join(where)
            + " ORDER BY updated DESC,rowid DESC LIMIT ?", (*args, 1 if ref else 3),
        ).fetchall()
    now = time.time()
    result = []
    for row in rows:
        detail = json.loads(row["detail"])
        state = BUSINESS[row["status"]]
        if row["deadline"] is not None and row["deadline"] <= now:
            if row["status"] == "waiting":
                state = "确认已过期"
                if "预览" in detail:
                    detail["预览"] = "已过期"
            elif row["status"] == "completed" and row["operation"] == "image":
                detail["预览"] = "已过期"
            elif row["status"] == "running":
                state = "等待系统核实最终状态"
        item = {
            "回执引用": row["ref"], "操作": LABELS[row["operation"]],
            "业务状态": state, "业务摘要": detail,
            "回执投递": DELIVERY[row["reply_delivery"]],
            "北京时间": datetime.fromtimestamp(row["updated"], GROUP_TIME).strftime("%Y-%m-%d %H:%M:%S"),
        }
        if row["operation"] == "image" and row["status"] == "completed":
            item["图片投递"] = DELIVERY[row["image_delivery"]]
        result.append(item)
    return result


def lookup_tool(operation="", ref=""):
    from .group_runtime import current_group_run, get_store

    run = current_group_run.get()
    if not run or run.autonomous or not run.valid():
        return "请在原群 @ 机器人或引用回复，查询本人发起的操作。"
    from . import group_growth as growth
    view = run.growth_view
    store, scope, actor = get_store(), scope_for(view), identity_for(view)
    try:
        result = query(store, scope, actor, operation, ref)
    except ValueError as exc:
        return str(exc)
    if not result:
        return "没有找到本群中你发起的匹配回执，当前无法核实执行结果。"
    # Keep delivery and business status available without disclosing hidden rewards.
    with store.db() as db:
        db.execute("BEGIN")
        flags = growth._config(db, scope).get("features", {})
        member = db.execute("SELECT stat_visibility FROM growth_members WHERE scope=? AND actor=?",
                            (scope, actor)).fetchone()
        prefs = growth.visibility(member) if member else {}
    wallet = flags.get("wallet") and prefs.get("wallet")
    exp = flags.get("bond") and prefs.get("exp")
    for entry in result:
        entry["业务摘要"] = {key: value for key, value in entry["业务摘要"].items()
                             if (wallet or "群币" not in key) and (exp or "好感经验" not in key)}
    return json.dumps(result, ensure_ascii=False)

