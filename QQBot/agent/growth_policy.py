"""Versioned settings for the group wallet and generation quota."""

import json
import os
import time
from datetime import datetime, timedelta, timezone

from .group_state import Conflict

LOCAL_TIME = timezone(timedelta(hours=8))
DRAW_PRICES = {"常规招募": 1, "几率up招募": 1, "神秘招募": 3, "银河招募": 5}
GLOBAL_KEY = "growth_image_limits"
MAX_VALUE = 100_000


def _env_int(name, default):
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


def defaults():
    return {
        "rewards": {"checkin": 10, "first": 5, "milestones": [[5, 3], [15, 5], [30, 10]]},
        "prices": {"image": _env_int("GROWTH_IMAGE_PRICE", 35), "draw": dict(DRAW_PRICES)},
        "limits": {"member_daily": None, "group_daily": None},
        "global_limits": {"account_daily": _env_int("GROWTH_IMAGE_DAILY_LIMIT", 1),
                          "concurrency": _env_int("GROWTH_IMAGE_CONCURRENCY", 2)},
    }


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS growth_reward_policy (
        scope TEXT NOT NULL, effective_day TEXT NOT NULL, settings TEXT NOT NULL,
        PRIMARY KEY(scope, effective_day)
    );
    CREATE TABLE IF NOT EXISTS growth_quota_offers (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, actor TEXT NOT NULL,
        price INTEGER NOT NULL, expires REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS growth_quota_offer_expiry ON growth_quota_offers(expires);
    CREATE TABLE IF NOT EXISTS growth_web_image_inputs (
        reference TEXT PRIMARY KEY, scope TEXT NOT NULL, actor TEXT NOT NULL,
        owner TEXT NOT NULL, expires REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS growth_web_image_inputs_expiry ON growth_web_image_inputs(expires);
    CREATE INDEX IF NOT EXISTS growth_media_scope_day ON growth_media(scope, day, state, actor);
    """)


def day_at(when=None):
    return datetime.fromtimestamp(time.time() if when is None else when, LOCAL_TIME).date()


def rewards_for(db, scope, day):
    row = db.execute(
        "SELECT settings FROM growth_reward_policy WHERE scope=? AND effective_day<=? ORDER BY effective_day DESC LIMIT 1",
        (scope, str(day)),
    ).fetchone()
    return json.loads(row[0]) if row else defaults()["rewards"]


def group_prices(config):
    return config.get("growth_prices", defaults()["prices"])


def group_limits(config):
    return config.get("growth_image_limits", defaults()["limits"])


def global_limits(db):
    row = db.execute("SELECT value FROM meta WHERE key=?", (GLOBAL_KEY,)).fetchone()
    return json.loads(row[0]) if row else {"revision": 0, "values": defaults()["global_limits"]}


def _object(value, keys, label):
    if not isinstance(value, dict) or value.keys() != set(keys):
        raise ValueError(f"{label}字段不完整或含未知字段")
    return value


def _amount(value, label, *, minimum=0, nullable=False):
    if value is None and nullable:
        return None
    if type(value) is not int or not minimum <= value <= MAX_VALUE:
        raise ValueError(f"{label}须为 {minimum} 至 {MAX_VALUE} 的整数")
    return value


def _validated_rewards(data):
    data = _object(data, ("checkin", "first", "milestones"), "奖励")
    milestones = data["milestones"]
    if not isinstance(milestones, list) or len(milestones) > 32:
        raise ValueError("互动里程碑最多 32 项")
    previous = 1
    for row in milestones:
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError("里程碑需要互动次数和群币奖励")
        threshold, reward = row
        _amount(threshold, "互动次数", minimum=2)
        _amount(reward, "里程碑奖励")
        if threshold <= previous:
            raise ValueError("互动次数必须依次递增且大于 1")
        previous = threshold
    _amount(data["checkin"], "签到奖励")
    _amount(data["first"], "首次互动奖励")
    return data


def _validated_prices(data):
    data = _object(data, ("image", "draw"), "定价")
    _amount(data["image"], "生图配额价格", minimum=1)
    for key, price in _object(data["draw"], DRAW_PRICES, "卡池价格").items():
        _amount(price, key, minimum=1)
    return data


def group_snapshot(store, scope, *, when=None):
    day = str(day_at(when))
    with store.db() as db:
        db.execute("BEGIN")
        row = db.execute("SELECT config,config_revision FROM groups WHERE scope=?", (scope,)).fetchone()
        if row is None:
            raise KeyError(scope)
        config = json.loads(row["config"])
        scheduled = db.execute(
            "SELECT effective_day,settings FROM growth_reward_policy WHERE scope=? AND effective_day>? "
            "ORDER BY effective_day LIMIT 1", (scope, day),
        ).fetchone()
        active = rewards_for(db, scope, day)
        global_values = global_limits(db)["values"]
        used = db.execute(
            "SELECT COUNT(*) FROM growth_media WHERE scope=? AND day=? AND state IN ('running','ready')",
            (scope, day),
        ).fetchone()[0]
    limits = group_limits(config)
    account_cap = global_values["account_daily"]
    effective_cap = min(cap for cap in (account_cap, limits["member_daily"], limits["group_daily"]) if cap is not None)
    return {
        "revision": row["config_revision"], "day": day, "rewards": active,
        "daily_reward_max": active["checkin"] + active["first"] + sum(reward for _, reward in active["milestones"]),
        "scheduled": {"day": scheduled[0], "rewards": json.loads(scheduled[1])} if scheduled else None,
        "prices": group_prices(config), "limits": limits, "global_limits": global_values,
        "effective_member_daily": effective_cap,
        "used_today": used, "defaults": defaults(),
    }


def set_group(store, scope, patch, revision, *, when=None):
    if not isinstance(patch, dict) or not patch or set(patch) - {"rewards", "prices", "limits"}:
        raise ValueError("群币与生图配置字段无效")
    if "rewards" in patch:
        _validated_rewards(patch["rewards"])
    if "prices" in patch:
        _validated_prices(patch["prices"])
    if "limits" in patch:
        data = _object(patch["limits"], ("member_daily", "group_daily"), "生图限额")
        for key, value in data.items():
            _amount(value, "生图限额", nullable=True)

    def apply(db, config, _memory, _row):
        today = day_at(when)
        tomorrow = str(today + timedelta(days=1))
        if "rewards" in patch:
            rewards = patch["rewards"]
            if rewards == rewards_for(db, scope, today):
                db.execute("DELETE FROM growth_reward_policy WHERE scope=? AND effective_day=?", (scope, tomorrow))
            else:
                db.execute(
                    "INSERT INTO growth_reward_policy VALUES (?,?,?) ON CONFLICT(scope,effective_day) "
                    "DO UPDATE SET settings=excluded.settings",
                    (scope, tomorrow, json.dumps(rewards)),
                )
        if "prices" in patch:
            config["growth_prices"] = patch["prices"]
        if "limits" in patch:
            config["growth_image_limits"] = patch["limits"]

    store.update_state(scope, apply, expected=revision, invalidate=False)
    return group_snapshot(store, scope, when=when)


def set_global(store, data, revision):
    data = _object(data, ("account_daily", "concurrency"), "全局生图限额")
    for key, value in data.items():
        _amount(value, "全局生图限额")
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        current = global_limits(db)
        if current["revision"] != revision:
            raise Conflict(current["revision"])
        result = {"revision": revision + 1, "values": data}
        db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (GLOBAL_KEY, json.dumps(result)))
    return result


def usage(db, config, scope, actor, owner, day):
    """Remaining daily slots and the current queue cap; reservations count as use."""
    limits = group_limits(config)
    global_values = global_limits(db)["values"]
    active = "state IN ('running','ready')"
    account = db.execute(
        f"SELECT COUNT(*) FROM growth_media WHERE owner=? AND day=? AND {active}",
        (owner, day),
    ).fetchone()[0]
    remaining = {"跨群账号": max(0, global_values["account_daily"] - account)}
    if limits["member_daily"] is not None:
        member = db.execute(
            f"SELECT COUNT(*) FROM growth_media WHERE scope=? AND actor=? AND day=? AND {active}",
            (scope, actor, day),
        ).fetchone()[0]
        remaining["本群成员"] = max(0, limits["member_daily"] - member)
    if limits["group_daily"] is not None:
        group = db.execute(
            f"SELECT COUNT(*) FROM growth_media WHERE scope=? AND day=? AND {active}", (scope, day),
        ).fetchone()[0]
        remaining["本群"] = max(0, limits["group_daily"] - group)
    return remaining, global_values["concurrency"]
