"""Group-only MCP boundary. Resolve targets and enforce consent in the Host."""
import asyncio
import json

from services import growth as worker
from services.bridge import current_call
from . import group_growth as growth, growth_judge as judge, growth_profiles as profiles
from .group_state import identity_for, scope_for

MEMBER = "group_growth_stats"
BOARD = "group_growth_leaderboard"
PRIVATE = "此项未公开，智能体无权查询。仅本人可自行发送 {command}，结果将在群内回复。"
COMMANDS = {"群币": "/群币", "好感": "/群好感", "淫乱度": "/我的淫乱度"}
FIELDS = {"余额": "wallet", "累计": "wallet", "好感": "exp", "收藏": "draws", "好运": "draws"}
FEATURES = {"群币": "wallet", "余额": "wallet", "累计": "wallet", "好感": "bond",
            "收藏": "gacha", "好运": "gacha", "淫乱": "judge", "淫乱度": "judge"}


def _label(name):
    return " ".join((name or "").split())[:80] or "群成员"


def _target(db, scope, view, nickname):
    ids = list(dict.fromkeys(str(i) for i in view.mentioned_ids if i and str(i) != str(view.self_id)))
    if len(ids) > 1:
        return "存在多个目标，请只 @ 一位群成员。"
    if nickname and not ids:
        rows = db.execute("SELECT actor FROM growth_members WHERE scope=? AND name=? LIMIT 2",
                          (scope, nickname)).fetchall()
        if len(rows) != 1:
            return "昵称重名或未找到，请只 @ 一位群成员后重试。"
        actor = rows[0][0]
    else:
        actor = profiles._actor(view, ids[0]) if ids else identity_for(view)
    return db.execute("""SELECT actor,name,stat_visibility FROM growth_members
                         WHERE scope=? AND actor=?""", (scope, actor)).fetchone()


def _member(db, scope, view, persona, metric, nickname, period):
    row = _target(db, scope, view, nickname)
    if isinstance(row, str):
        return row
    if row is None:
        return "这位成员还没有本群主页。"
    actor, visible = row["actor"], growth.visibility(row)
    values = {}
    if metric == "群币" and visible["wallet"]:
        coins = db.execute("SELECT balance,earned FROM growth_members WHERE scope=? AND actor=?",
                           (scope, actor)).fetchone()
        values.update(dict(coins))
    elif metric == "好感" and (visible["exp"] or visible["level"]):
        level, _, exp, _ = growth._relationship(db, scope, actor, persona)
        if visible["level"]:
            values["level"] = level
        if visible["exp"]:
            values["exp"] = exp
    elif metric == "淫乱度" and visible["judge"]:
        values["judge"] = round(judge.personal(db, scope, actor, period).score, 1)
    if not values:
        return PRIVATE.format(command=COMMANDS[metric])
    return dict(nickname=_label(row["name"]), period=period, values=values)


def _board(db, scope, persona, category, page, period):
    if category == "淫乱":
        rows = [(name, round(stats.score, 1)) for _, name, _, stats in
                judge.leaderboard(db, scope, period, public_only=True)]
    else:
        result = profiles.score_rows(db, scope, category, persona, public_field=FIELDS[category])
        rows = [(member["name"], round(score, 1)) for _, member, score, _ in result]
    start = (page - 1) * worker.PAGE_SIZE
    end = start + worker.PAGE_SIZE
    return dict(category=category, period=period, page=page, more=len(rows) > end,
                entries=[dict(nickname=_label(name), score=score) for name, score in rows[start:end]])


def _read(store, view, name, metric, nickname, page, period):
    scope = scope_for(view)
    with store.db() as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        config = growth._config(db, scope)
        flags = config.get("features", {})
        feature = FEATURES[metric]
        enabled = (flags.get("wallet") and flags.get("gacha", True)
                   if feature == "gacha" else flags.get(feature))
        if config.get("status", "active") != "active" or not enabled:
            return "本群未开启对应的养成功能。"
        persona = config.get("persona", "assistant")
        if name == MEMBER:
            return _member(db, scope, view, persona, metric, nickname, period)
        return _board(db, scope, persona, metric, page, period)


async def _query(name, metric, nickname, page, period):
    from .group_runtime import current_group_run, get_store

    run = current_group_run.get()
    view = getattr(run, "growth_view", None)
    if (not view or not view.is_group or not view.group_id or not view.user_id or not view.self_id
            or run.scope != scope_for(view) or name not in run.tools or not run.valid()):
        return "[Error] 仅限有效的原群会话查询。"
    if metric in ("淫乱", "淫乱度"):
        period = period or "本周"
        if period not in judge.PERIODS:
            return "[Error] 统计周期无效。"
    elif period:
        return "[Error] 只有淫乱度支持指定统计周期。"
    store = get_store()
    args = store, view, name, metric, nickname, page, period
    payload = await asyncio.to_thread(_read, *args)
    if isinstance(payload, str):
        return payload
    if not run.valid():
        return "[Error] 当前会话已失效。"
    rpc = current_call.get()
    if rpc is None:
        result = await worker.execute(name, payload)
    else:
        result = await rpc(**payload)
        # Consent can change in the editor without invalidating a group turn.
        # Compare only the released page. Never cache previous visibility decisions.
        if payload != await asyncio.to_thread(_read, *args):
            return "公开信息已变更，本次结果已丢弃。"
    if not run.valid():
        return "[Error] 当前会话已失效。"
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


async def member_stats(metric, nickname="", period=""):
    if (not isinstance(metric, str) or metric not in COMMANDS or not isinstance(period, str)
            or not isinstance(nickname, str) or len(nickname) > 80):
        return "[Error] 成员查询参数无效。"
    return await _query(MEMBER, metric, nickname.strip(), 1, period)


async def leaderboard(category, page=1, period=""):
    if (not isinstance(category, str) or category not in (*FIELDS, "淫乱") or not isinstance(period, str)
            or type(page) is not int or not 1 <= page <= 9999):
        return "[Error] 榜单查询参数无效。"
    return await _query(BOARD, category, "", page, period)
