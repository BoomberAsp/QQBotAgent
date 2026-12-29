"""Transactional QQ group growth data. Network calls and rendering use committed state."""
import json
import secrets
import time
from contextvars import ContextVar

from . import growth_policy, growth_receipts as receipts
from .group_state import identity_for, scope_for

current_award = ContextVar("group_growth_award", default="")


def take_notice():
    text = current_award.get()
    current_award.set("")
    return text


LOCAL_TIME = growth_policy.LOCAL_TIME
PRICES = growth_policy.DRAW_PRICES
LEVELS = ((0, "初识"), (30, "相识"), (80, "熟悉"), (180, "默契"))
BADGES = {
    "checkin": ("初次报到", "首次群签到"),
    "earned": ("星币入袋", "本群累计获得 50 币"),
    "rare": ("初见稀客", "首次在本群抽到高稀有度角色或羁绊"),
    "art": ("私藏画作", "首次保存从本群发起的图生图作品"),
}


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS growth_members (
        scope TEXT, actor TEXT, name TEXT DEFAULT '', avatar TEXT DEFAULT '',
        balance INTEGER NOT NULL DEFAULT 0 CHECK(balance >= 0),
        earned INTEGER NOT NULL DEFAULT 0,
        badges_layout TEXT NOT NULL DEFAULT '[]', art_layout TEXT NOT NULL DEFAULT '[]',
        profile_version INTEGER NOT NULL DEFAULT 0,
        layout_version INTEGER NOT NULL DEFAULT 0,
        profile_cache_min INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(scope, actor)
    );
    CREATE INDEX IF NOT EXISTS growth_member_names ON growth_members(scope, name);
    CREATE TABLE IF NOT EXISTS growth_events (
        scope TEXT, event TEXT, kind TEXT, PRIMARY KEY(scope, event, kind)
    );
    CREATE TABLE IF NOT EXISTS growth_days (
        scope TEXT, actor TEXT, day TEXT, turns INTEGER NOT NULL DEFAULT 0,
        xp_turns INTEGER NOT NULL DEFAULT 0, coin_checkin INTEGER NOT NULL DEFAULT 0,
        xp_checkin INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(scope, actor, day)
    );
    CREATE TABLE IF NOT EXISTS growth_judge_days (
        scope TEXT, actor TEXT, day TEXT, samples INTEGER NOT NULL,
        hits INTEGER NOT NULL, points REAL NOT NULL, PRIMARY KEY(scope, actor, day)
    );
    CREATE INDEX IF NOT EXISTS growth_judge_day ON growth_judge_days(day);
    CREATE TABLE IF NOT EXISTS growth_judge_batches (
        id INTEGER PRIMARY KEY, scope TEXT NOT NULL, finished REAL NOT NULL, metrics TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS judge_batches_group ON growth_judge_batches(scope,finished);
    CREATE INDEX IF NOT EXISTS judge_batches_expiry ON growth_judge_batches(finished);
    CREATE TABLE IF NOT EXISTS growth_bonds (
        scope TEXT, actor TEXT, persona TEXT, exp INTEGER NOT NULL,
        PRIMARY KEY(scope, actor, persona)
    );
    CREATE TABLE IF NOT EXISTS growth_ledger (
        scope TEXT, actor TEXT, event TEXT, kind TEXT, amount INTEGER, created REAL,
        PRIMARY KEY(scope, actor, event, kind)
    );
    CREATE TABLE IF NOT EXISTS growth_badges (
        scope TEXT, actor TEXT, badge TEXT, created REAL, event TEXT,
        PRIMARY KEY(scope, actor, badge)
    );
    CREATE TABLE IF NOT EXISTS growth_draws (
        scope TEXT, actor TEXT, order_id TEXT, owner TEXT, pool TEXT, up TEXT,
        cost INTEGER, version TEXT, chance REAL, result TEXT, created REAL,
        PRIMARY KEY(scope, order_id)
    );
    CREATE INDEX IF NOT EXISTS growth_draws_actor ON growth_draws(scope, actor, created);
    CREATE TABLE IF NOT EXISTS growth_draw_offers (
        token TEXT PRIMARY KEY, scope TEXT, actor TEXT, pool TEXT, up TEXT,
        count INTEGER, cost INTEGER, version TEXT, expires REAL
    );
    CREATE TABLE IF NOT EXISTS growth_choices (
        token TEXT PRIMARY KEY, scope TEXT, actor TEXT, target TEXT, expires REAL
    );
    CREATE TABLE IF NOT EXISTS growth_edits (
        scope TEXT, actor TEXT, token TEXT, badges TEXT, art TEXT, expires REAL,
        layout_version INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(scope, actor)
    );
    CREATE TABLE IF NOT EXISTS growth_editor_links (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, actor TEXT NOT NULL, owner TEXT NOT NULL,
        identity_revision INTEGER NOT NULL, expires REAL NOT NULL, claimed INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS growth_editor_sessions (
        token TEXT PRIMARY KEY, link TEXT NOT NULL, code TEXT UNIQUE,
        approved INTEGER NOT NULL DEFAULT 0, expires REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS growth_editor_sessions_link ON growth_editor_sessions(link, expires);
    CREATE TABLE IF NOT EXISTS growth_editor_drafts (
        scope TEXT NOT NULL, actor TEXT NOT NULL, token TEXT NOT NULL,
        layout_version INTEGER NOT NULL, draft TEXT NOT NULL, owner TEXT NOT NULL,
        PRIMARY KEY(scope, actor)
    );
    CREATE TABLE IF NOT EXISTS growth_editor_uploads (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, actor TEXT NOT NULL, owner TEXT NOT NULL,
        item TEXT NOT NULL, name TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '', created REAL NOT NULL, reviewed REAL
    );
    CREATE INDEX IF NOT EXISTS growth_editor_uploads_scope ON growth_editor_uploads(scope, actor, created);
    CREATE TABLE IF NOT EXISTS growth_quota (
        scope TEXT, actor TEXT, resource TEXT NOT NULL CHECK(resource IN ('image','video')),
        balance INTEGER NOT NULL DEFAULT 0 CHECK(balance >= 0),
        PRIMARY KEY(scope, actor, resource)
    );
    CREATE TABLE IF NOT EXISTS growth_media_offers (
        id TEXT PRIMARY KEY, scope TEXT, actor TEXT, item TEXT, slot INTEGER,
        prompt TEXT, expires REAL, reference TEXT NOT NULL DEFAULT '',
        size TEXT NOT NULL DEFAULT '1024*1536'
    );
    CREATE TABLE IF NOT EXISTS growth_media (
        id TEXT PRIMARY KEY, scope TEXT, actor TEXT, owner TEXT, day TEXT,
        state TEXT, path TEXT NOT NULL DEFAULT '', item TEXT NOT NULL DEFAULT '',
        created REAL NOT NULL, size TEXT NOT NULL DEFAULT '1024*1536'
    );
    CREATE INDEX IF NOT EXISTS growth_media_owner_day ON growth_media(owner, day, state);
    CREATE INDEX IF NOT EXISTS growth_media_time ON growth_media(created DESC, id);
    CREATE TABLE IF NOT EXISTS growth_image_log (
        id TEXT PRIMARY KEY, created REAL NOT NULL, channel TEXT NOT NULL, kind TEXT NOT NULL,
        model TEXT, prompt TEXT, negative TEXT, thumbnail BLOB, http_status INTEGER, failure TEXT
    );
    CREATE INDEX IF NOT EXISTS growth_image_log_expiry ON growth_image_log(created);
    """)
    receipts.init(db)
    growth_policy.init(db)
    db.execute("BEGIN IMMEDIATE")
    members = {row[1] for row in db.execute("PRAGMA table_info(growth_members)")}
    if "judge_listed" not in members:
        db.execute("ALTER TABLE growth_members ADD COLUMN judge_listed INTEGER NOT NULL DEFAULT 1")
    if "stat_visibility" not in members:
        db.execute("ALTER TABLE growth_members ADD COLUMN stat_visibility TEXT NOT NULL DEFAULT '{}'")
    if "layout_version" not in members:
        db.execute("ALTER TABLE growth_members ADD COLUMN layout_version INTEGER NOT NULL DEFAULT 0")
    if "profile_cache_min" not in members:
        db.execute("ALTER TABLE growth_members ADD COLUMN profile_cache_min INTEGER NOT NULL DEFAULT 0")
    if "layout_version" not in {row[1] for row in db.execute("PRAGMA table_info(growth_edits)")}:
        db.execute("ALTER TABLE growth_edits ADD COLUMN layout_version INTEGER NOT NULL DEFAULT 0")
    if "reference" not in {row[1] for row in db.execute("PRAGMA table_info(growth_media_offers)")}:
        db.execute("ALTER TABLE growth_media_offers ADD COLUMN reference TEXT NOT NULL DEFAULT ''")
    if "brief" not in {row[1] for row in db.execute("PRAGMA table_info(growth_media_offers)")}:
        db.execute("ALTER TABLE growth_media_offers ADD COLUMN brief TEXT NOT NULL DEFAULT ''")
    for table in ("growth_media_offers", "growth_media"):
        if "size" not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN size TEXT NOT NULL DEFAULT '1024*1536'")
    db.commit()


def _config(db, scope):
    row = db.execute("SELECT config FROM groups WHERE scope=?", (scope,)).fetchone()
    if not row:
        raise ValueError("群设置不可用")
    return json.loads(row[0])


def _member(db, scope, actor):
    # Databases created under opt-in still have a column default of 0.
    db.execute("INSERT OR IGNORE INTO growth_members(scope,actor,judge_listed) VALUES (?,?,1)", (scope, actor))
    return db.execute("SELECT * FROM growth_members WHERE scope=? AND actor=?", (scope, actor)).fetchone()


def touch(db, scope, actor):
    db.execute("UPDATE growth_members SET profile_version=profile_version+1 WHERE scope=? AND actor=?",
               (scope, actor))


def observe_member(db, scope, actor, name="", avatar=""):
    old = _member(db, scope, actor)
    name = " ".join(name.split())[:40] or old["name"]
    avatar = avatar[:2048] or old["avatar"]
    if (name, avatar) != (old["name"], old["avatar"]):
        db.execute("UPDATE growth_members SET name=?,avatar=? WHERE scope=? AND actor=?",
                   (name, avatar, scope, actor))
        touch(db, scope, actor)


def _badge(db, scope, actor, badge, when, event):
    unlocked = db.execute("INSERT OR IGNORE INTO growth_badges VALUES (?,?,?,?,?)",
                          (scope, actor, badge, when, event)).rowcount
    if unlocked:
        touch(db, scope, actor)
    return bool(unlocked)


def _wallet(db, scope, actor, event, kind, amount, when):
    earned = amount if amount > 0 else 0
    db.execute("INSERT INTO growth_ledger VALUES (?,?,?,?,?,?)",
               (scope, actor, event, kind, amount, when))
    db.execute("UPDATE growth_members SET balance=balance+?,earned=earned+? WHERE scope=? AND actor=?",
               (amount, earned, scope, actor))
    touch(db, scope, actor)
    balance = _member(db, scope, actor)
    if earned and balance["earned"] >= 50:
        _badge(db, scope, actor, "earned", when, event)


def qualifies(view, mode):
    explicit = view.explicit_mention
    if explicit is None:
        explicit = view.mentioned and not view.reply_to_bot
    reply = view.reply_to_bot or bool(view.reply_message_id and view.reply_author_id == view.self_id)
    return bool(explicit or mode == "natural" and reply)


def reward(store, view, kind, *, when=None):
    """Return this event's award. Validate settings and write each award exactly once."""
    scope, actor = scope_for(view), identity_for(view)
    when = time.time() if when is None else when
    day = str(growth_policy.day_at(when))
    if kind not in {"interaction", "checkin"}:
        raise ValueError("未知养成事件")
    if not view.message_id or view.author_is_bot or view.user_id == view.self_id:
        return {}
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        config = _config(db, scope)
        feature = config.get("features", {})
        if config.get("status", "active") != "active" or not any(feature.get(k) for k in ("wallet", "bond")):
            if kind == "checkin" and not receipts.find(db, scope, actor, kind, view.message_id):
                receipts.record(db, scope, actor, kind, view.message_id, "rejected",
                                {"原因": "本群签到暂未启用"}, when=when)
            return {}
        if kind == "interaction" and not qualifies(view, config.get("mode", "mention")):
            return {}
        observe_member(db, scope, actor, view.sender_name, view.sender_avatar)
        if not db.execute("INSERT OR IGNORE INTO growth_events VALUES (?,?,?)",
                          (scope, view.message_id, kind)).rowcount:
            return {"duplicate": True}
        where = (scope, actor, day)
        db.execute("INSERT OR IGNORE INTO growth_days(scope,actor,day) VALUES (?,?,?)", where)
        row = db.execute("SELECT * FROM growth_days WHERE scope=? AND actor=? AND day=?", where).fetchone()
        turns, xp_turns = row["turns"], row["xp_turns"]
        coin_checkin, xp_checkin = row["coin_checkin"], row["xp_checkin"]
        coins, exp = 0, 0
        rewards = growth_policy.rewards_for(db, scope, day)
        if kind == "checkin":
            if not feature.get("bond") and not (feature.get("wallet") and rewards["checkin"]):
                receipts.record(db, scope, actor, kind, view.message_id, "rejected",
                                {"原因": "本群签到奖励暂未启用"}, when=when)
                return {}
            if feature.get("wallet") and not coin_checkin:
                coins, coin_checkin = rewards["checkin"], 1
            if feature.get("bond") and not xp_checkin:
                exp, xp_checkin = 5, 1
            if coins or exp:
                _badge(db, scope, actor, "checkin", when, view.message_id)
        else:
            turn_rewards = {1: rewards["first"], **dict(rewards["milestones"])}
            if feature.get("wallet") and turns < max(turn_rewards):
                turns += 1
                coins = turn_rewards.get(turns, 0)
            if feature.get("bond") and xp_turns < 3:
                xp_turns += 1
                exp = 3
        db.execute("""UPDATE growth_days SET turns=?,xp_turns=?,coin_checkin=?,xp_checkin=?
                      WHERE scope=? AND actor=? AND day=?""",
                   (turns, xp_turns, coin_checkin, xp_checkin, *where))
        if coins:
            _wallet(db, scope, actor, view.message_id, kind, coins, when)
        level_up = ""
        if exp:
            persona_key = (scope, actor, config.get("persona", "assistant"))
            points = db.execute("""INSERT INTO growth_bonds VALUES (?,?,?,?)
                          ON CONFLICT(scope,actor,persona) DO UPDATE SET exp=exp+excluded.exp RETURNING exp""",
                                (*persona_key, exp)).fetchone()[0]
            visible = visibility(_member(db, scope, actor))
            if visible["exp"] or visible["level"]:
                touch(db, scope, actor)
            level_up = next((title for threshold, title in reversed(LEVELS)
                             if points - exp < threshold <= points), "")
        if kind == "checkin":
            status = "completed" if coins or exp else "already_claimed"
            receipts.record(db, scope, actor, kind, view.message_id, status,
                            {"本次获得群币": coins, "本次好感经验": exp}, when=when)
        member = _member(db, scope, actor)
        return {"coins": coins, "exp": exp, "balance": member["balance"], "turns": turns, "level_up": level_up}


STAT_NAMES = {"judge": "淫乱度", "exp": "好感经验", "level": "好感等级"}


# The wallet already appears on legacy walls. Draw statistics have no wall slot.
PRIVACY_NAMES = {**STAT_NAMES, "wallet": "群币", "draws": "抽卡榜"}


def visibility(member):
    try:
        saved = json.loads(member["stat_visibility"])
    except (TypeError, ValueError):
        saved = None
    if not isinstance(saved, dict):
        return dict.fromkeys(PRIVACY_NAMES, False)
    return {key: saved.get(key, key == "wallet") is True for key in PRIVACY_NAMES}


def visible_level(store, scope, actor, persona):
    with store.db() as db:
        db.execute("BEGIN")
        row = db.execute("SELECT stat_visibility FROM growth_members WHERE scope=? AND actor=?",
                         (scope, actor)).fetchone()
        if row and visibility(row)["level"]:
            return _relationship(db, scope, actor, persona)[0]
    return None


def update_visibility(db, scope, actor, changes):
    if (not isinstance(changes, dict) or not changes or changes.keys() - PRIVACY_NAMES.keys()
            or any(type(v) is not bool for v in changes.values())):
        raise ValueError("请指定要显示或隐藏的主页指标。")
    previous = visibility(_member(db, scope, actor))
    updated = {**previous, **changes}
    if updated != previous:
        db.execute("""UPDATE growth_members SET stat_visibility=?, profile_version=profile_version+1,
                      profile_cache_min=profile_version+1 WHERE scope=? AND actor=?""",
                   (json.dumps(updated), scope, actor))
    return updated


def _stat_labels(db, scope, actor, prefs):
    labels = dict.fromkeys(STAT_NAMES, "--")
    if any(prefs[key] for key in STAT_NAMES):
        config = _config(db, scope)
        flags = config.get("features", {})
        if flags.get("bond") and (prefs["exp"] or prefs["level"]):
            level, _, exp, _ = _relationship(db, scope, actor, config.get("persona", "assistant"))
            if prefs["exp"]:
                labels["exp"] = str(exp)
            if prefs["level"]:
                labels["level"] = str(level)
        if flags.get("judge") and prefs["judge"]:
            from .growth_judge import personal
            labels["judge"] = f"{personal(db, scope, actor).score:.1f}"
    return {key: ("本周" if key == "judge" else "") + name + " " + labels[key]
            for key, name in STAT_NAMES.items()}


def profile(store, scope, actor):
    with store.db() as db:
        db.execute("BEGIN")
        row = db.execute("SELECT * FROM growth_members WHERE scope=? AND actor=?", (scope, actor)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["visibility"] = visibility(row)
        visible = data["visibility"]["wallet"] and _config(db, scope).get("features", {}).get("wallet")
        data["wallet_label"] = str(data["balance"]) if visible else "--"
        data["stat_labels"] = _stat_labels(db, scope, actor, data["visibility"])
        data["art_layout"] = json.loads(data["art_layout"])
        data["badges_layout"] = json.loads(data["badges_layout"])
        data["badges"] = {
            r["badge"]: r["created"] for r in db.execute(
                "SELECT badge,created FROM growth_badges WHERE scope=? AND actor=?", (scope, actor))
        }
        return data


def relationship(store, scope, actor, persona):
    with store.db() as db:
        return _relationship(db, scope, actor, persona)


def _relationship(db, scope, actor, persona):
    row = db.execute("SELECT exp FROM growth_bonds WHERE scope=? AND actor=? AND persona=?",
                     (scope, actor, persona)).fetchone()
    exp = row[0] if row else 0
    idx = max(i for i, (threshold, _) in enumerate(LEVELS) if exp >= threshold)
    following = LEVELS[idx + 1][0] if idx + 1 < len(LEVELS) else None
    return idx + 1, LEVELS[idx][1], exp, following


def _allow_draw(config):
    flags = config.get("features", {})
    if config.get("status", "active") != "active" or not flags.get("gacha", True):
        raise ValueError("本群已关闭抽卡")
    if not flags.get("wallet"):
        raise ValueError("收藏抽卡需要本群开启群币")


def offer(store, scope, actor, snapshot, count, *, replaced=""):
    now = time.time()
    token = secrets.token_urlsafe(12)
    if count not in {1, 10}:
        raise ValueError("请选择单抽或十连")
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        config = _config(db, scope)
        _allow_draw(config)
        cost = growth_policy.group_prices(config)["draw"][snapshot.pool] * count
        balance = _member(db, scope, actor)["balance"]
        if replaced and db.execute("DELETE FROM growth_draw_offers WHERE token=? AND scope=? AND actor=?",
                                   (replaced, scope, actor)).rowcount:
            receipts.record(db, scope, actor, "draw", "offer:" + replaced, "superseded",
                            {"原因": "价格或卡池已更新"})
        db.execute("DELETE FROM growth_draw_offers WHERE expires<?", (now - 86400,))
        db.execute("INSERT INTO growth_draw_offers VALUES (?,?,?,?,?,?,?,?,?)",
                   (token, scope, actor, snapshot.pool, snapshot.up, count, cost, snapshot.version, now + 600))
        receipts.record(db, scope, actor, "draw", "offer:" + token, "waiting",
                        {"卡池": snapshot.pool, "抽数": count, "预计消耗群币": cost, "已扣群币": 0},
                        deadline=now + 600, when=now)
    return token, cost, balance


def existing_draw(store, scope, actor, order_id):
    with store.db() as db:
        row = db.execute("SELECT * FROM growth_draws WHERE scope=? AND actor=? AND order_id=?",
                         (scope, actor, order_id)).fetchone()
    return dict(row) if row else None


def confirm_offer(store, scope, actor, token):
    with store.db() as db:
        row = db.execute("""SELECT * FROM growth_draw_offers
                            WHERE token=? AND scope=? AND actor=? AND expires>=?""",
                         (token, scope, actor, time.time())).fetchone()
    if row is None:
        raise ValueError("抽卡确认已过期或不属于当前成员")
    return dict(row)


class DrawQuoteRequired(ValueError):
    pass


def draw(store, scope, actor, order_id, snapshot, count, *, expected=None):
    if count not in {1, 10}:
        raise ValueError("请选择单抽或十连")
    now = time.time()
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM growth_draws WHERE scope=? AND order_id=?", (scope, order_id)).fetchone()
        if row:
            if row["actor"] != actor:
                raise ValueError("抽卡记录不属于当前成员")
            return dict(row)
        config = _config(db, scope)
        _allow_draw(config)
        unit_price = growth_policy.group_prices(config)["draw"][snapshot.pool]
        cost = unit_price * count
        if expected and (cost, snapshot.version) != (expected["cost"], expected["version"]):
            raise DrawQuoteRequired("价格或卡池已更新，请确认新报价")
        if not expected and unit_price != PRICES[snapshot.pool]:
            raise DrawQuoteRequired("本群使用自定义价格，请先确认报价")
        if _member(db, scope, actor)["balance"] < cost:
            raise ValueError(f"本次需要 {cost} 群币，当前余额不足")
        result = snapshot.draw(count)
        owner = store.resolve(actor)["canonical"]
        record = (scope, actor, order_id, owner, snapshot.pool, snapshot.up, cost, snapshot.version,
                  snapshot.chance, json.dumps(result, ensure_ascii=False), now)
        db.execute("INSERT INTO growth_draws VALUES (?,?,?,?,?,?,?,?,?,?,?)", record)
        _wallet(db, scope, actor, order_id, "draw", -cost, now)
        receipts.record(db, scope, actor, "draw", order_id, "completed",
                        {"卡池": snapshot.pool, "抽数": count, "已扣群币": cost,
                         "查结果": "/抽卡记录"}, when=now)
        if any(item["rarity"] >= 5 for item in result):
            _badge(db, scope, actor, "rare", now, order_id)
        return dict(db.execute("SELECT * FROM growth_draws WHERE scope=? AND order_id=?",
                               (scope, order_id)).fetchone())


def history(store, scope, actor, limit=5):
    with store.db() as db:
        return [dict(row) for row in db.execute(
            "SELECT * FROM growth_draws WHERE scope=? AND actor=? ORDER BY created DESC LIMIT ?",
            (scope, actor, limit),
        )]

