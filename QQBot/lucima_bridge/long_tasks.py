"""Private long-job receipts and explicitly authorized daily schedules."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


STAGE_QUERY = re.compile(
    r"(?:hunt(?: (?:[火木水暗光]|Hunt(?:Fire|Earth|Ice|Dark|Light)_[0-9]{1,3}))?"
    r"|elf(?: (?:[火木水暗光]|Elf(?:Fire|Earth|Ice|Dark|Light)_[0-9]{1,3}))?)"
)
ACTIVITY_SWEEP_QUERY = re.compile(r"activity_sweep(?: BH[0-9]{1,5}(?:_[0-9]{1,3}_[0-9]{1,3})?)?")
ILLUSION_SWEEP_ORDER = re.compile(r"([1-9][0-9]{0,2})(?: ([1-9][0-9]{0,3}))?")
BATTLE_IDS = {"activity": re.compile(r"BH[0-9]{1,5}"), "abyss": re.compile(r"MysteriousRealm_[0-9]{1,2}")}
SWEEP_TASKS = {"sweep_hunt": "hunt", "sweep_elf": "elf", "sweep_activity": "activity"}
SWEEP_IDS = {"hunt": re.compile(r"Hunt(?:Fire|Earth|Ice|Dark|Light)_[0-9]{1,3}"),
             "elf": re.compile(r"Elf(?:Fire|Earth|Ice|Dark|Light)_[0-9]{1,3}"),
             "activity": re.compile(r"BH[0-9]{1,5}_[0-9]{1,3}_[0-9]{1,3}")}
SWEEP_ORDER = re.compile(r"([A-Za-z0-9_]{1,32}) ([A-Za-z0-9_-]{1,24}) ([1-9][0-9]?) ([0-9]{1,4})")
LONG_NAMES = {"activity": "活动推进", "abyss": "虚构深渊挑战", "buy_batch": "批量购买",
              "refresh_secret_paid": "刷新秘密商店", "refresh_star_source": "刷新星源商店",
              "buy_shop_equipment": "购买命中装备",
              "sweep_hunt": "讨伐扫荡", "sweep_elf": "元素扫荡", "sweep_activity": "活动扫荡"}
SCHEDULE_TASKS = {
    "signin": "签到", "mail": "领邮件", "base": "领基地", "friend_support": "助战好友",
    "send_meal": "每日体力", "reactor": "动力转换", "potion": "成长药剂", "starforce": "升星水晶",
    "dispatch": "领派遣", "achievement": "领成就", "recruit": "免费招募", "guild": "团签到",
    "guild_weekly": "团周奖", "refresh_secret": "刷新秘密商店",
}
CONFIRMED_OPERATIONS = LONG_NAMES.keys() | {"schedule_set", "schedule_stop"}
TASK_TIMEOUT = 12 * 60
LONG_QUEUE_TTL = 30 * 60
RECEIPT_TTL = 24 * 3600
SHOP_HIT_TTL = 5 * 60
SHOP_REFRESHES = {"refresh_secret", "refresh_secret_paid", "refresh_star_source"}
LOCAL = ZoneInfo("Asia/Shanghai")


def schedule_arguments(arg):
    parts = arg.split()
    if (len(parts) == 2 and parts[0] in SCHEDULE_TASKS
            and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", parts[1])):
        return parts
    return None


def preview(action, arg):
    parts = arg.split()
    if action in SWEEP_TASKS and (match := SWEEP_ORDER.fullmatch(arg)):
        scene, team, count, budget = match.groups()
        if SWEEP_IDS[SWEEP_TASKS[action]].fullmatch(scene):
            stop = "超出上限、体力不足或活动结束时停止。" if action == "sweep_activity" else "超出上限或体力不足时停止。"
            return (f"以队伍 {team} 正常扫荡 {scene}，最多 {int(count)} 次，体力上限 {int(budget)}。\n"
                    f"按关卡表标价逐轮核对实际扣费，不消耗快速战斗券。{stop}")
    if action == "activity" and len(parts) == 4:
        family, team, count, energy = parts
        if (BATTLE_IDS[action].fullmatch(family) and re.fullmatch(r"[A-Za-z0-9_-]{1,24}", team)
                and re.fullmatch(r"[1-3]", count) and re.fullmatch(r"[0-9]{1,3}", energy)):
            return f"以队伍 {team} 推进活动 {family}，最多 {count} 关，体力上限 {int(energy)}。\n超出预算、体力不足或活动结束时停止。"
    if action == "abyss" and len(parts) == 3:
        scene, *teams = parts
        if BATTLE_IDS[action].fullmatch(scene) and all(
                re.fullmatch(r"(?:[A-Za-z0-9_]{1,24}|-)(?:,(?:[A-Za-z0-9_]{1,24}|-)){0,3}", team)
                and any(role != "-" for role in team.split(",")) for team in teams):
            return f"挑战虚构深渊 {scene} 一次。\n上半 {teams[0]}\n下半 {teams[1]}\n体力上限 0。仅挑战本层，魂力消耗上限 0。"
    if action == "buy_batch" and 1 <= len(parts) <= 5:
        rows, totals = {}, {}
        for part in parts:
            match = re.fullmatch(r"([A-Za-z0-9_]{1,32}):([1-9]|10):([0-9]{1,8}):([0-9]{1,8})", part)
            if not match:
                return None
            sid, count, currency, price = match.groups()
            if sid in rows:
                return None
            rows[sid] = f"{sid} × {count}，单价 {int(price)}（货币 {currency}）"
            totals[currency] = totals.get(currency, 0) + int(count) * int(price)
        budget = "、".join(f"{item} × {amount}" for item, amount in totals.items())
        return "批量购买\n" + "\n".join(rows.values()) + f"\n扣款上限 {budget}。报价或购买资格变化时停止。"
    if action == "schedule_set" and (args := schedule_arguments(arg)):
        task, hhmm = args
        return (f"每天北京时间 {hhmm} 执行一次{SCHEDULE_TASKS[task]}，并替换这个任务之前的时间。"
                "只在记住登录授权有效时执行。到点后一小时内排队，回执可在原会话查询。")
    if action == "schedule_stop" and not arg:
        return "停止当前每日托管并取消尚在队列中的托管任务。已提交给游戏的操作将在本次回执中记录。"
    if action == "schedule_stop" and arg in SCHEDULE_TASKS:
        return f"停止「{SCHEDULE_TASKS[arg]}」计划并取消该任务尚在队列中的托管执行。"
    return None


class LongTasks:
    def __init__(self, db, now: int):
        self.db = db
        # Keep the existing schedule schema and its (owner, task) uniqueness.
        db.execute("""CREATE TABLE IF NOT EXISTS lucima_shop_auto (
            owner TEXT PRIMARY KEY, revision TEXT NOT NULL, config TEXT NOT NULL,
            due INTEGER NOT NULL, paused TEXT NOT NULL DEFAULT '', stats TEXT NOT NULL DEFAULT '{}',
            pending TEXT NOT NULL DEFAULT ''
        )""")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS lucima_task_receipt (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, task TEXT NOT NULL,
                state TEXT NOT NULL, updated INTEGER NOT NULL, payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS lucima_receipt_owner ON lucima_task_receipt(owner, updated);
        """)
        self._migrate_schedule()
        for job_id, owner, task, state, payload in db.execute(
                "SELECT id, owner, task, state, payload FROM lucima_task_receipt WHERE state != 'done'").fetchall():
            status = "unconfirmed" if state == "running" else "cancelled"
            message = ("服务重启，任务结果待核对。请先在游戏内查看。" if state == "running"
                       else "服务重启，排队任务已取消。")
            details = [json.loads(payload)] if state == "running" and payload else []
            receipt = {"id": job_id, "task": task, "status": status, "message": message,
                       "details": details, "completed_at": now}
            # Interrupted purchases may already have settled. Pause instead of replaying them.
            with self.db:
                self.db.execute("""UPDATE lucima_shop_auto SET pending='', paused=?, due=?
                    WHERE pending=?""", ("error:" + job_id if state == "running" else "", now, job_id))
                self.db.execute("""UPDATE lucima_task_receipt SET state='done',updated=?,payload=? WHERE id=?""",
                                (now, json.dumps(receipt), job_id))
        self.prune(now)

    def _migrate_schedule(self):
        columns = self.db.execute("PRAGMA table_info(lucima_schedule)").fetchall()
        has_legacy_key = bool(columns) and not any(row[1] == "task" and row[5] for row in columns)
        with self.db:
            self.db.execute("BEGIN")
            if has_legacy_key:
                self.db.execute("ALTER TABLE lucima_schedule RENAME TO lucima_schedule_old")
            self.db.execute("""CREATE TABLE IF NOT EXISTS lucima_schedule (
                owner TEXT NOT NULL, game TEXT NOT NULL, task TEXT NOT NULL, hhmm TEXT NOT NULL,
                first_day TEXT NOT NULL, last_day TEXT NOT NULL DEFAULT '', revision TEXT NOT NULL,
                PRIMARY KEY (owner, task)
            )""")
            if has_legacy_key:
                self.db.execute("INSERT INTO lucima_schedule SELECT * FROM lucima_schedule_old")
                self.db.execute("DROP TABLE lucima_schedule_old")

    def enqueue(self, job, name, now, scheduled=None):
        with self.db:
            if scheduled:
                day, revision = scheduled
                if day.startswith("free:"):
                    # Claim the observed deadline atomically. A crash must never replay a purchase.
                    changed = self.db.execute("""UPDATE lucima_shop_auto SET due = ?, pending = ?
                        WHERE owner = ? AND revision = ? AND due = ? AND paused = '' AND pending = '' AND due <= ?""",
                        (now + 3601, job.id, job.owner, revision, int(day[5:]), now))
                else:
                    changed = self.db.execute("""UPDATE lucima_schedule SET last_day = ?
                        WHERE owner = ? AND revision = ? AND last_day < ?""", (day, job.owner, revision, day))
                if not changed.rowcount:
                    return False
            self.db.execute("INSERT INTO lucima_task_receipt VALUES (?, ?, ?, 'queued', ?, '')",
                            (job.id, job.owner, name, now))
        return True

    def progress(self, job_id, message, now):
        with self.db:
            self.db.execute("UPDATE lucima_task_receipt SET state = 'running', updated = ?, payload = ? WHERE id = ?",
                            (now, json.dumps(message), job_id))

    def finish(self, job_id, receipt, *, job=None, report=None):
        with self.db:
            if job and job.schedule and job.task == "refresh_secret":
                self.settle_shop(job, receipt, report)
            self.db.execute("UPDATE lucima_task_receipt SET state = 'done', updated = ?, payload = ? WHERE id = ?",
                            (receipt["completed_at"], json.dumps(receipt), job_id))

    def receipt(self, owner, job_id, now, *, scheduled_only=False):
        where = " AND id = ?" if job_id else ""
        if scheduled_only:
            where += " AND task LIKE '托管·%'"
        args = (owner, now - RECEIPT_TTL, job_id) if job_id else (owner, now - RECEIPT_TTL)
        row = self.db.execute("SELECT payload FROM lucima_task_receipt WHERE owner = ? AND updated > ?"
                              " AND state = 'done'" + where + " ORDER BY updated DESC, rowid DESC LIMIT 1", args).fetchone()
        return json.loads(row[0]) if row else None

    def history(self, owner, now, *, after=0):
        rows = self.db.execute("""SELECT payload FROM lucima_task_receipt
            WHERE owner = ? AND state = 'done' AND updated > ?
            ORDER BY updated DESC, rowid DESC LIMIT 100""", (owner, max(after, now - RECEIPT_TTL)))
        return [json.loads(row[0]) for row in rows]

    def pending_shop_hit(self, owner, task_label, now):
        rows = self.db.execute("""SELECT payload FROM lucima_task_receipt
            WHERE owner = ? AND task IN (?, '托管·' || ?) AND state = 'done' AND updated > ?
            ORDER BY updated DESC, rowid DESC""", (owner, task_label, task_label, now - SHOP_HIT_TTL))
        for (payload,) in rows:
            receipt = json.loads(payload)
            if receipt.get("status") == "shop_hit" and receipt.get("shop_confirm_until", 0) > now:
                return receipt["id"]
        return None

    def prune(self, now):
        with self.db:
            self.db.execute("DELETE FROM lucima_task_receipt WHERE state = 'done' AND updated <= ?", (now - RECEIPT_TTL,))

    def schedule(self, owner, task=None):
        if task is not None:
            return self.db.execute("""SELECT game, task, hhmm, first_day, last_day, revision FROM lucima_schedule
                WHERE owner = ? AND task = ?""", (owner, task)).fetchone()
        return self.db.execute("SELECT game, task, hhmm, first_day, last_day, revision FROM lucima_schedule WHERE owner = ?",
                               (owner,)).fetchone()

    def schedules(self, owner):
        return self.db.execute("""SELECT game, task, hhmm, first_day, last_day, revision FROM lucima_schedule
            WHERE owner = ? ORDER BY hhmm, task""", (owner,)).fetchall()

    def replace_schedule(self, owner, game, task, hhmm, revision, now, *, shop=None):
        local = datetime.fromtimestamp(now, LOCAL)
        first = local.date() + timedelta(days=int(shop is None and local.strftime("%H:%M") >= hhmm))
        with self.db:
            if task == "refresh_secret":
                self.db.execute("DELETE FROM lucima_shop_auto WHERE owner = ?", (owner,))
                if shop is not None:
                    self.db.execute("INSERT INTO lucima_shop_auto(owner, revision, config, due) VALUES (?,?,?,?)",
                                    (owner, revision, json.dumps(shop, ensure_ascii=False), now))
            self.db.execute("""INSERT INTO lucima_schedule VALUES (?, ?, ?, ?, ?, '', ?)
                ON CONFLICT(owner, task) DO UPDATE SET game = excluded.game,
                hhmm = excluded.hhmm, first_day = excluded.first_day, revision = excluded.revision""",
                (owner, game, task, hhmm, first.isoformat(), revision))

    def due(self, now, limit):
        local = datetime.fromtimestamp(now, LOCAL)
        start = local - timedelta(hours=1)
        windows = [(local.date().isoformat(), start.strftime("%H:%M"), local.strftime("%H:%M"))]
        if start.date() != local.date():
            windows = [(start.date().isoformat(), start.strftime("%H:%M"), "23:59"),
                       (local.date().isoformat(), "00:00", local.strftime("%H:%M"))]
        result = []
        for day, earliest, latest in windows:
            rows = self.db.execute("""SELECT s.owner, s.task, s.revision FROM lucima_schedule s
                JOIN binding b ON b.owner = s.owner AND b.game = s.game
                LEFT JOIN lucima_account_slot a ON a.owner = s.owner
                WHERE s.first_day <= ? AND s.last_day < ? AND s.hhmm BETWEEN ? AND ?
                      AND b.credential IS NOT NULL AND b.expires > ? AND COALESCE(a.signed_out, 0) = 0
                      ORDER BY s.hhmm, s.owner LIMIT ?""",
                (day, day, earliest, latest, now, limit - len(result))).fetchall()
            result.extend((owner, task, day, revision) for owner, task, revision in rows)
        rows = self.db.execute("""SELECT s.owner, s.task, h.due, s.revision
            FROM lucima_shop_auto h JOIN lucima_schedule s ON s.owner=h.owner AND s.revision=h.revision
            JOIN binding b ON b.owner=s.owner AND b.game=s.game
            LEFT JOIN lucima_account_slot a ON a.owner=s.owner
            WHERE s.task='refresh_secret' AND s.hhmm='hourly' AND h.paused='' AND h.pending='' AND h.due<=?
              AND b.credential IS NOT NULL AND b.expires>? AND COALESCE(a.signed_out,0)=0
            ORDER BY h.due, h.owner LIMIT ?""", (now, now, max(0, limit - len(result))))
        result.extend((owner, task, f"free:{due}", revision) for owner, task, due, revision in rows)
        return result

    def shop(self, owner):
        row = self.db.execute("""SELECT config,due,paused,stats FROM lucima_shop_auto
            WHERE owner=?""", (owner,)).fetchone()
        if row:
            return json.loads(row[0]), row[1], row[2], json.loads(row[3])

    def settle_shop(self, job, receipt, report):
        row = self.db.execute("SELECT stats FROM lucima_shop_auto WHERE owner=? AND revision=?",
                              (job.owner, job.schedule)).fetchone()
        if not row:
            return
        now, status = receipt["completed_at"], receipt["status"]
        stats = json.loads(row[0])
        report = report if isinstance(report, dict) else {}
        due = report.get("nextFreeMs")
        refreshed = report.get("refreshes") == 1
        if type(due) is int and now * 1000 < due <= (now + 3660) * 1000:
            deadline = (due + 999) // 1000
        else:
            deadline = now + (300 if status == "skipped" and not refreshed else 3601)
        paused = ""
        if status == "shop_hit":
            paused = job.id
            stats["seen"] = report.get("hitShelf")
            stats["matches"] = [line for line in receipt.get("details", []) if re.match(r"第 [1-6] 档", line)][:6]
            stats["hits"] = stats.get("hits", 0) + 1
        elif status not in {"ok", "skipped", "cancelled", "auth_unavailable", "deferred"}:
            paused = "error:" + job.id
        stats["refreshes"] = stats.get("refreshes", 0) + int(refreshed)
        for field, pattern in (("items", r"5|6|EC[1-6]1"), ("costs", "1")):
            amounts = report.get(field)
            if isinstance(amounts, dict):
                for sid, count in amounts.items():
                    if type(count) is int and count > 0 and isinstance(sid, str) and re.fullmatch(pattern, sid):
                        stats[sid] = stats.get(sid, 0) + count
        self.db.execute("""UPDATE lucima_shop_auto SET due=?, paused=?, stats=?, pending='' WHERE owner=? AND revision=?""",
                        (deadline, paused, json.dumps(stats), job.owner, job.schedule))

    def acknowledge(self, owner, job_id):
        with self.db:
            self.db.execute("UPDATE lucima_shop_auto SET paused='' WHERE owner=? AND paused=?", (owner, job_id))

    def stop(self, owner, task=None):
        with self.db:
            if task in (None, "refresh_secret"):
                self.db.execute("DELETE FROM lucima_shop_auto WHERE owner=?", (owner,))
            if task is None:
                self.db.execute("DELETE FROM lucima_schedule WHERE owner = ?", (owner,))
            else:
                self.db.execute("DELETE FROM lucima_schedule WHERE owner = ? AND task = ?", (owner, task))

    def clear(self, owner):
        self.stop(owner)
        with self.db:
            self.db.execute("DELETE FROM lucima_task_receipt WHERE owner = ?", (owner,))
