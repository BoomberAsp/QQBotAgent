"""Group-scoped opt-in for the real-game luck board. No raw user IDs or draws."""
import hashlib
import json
import re
import time


MIN_DRAWS = 30
PAGE_SIZE = 8
DAY = 86_400_000


def member_tag(platform, bot, group, user):
    # Allow the group renderer to look up a local display name without sending
    # an account, a QQ number or an avatar to the bridge's leaderboard table.
    data = json.dumps([platform, bot, group, user], separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def rating_window(now):
    # Same Wednesday 00:00 UTC anchor as Lucima's recent_rating.
    day = now // DAY
    return (day - (day + 1) % 7 - 42) * DAY


class LuckBoard:
    def __init__(self, db):
        self.db = db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS lucima_luck (
                scope TEXT PRIMARY KEY, room TEXT NOT NULL, member TEXT NOT NULL,
                owner TEXT UNIQUE NOT NULL, game TEXT NOT NULL,
                window INTEGER, updated INTEGER, score INTEGER, reason TEXT
            );
            CREATE INDEX IF NOT EXISTS lucima_luck_room ON lucima_luck(room,window,score);
            CREATE TRIGGER IF NOT EXISTS lucima_luck_unbind AFTER DELETE ON binding
            BEGIN
                DELETE FROM lucima_luck WHERE owner=OLD.owner;
            END;
        """)

    def enrolled(self, owner, game):
        return self.db.execute("SELECT 1 FROM lucima_luck WHERE owner=? AND game=?", (owner, game)).fetchone() is not None

    def update(self, owner, game, data):
        if not self.enrolled(owner, game):
            return "已退出榜单。"
        if not isinstance(data, dict) or data.get("version") != 1:
            return "本次未收到可用的好运评分。"
        score, samples = data.get("score"), data.get("samples")
        window, stamp = data.get("window"), data.get("asOf")
        now = int(time.time() * 1000)
        if (type(samples) is not int or samples < 0 or type(stamp) is not int or type(window) is not int
                or abs(stamp - now) > 300_000 or window != rating_window(stamp) or window != rating_window(now)
                or score is not None and (type(score) is not int or not 0 <= score <= 10000)):
            return "评分已过期或无效，请稍后刷新。"
        reason = ""
        if samples < MIN_DRAWS:
            reason = f"本期有效记录不足 {MIN_DRAWS} 抽"
            score = None
        elif score is None:
            reason = "本期卡池概率资料不足"
        with self.db:
            self.db.execute("""UPDATE lucima_luck SET window=?,updated=?,score=?,reason=?
                WHERE owner=? AND game=? AND (updated IS NULL OR updated<=?)""",
                (window, stamp, score, reason, owner, game, stamp))
        return reason + "，暂不上榜。" if reason else f"狗托榜已更新 · 好运分 {score / 100:.2f}。"

    def command(self, bridge, scope, room, member, arg, event):
        if arg == "退出":
            with self.db:
                self.db.execute("DELETE FROM lucima_luck WHERE scope=? AND room=?", (scope, room))
            return {"message": "已退出本群狗托榜。抽卡归档保留。"}
        if arg in ("加入", "刷新"):
            owner = bridge.accounts.active(scope)
            binding = bridge.vault.record(owner)
            if not binding:
                return {"message": "请先在本群用 /璐茜玛 登录 绑定游戏账号。"}
            if arg == "刷新" and not self.enrolled(owner, binding[0]):
                return {"message": "当前账号未参榜。发送 /狗托榜 加入 可用当前账号替换原参榜账号。"}
            result = bridge.submit(owner, "draw_history", "榜单", event)
            if "job" not in result:
                return result
            if arg == "加入":
                with self.db:
                    self.db.execute("""INSERT INTO lucima_luck(scope,room,member,owner,game) VALUES(?,?,?,?,?)
                        ON CONFLICT(scope) DO UPDATE SET owner=excluded.owner,game=excluded.game,
                        window=NULL,updated=NULL,score=NULL,reason=NULL
                        WHERE lucima_luck.owner!=excluded.owner OR lucima_luck.game!=excluded.game""",
                        (scope, room, member, owner, binding[0]))
            return {"message": "已提交同步，完成后更新本群好运分。用 /狗托榜 查榜，/狗托榜 退出 可撤下。"
                    + "\n/璐茜玛 回执 " + result["job"]}
        if arg and not re.fullmatch(r"[1-9][0-9]{0,3}", arg):
            return {"message": "用法 /狗托榜 [页码|加入|刷新|退出]"}
        return {"board": self.page(room, scope, int(arg or 1))}

    def page(self, room, scope, page):
        window = rating_window(int(time.time() * 1000))
        entries = self.db.execute("""SELECT l.scope,l.member,l.score,l.window,l.reason
            FROM lucima_luck l JOIN binding b ON b.owner=l.owner AND b.game=l.game
            WHERE l.room=? ORDER BY l.score DESC,l.member""", (room,)).fetchall()
        rows = []
        own = "你暂未参榜"
        rank = previous = None
        for user, member, score, start, reason in entries:
            if start != window or score is None:
                if user == scope:
                    own = (reason if start == window and reason else "等待本期完整同步") + "，暂未上榜"
                continue
            if score != previous:
                rank = len(rows) + 1
                previous = score
            if user == scope:
                own = f"你的本群排名为第 {rank} 位"
            rows.append({"tag": member, "rank": rank, "score": score})
        pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(page, pages)
        return {"rows": rows[(page-1)*PAGE_SIZE:page*PAGE_SIZE], "page": page,
                "pages": pages, "own": own, "minimum": MIN_DRAWS}
