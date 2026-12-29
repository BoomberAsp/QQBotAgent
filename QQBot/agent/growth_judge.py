"""Group-local aggregates and opt-out leaderboard for adult wordplay."""
from dataclasses import dataclass
from datetime import timedelta

from lib.button_spec import Btn
from . import group_growth as growth, growth_policy
from .group_reply import GroupReply
from .group_state import identity_for, scope_for

MIN_SAMPLES = 30
MIN_HITS = 3
PERIODS = ("本周", "近7天", "今日", "上周", "本月")


@dataclass(frozen=True)
class Stats:
    samples: int
    hits: int
    points: float

    @property
    def raw_score(self):
        return 10 * self.points / (self.samples + 20)

    @property
    def score(self):
        # Strictly increasing on [0, 100]. Keep SQL order and stored points unchanged.
        raw = self.raw_score
        return 101 * raw / (1 + raw)

    @property
    def qualified(self):
        return self.samples >= MIN_SAMPLES and self.hits >= MIN_HITS

    def progress(self, period, listed):
        if not listed:
            return "已退出，本群所有周期均隐藏你的排名。"
        if self.qualified:
            return "已达到本期上榜条件。"
        if period == "上周":
            return "上周已结算，未达到当期上榜条件。"
        missing = []
        if self.samples < MIN_SAMPLES:
            missing.append(f"{MIN_SAMPLES - self.samples} 段有效发言")
        if self.hits < MIN_HITS:
            missing.append(f"{MIN_HITS - self.hits} 段命中")
        return "距离上榜还差 " + "、".join(missing) + "。"


def interval(period, when=None):
    today = growth_policy.day_at(when)
    monday = today - timedelta(days=today.weekday())
    bounds = {"今日": (today, today), "本周": (monday, today),
              "近7天": (today - timedelta(days=6), today),
              "上周": (monday - timedelta(days=7), monday - timedelta(days=1)),
              "本月": (today.replace(day=1), today)}
    if period not in bounds:
        raise ValueError("可选周期为本周、近7天、今日、上周、本月。")
    return tuple(map(str, bounds[period]))


def personal(db, scope, actor, period="本周", when=None):
    row = db.execute("""SELECT SUM(samples), SUM(hits), SUM(points) FROM growth_judge_days
                        WHERE scope=? AND actor=? AND day BETWEEN ? AND ?""",
                     (scope, actor, *interval(period, when))).fetchone()
    return Stats(*(value or 0 for value in row))


def leaderboard(db, scope, period, when=None, *, public_only=False):
    rows = db.execute("""SELECT d.actor, m.name, m.avatar, m.stat_visibility, SUM(samples) n, SUM(hits) h, SUM(points) s
                        FROM growth_judge_days d JOIN growth_members m USING(scope,actor)
                        WHERE d.scope=? AND m.judge_listed=1 AND day BETWEEN ? AND ?
                        GROUP BY d.actor HAVING n>=? AND h>=?
                        ORDER BY s/(n+20.0) DESC, h DESC, d.actor""",
                      (scope, *interval(period, when), MIN_SAMPLES, MIN_HITS))
    return [(r["actor"], r["name"] or "群成员", r["avatar"], Stats(r["n"], r["h"], r["s"]))
            for r in rows if not public_only or growth.visibility(r)["judge"]]


def active(config, epoch=None):
    return (config.get("status", "active") == "active" and config.get("features", {}).get("judge", False)
            and (epoch is None or config.get("judge_epoch", 0) == epoch))


def record(store, scope, epoch, results):
    """One writer per group. The worker only passes successfully evaluated segments once."""
    changed = set()
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if not active(growth._config(db, scope), epoch):
            return changed
        for actor, day, points in results:
            db.execute("""INSERT INTO growth_judge_days VALUES (?,?,?,1,?,?)
                          ON CONFLICT(scope,actor,day) DO UPDATE SET samples=samples+1,
                          hits=hits+excluded.hits, points=points+excluded.points""",
                       (scope, actor, day, int(points > 0), points))
            if actor not in changed and growth.visibility(growth._member(db, scope, actor))["judge"]:
                growth.touch(db, scope, actor)
                changed.add(actor)
        cutoff = growth_policy.day_at() - timedelta(days=30)
        db.execute("DELETE FROM growth_judge_days WHERE day<?", (str(cutoff),))
    return changed


async def privacy(store, view, sender, args):
    from . import growth_profiles
    scope, actor = scope_for(view), identity_for(view)
    keys = {name: key for key, name in growth.PRIVACY_NAMES.items()}
    parts = args.split()
    if parts and (len(parts) != 2 or parts[0] not in keys or parts[1] not in ("显示", "隐藏")):
        raise ValueError("用法 /主页隐私 群币|好感经验|好感等级|淫乱度|抽卡榜 显示|隐藏")
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        growth.observe_member(db, scope, actor, view.sender_name, view.sender_avatar)
        if parts:
            prefs = growth.update_visibility(db, scope, actor, {keys[parts[0]]: parts[1] == "显示"})
        else:
            prefs = growth.visibility(growth._member(db, scope, actor))
    if parts:
        growth_profiles.schedule(store, scope, actor)
    await GroupReply("本群主页展示", [
        " · ".join(name + (" 显示" if prefs[key] else " 隐藏") for name, key in keys.items()),
        "隐藏后智能体不能查询此项或在对应榜单中列出你。抽卡榜只控制智能体的收藏榜和好运榜。群命令榜单独立设置。",
        "例如 /主页隐私 好感等级 显示",
    ]).send(sender)


async def rank(store, view, sender, args, *, personal_only=False):
    from . import growth_profiles
    scope, actor = scope_for(view), identity_for(view)
    parts = args.split()
    if parts and parts[0] in ("近七天", "最近7天"):
        parts[0] = "近7天"
    action = args.strip() if not personal_only and args.strip() in ("加入", "退出", "规则") else ""
    if action:
        parts = []
    period = parts.pop(0) if parts and parts[0] in PERIODS else "本周"
    if parts and personal_only:
        raise ValueError("用法 /我的淫乱度 [" + "|".join(PERIODS) + "]")
    if parts and (len(parts) != 1 or not parts[0].isdecimal()
                  or len(parts[0]) > 5 or int(parts[0]) < 1):
        raise ValueError("用法 /淫乱榜 [" + "|".join(PERIODS) + "] [页码] 或 /淫乱榜 规则|加入|退出")
    page = int(parts[0]) if parts else 1
    with store.db() as db:
        change = action in ("加入", "退出")
        db.execute("BEGIN IMMEDIATE" if change else "BEGIN")
        config = growth._config(db, scope)
        enabled = active(config)
        if not enabled and action != "退出":
            raise ValueError("本群未开启淫乱榜。群管理员可用 /群功能 淫乱榜 开")
        if change:
            growth.observe_member(db, scope, actor, view.sender_name, view.sender_avatar)
            db.execute("UPDATE growth_members SET judge_listed=? WHERE scope=? AND actor=?",
                       (int(action == "加入"), scope, actor))
        member = db.execute("SELECT judge_listed FROM growth_members WHERE scope=? AND actor=?",
                            (scope, actor)).fetchone()
        listed = member is None or bool(member[0])
        if not action:
            if personal_only:
                own = personal(db, scope, actor, period)
            else:
                board = leaderboard(db, scope, period)
    note = "只统计成人向玩梗。默认加入，达标后公开排名。退出后各期榜单均隐藏，仍可查榜、继续计分。主页展示独立。"
    switch = "退出" if listed else "加入"
    toggle = Btn(f"{switch}榜单", f"/淫乱榜 {switch}", reply=True)
    rules = Btn("计分规则", "/淫乱榜 规则", reply=True)
    if action == "规则":
        await GroupReply("淫乱榜 · 计分规则", [
            note,
            f"当期至少 {MIN_SAMPLES} 段有效发言、{MIN_HITS} 段命中才上榜。连续发言会合并，重复内容会过滤。",
            "显示分范围 0–100。根据玩梗强度和有效发言段数计算，低分区间放大显示，按未取整的原始分排名。",
            "北京时间周一开始新一周。近7天含今天和前六个自然日。按批次更新，查榜不会触发评判。",
            "「公开查分」会在群内回复你本人的得分和进度。",
        ], [[Btn("本周榜", "/淫乱榜", reply=True), Btn("近7天", "/淫乱榜 近7天", reply=True)],
            [Btn("公开查分", "/我的淫乱度", reply=True), toggle]], command_fallback=True).send(sender)
        return
    if change:
        title = "已加入淫乱榜" if listed else "已退出淫乱榜"
        lines = (["本周期已累计的成绩会参与排名。", note] if listed else
                 ["本群各期榜单均已隐藏你的排名。退出不影响后台计分、查榜和主页设置。"])
        buttons = [[Btn("查看榜单", "/淫乱榜", reply=True), toggle]] if enabled else []
        await GroupReply(title, lines, buttons, command_fallback=bool(buttons)).send(sender)
        return
    if personal_only:
        detail = (f"已评 {own.samples} 段 · 命中 {own.hits} 段 · 原始分 {own.raw_score:.3f}"
                  if own.samples else "本期还没有已评发言，数据按批次更新。")
        await GroupReply(f"我的{period}淫乱度 · {own.score:.1f} / 100",
                         [detail, own.progress(period, listed), note],
                         [[Btn("查看榜单", f"/淫乱榜 {period}", reply=True), rules, toggle]],
                         command_fallback=True).send(sender)
        return
    first = (page - 1) * 8
    rows = [(i, name, avatar, f"{item.score:.1f}") for i, (_, name, avatar, item)
            in enumerate(board[first:first+8], first+1)]
    own_rank = next((i for i, row in enumerate(board, 1) if row[0] == actor), None)
    status = f"你排名第 {own_rank} 位" if own_rank else ("已加入，暂未达标" if listed else "你已退出榜单")
    periods = [Btn(p, f"/淫乱榜 {p}", reply=True) for p in PERIODS if p != period]
    buttons = [periods[:2], periods[2:],
               [Btn("公开查分", f"/我的淫乱度 {period}", reply=True), rules, toggle]]
    navigation = [Btn(label, f"/淫乱榜 {period} {target}", reply=True)
                  for label, target in (("上一页", page-1), ("下一页", page+1))
                  if 1 <= target <= (len(board)+7)//8]
    if navigation:
        buttons.append(navigation)
    message = f"{status} · 至少 {MIN_SAMPLES} 段有效发言且命中 {MIN_HITS} 段。\n{note}"
    if period in ("本周", "今日") and len(board) < 3:
        message += "\n可切换「近7天」查看跨周排名。"
    await growth_profiles._present_rank(store, sender, config, f"{period}淫乱榜 · {page} 页", rows, message, buttons)
