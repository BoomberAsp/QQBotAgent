"""Public profile lookup, versioned rendering and group ranking views."""
import asyncio
import hashlib
import json
import logging
import secrets
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from lib.button_spec import Btn

from . import group_growth as growth, growth_collection as collection, growth_render as render
from .durable import atomic_json, locked
from . import growth_receipts as receipts
from .group_reply import GroupReply
from .group_state import identity_for, key, scope_for
from .outbound import OutImage

log = logging.getLogger(__name__)
_jobs = {}
RANKS = {"余额": "持有群币", "累计": "累计获得群币", "好感": "好感经验",
         "收藏": "抽卡收藏", "好运": "抽卡好运"}
RANK_SWITCH_CATEGORIES = ("余额", "累计", "好感", "收藏")


def observe(store, view):
    scope, actor = scope_for(view), identity_for(view)
    store.identity(view)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        growth.observe_member(db, scope, actor, view.sender_name, view.sender_avatar)
        for member_id, name in view.mentioned_names:
            if member_id and str(member_id) != view.self_id:
                target = _actor(view, str(member_id))
                growth.observe_member(db, scope, target, name)
    schedule(store, scope, actor)


def _actor(view, user_id):
    if view.platform == "onebot":
        return key(view.platform, view.self_id, "user", "", user_id)
    return key(view.platform, view.self_id, "member", view.group_id, user_id)


def _profile_paths(owner, scope, actor):
    folder = collection.user_home(owner) / "profiles" / hashlib.sha256((scope + actor).encode()).hexdigest()
    return folder / "wall.png", folder / "render.json"


def _read_version(meta, info):
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return -1
    if isinstance(data, dict) and data.get("style") == render.PROFILE_RENDER_STYLE:
        # Legacy caches always showed the wallet. Never serve one after hiding it.
        if data.get("wallet_visible", True) != (info["wallet_label"] != "--"):
            return -1
        labels = data.get("stats")
        if labels is None:
            # A cache without labels can only be used for an entirely hidden wall.
            if any(info["visibility"][key] for key in growth.STAT_NAMES):
                return -1
        elif labels != info["stat_labels"]:
            return -1
        version = data.get("version")
        if isinstance(version, int):
            return version
    return -1


def _featured_art(layout):
    # Older layouts can have a selection only in one of the two thumbnail slots.
    return next((item for item in layout if item), None)


def _picture(store, owner, layout, *, scope=None, actor=None):
    selection = _featured_art(layout)
    if selection is None:
        return None
    if ident := selection.get("key"):
        card = collection.inventory(store, owner).get(ident)
        path = collection.image_for(store, owner, ident, card, selection["slot"]) if card else None
    else:
        from .profile_editor import approved_custom_path

        path = approved_custom_path(store, scope, actor, owner, selection.get("upload"))
    return (path, selection["fit"], selection.get("focus", (0.5, 0.5))) if path else None


def _refresh(store, scope, actor):
    owner = store.resolve(actor)["canonical"]
    path, meta = _profile_paths(owner, scope, actor)
    with locked(meta):
        info = growth.profile(store, scope, actor)
        if not info or path.is_file() and _read_version(meta, info) >= info["profile_version"]:
            return
        picture = _picture(store, owner, info["art_layout"], scope=scope, actor=actor)
        with render.profile_image(store.root, info, picture) as canvas:
            # A crash between replacing the wall and writing its metadata must fail closed.
            meta.unlink(missing_ok=True)
            render.save_png(canvas, path)
        atomic_json(meta, {"version": info["profile_version"], "style": render.PROFILE_RENDER_STYLE,
                           "stats": info["stat_labels"], "wallet_visible": info["wallet_label"] != "--"})


def schedule(store, scope, actor):
    try:
        owner = store.resolve(actor)["canonical"]
    except ValueError:
        return None
    identifier = (str(store.path), scope, actor)
    path, meta = _profile_paths(owner, scope, actor)
    info = growth.profile(store, scope, actor)
    if info is None or path.exists() and _read_version(meta, info) >= info["profile_version"]:
        return None
    task = _jobs.get(identifier)
    if task and not task.done():
        return task

    async def refresh():
        try:
            for _ in range(3):
                await asyncio.to_thread(_refresh, store, scope, actor)
                latest = growth.profile(store, scope, actor)
                if not latest or _read_version(meta, latest) >= latest["profile_version"]:
                    break
        except (OSError, ValueError):
            log.warning("Could not refresh QQ profile cache", exc_info=True)
        finally:
            _jobs.pop(identifier, None)

    task = asyncio.create_task(refresh())
    _jobs[identifier] = task
    return task


async def send_picture_status(sender, path, title, *, group=True):
    try:
        img = OutImage(path=str(path), label=title)
        method = (getattr(sender, "send_group_reply_image", None) if group else None) or sender.send_image
        outcome = await method(img)
        return "sent" if outcome is None else outcome
    except (AttributeError, OSError, RuntimeError, ValueError):
        return "uncertain"


async def send_picture(sender, path, title, *, group=True):
    return await send_picture_status(sender, path, title, group=group) == "sent"


async def send_profile(store, view, sender, target):
    scope = scope_for(view)
    info = growth.profile(store, scope, target)
    own = target == identity_for(view)
    actions = ([Btn("我的仓库", "/收藏", reply=True), Btn("编辑主页", "/主页编辑", reply=True)]
               if own else [Btn("我的主页", "/主页", reply=True)])
    if not info:
        await GroupReply("尚未建立本群主页" if own else "这位成员还没有本群主页",
                         rows=[actions[:1]], command_fallback=True).send(sender)
        return
    try:
        owner = store.resolve(target)["canonical"]
        cache, meta = _profile_paths(owner, scope, target)
    except ValueError:
        cache = meta = None
    task = schedule(store, scope, target)
    slots = getattr(sender, "group_reply_slots", None)
    if (cache is not None and store.group(scope)["config"]["features"].get("image", True)
            and (not isinstance(slots, int) or slots >= 2)):
        if task and (not cache.is_file() or _read_version(meta, info) < info["profile_cache_min"]):
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=4)
            except asyncio.TimeoutError:
                pass  # The refresh continues for the next request.
        current = growth.profile(store, scope, target)
        if (current and cache.is_file() and _read_version(meta, current) >= current["profile_cache_min"]
                and await send_picture(sender, cache, "群主页")):
            await GroupReply("主页操作", rows=[actions], command_fallback=True).send(sender)
            return
    info = growth.profile(store, scope, target)
    if not info:
        return
    layout = [growth.BADGES[badge][0] for badge in info["badges_layout"] if badge in growth.BADGES]
    await GroupReply(info["name"] or "群主页",
                     [f"群币 {info['wallet_label']}", " · ".join(info["stat_labels"].values()), f"展出徽章 {'、'.join(layout) or '暂无'}"],
                     [actions], command_fallback=True).send(sender)


def _short_code(actor):
    platform, _, _, _, ident = json.loads(actor)
    return ident if platform == "onebot" and ident.isdecimal() else hashlib.sha256(actor.encode()).hexdigest()[:7]


def _target_candidates(store, view, nickname):
    scope = scope_for(view)
    if view.mentioned_ids:
        return [{"actor": _actor(view, target)} for target in dict.fromkeys(view.mentioned_ids)]
    if not nickname:
        return [{"actor": identity_for(view)}]
    with store.db() as db:
        return [dict(row) for row in db.execute("""SELECT actor,name,avatar FROM growth_members
                    WHERE scope=? AND name=? ORDER BY actor LIMIT 8""", (scope, nickname))]


async def lookup(store, view, sender, nickname):
    scope, actor = scope_for(view), identity_for(view)
    rows = _target_candidates(store, view, nickname.strip())
    if not rows:
        await GroupReply("本群未找到这个昵称", ["请用 /主页 @群成员"]).send(sender)
    elif len(rows) == 1:
        await send_profile(store, view, sender, rows[0]["actor"])
    else:
        choices = []
        with store.db() as db:
            db.execute("DELETE FROM growth_choices WHERE expires<?", (time.time(),))
            for index, row in enumerate(rows, 1):
                target = row["actor"]
                info = row if "name" in row else (growth.profile(store, scope, target) or {})
                token = secrets.token_urlsafe(8)
                db.execute("INSERT INTO growth_choices VALUES (?,?,?,?,?)",
                           (token, scope, actor, target, time.time() + 300))
                choices.append((index, info.get("name") or "群成员", info.get("avatar") or "",
                                _short_code(target), token))
        labels = [f"{index}. {name} · {code} · /主页确认 {token}"
                  for index, name, _, code, token in choices]
        buttons = [[Btn(f"选择 {index}", f"/主页确认 {token}", reply=True)]
                   for index, _, _, _, token in choices]
        if store.group(scope)["config"]["features"].get("image", True):
            await _send_ranking(store, sender, "请确认要查看的成员",
                                [entry[:4] for entry in choices])
        await GroupReply("匹配到多位群成员", ["请 @ 对方或选择下面的候选", *labels], buttons[:5]).send(sender)


async def confirm_target(store, view, sender, token):
    scope, actor = scope_for(view), identity_for(view)
    with store.db() as db:
        choice = db.execute("SELECT target FROM growth_choices WHERE token=? AND scope=? AND actor=? AND expires>=?",
                            (token, scope, actor, time.time())).fetchone()
    if not choice:
        raise ValueError("候选确认已过期或不属于当前查询人")
    await send_profile(store, view, sender, choice["target"])


def _edit_layout(store, view, args):
    scope, actor = scope_for(view), identity_for(view)
    info = growth.profile(store, scope, actor)
    if not info:
        raise ValueError("请先在本群建立主页")
    parts = args.split()
    if len(parts) < 3 or not parts[1].isdigit():
        raise ValueError("用法 /主页编辑 徽章 1 徽章名 或 /主页编辑 立绘 1 藏品名称 0 完整")
    kind, position, value = parts[:3]
    position = int(position) - 1
    badges = (info["badges_layout"] + [None] * 9)[:9]
    art = info["art_layout"]
    with store.db() as db:
        pending = db.execute("SELECT * FROM growth_edits WHERE scope=? AND actor=? AND expires>=?",
                             (scope, actor, time.time())).fetchone()
    if pending and pending["layout_version"] == info["layout_version"]:
        badges, art = json.loads(pending["badges"]), json.loads(pending["art"])
    owner = store.resolve(actor)["canonical"]
    if kind == "徽章" and 0 <= position < 9:
        badge = next((k for k, (label, _) in growth.BADGES.items()
                      if value in (label, k) and k in info["badges"]), None)
        if value != "清空" and badge is None:
            raise ValueError("请选择已获得的徽章")
        if badge and badge in badges:
            origin = badges.index(badge)
            badges[origin] = badges[position]
        badges[position] = badge
    elif kind == "立绘" and position == 0:
        art = [None]
        if value != "清空":
            ident, card = collection.owned(store, owner, value)
            slot = int(parts[3]) if len(parts) > 3 else 0
            fit = parts[4] if len(parts) > 4 else "完整"
            if slot not in (0, 1, 2, 3) or fit not in ("完整", "裁切"):
                raise ValueError("立绘槽位为 0 至 3，画幅可选 完整 或 裁切")
            if not collection.image_for(store, owner, ident, card, slot):
                raise ValueError("选中的立绘暂不可用")
            focus = [0.5, 0.5]
            if len(parts) == 7 and fit == "裁切":
                focus = [int(value) / 100 for value in parts[5:]]
                if not all(0 <= point <= 1 for point in focus):
                    raise ValueError("裁切位置需填 0 至 100 的横向和纵向百分比")
            elif len(parts) > 5:
                raise ValueError("裁切可加两个坐标，例如 裁切 50 20")
            art[0] = {"key": ident, "slot": slot, "fit": fit, "focus": focus}
    else:
        raise ValueError("徽章格位为 1 至 9，立绘展区请使用 1 号画框")
    token = secrets.token_urlsafe(10)
    with store.db() as db:
        db.execute("""INSERT OR REPLACE INTO growth_edits
            (scope,actor,token,badges,art,expires,layout_version) VALUES (?,?,?,?,?,?,?)""",
                   (scope, actor, token, json.dumps(badges, ensure_ascii=False),
                    json.dumps(art, ensure_ascii=False), time.time() + 600, info["layout_version"]))
    info["badges_layout"], info["art_layout"] = badges, art
    return owner, info, token


async def preview_edit(store, view, sender, args):
    if not args:
        info = growth.profile(store, scope_for(view), identity_for(view))
        names = "、".join(growth.BADGES[k][0] for k in (info or {}).get("badges", {})) or "暂无"
        from . import profile_editor

        lines = [f"已获徽章 {names}", "/主页编辑 徽章 1 徽章名",
                 "/主页编辑 立绘 1 藏品名称 0 完整", "主页展示 1 幅立绘。原画用 0，个人图用 1 至 3，可选 完整 或 裁切 50 20",
                 "将徽章名或藏品名称换成 清空 可清除所选展位"]
        actions = []
        if origin := profile_editor.editor_origin():
            try:
                url = await asyncio.to_thread(profile_editor.issue_link, store, view, origin)
            except profile_editor.Unauthorized as exc:
                raise ValueError(str(exc)) from exc
            lines.insert(0, "打开编辑器后，在这个群里发送网页给出的授权命令。")
            if url.startswith("https://"):
                actions = [[Btn("网页编辑", url, action="url")]]
            else:
                lines.insert(1, url)
        await GroupReply("编辑主页", lines, actions, command_fallback=bool(actions)).send(sender)
        return
    owner, info, token = _edit_layout(store, view, args)
    command = f"/发布主页 {token}"
    slots = getattr(sender, "group_reply_slots", None)
    if (store.group(scope_for(view))["config"]["features"].get("image", True)
            and (not isinstance(slots, int) or slots >= 2)):
        with TemporaryDirectory(dir=store.root) as folder:
            path = Path(folder) / "preview.png"

            def build():
                picture = _picture(store, owner, info["art_layout"], scope=info["scope"], actor=info["actor"])
                with render.profile_image(store.root, info, picture) as image:
                    render.save_png(image, path)

            try:
                await asyncio.to_thread(build)
                await send_picture(sender, path, "主页预览")
            except (OSError, ValueError):
                log.warning("Could not render QQ profile preview", exc_info=True)
    names = [f"{i + 1}. {growth.BADGES[k][0]}" for i, k in enumerate(info["badges_layout"]) if k]
    selection = _featured_art(info["art_layout"])
    portrait = "主画框为空"
    if selection:
        display = f"立绘槽 {selection['slot']}" if selection.get("key") else "主页自定义立绘"
        portrait = f"主画框 · {display} · {selection['fit']}"
    await GroupReply("主页预览", [*names, portrait, command], [[Btn("发布主页", command, reply=True)]]).send(sender)


class LayoutConflict(ValueError):
    pass


def commit_layout(db, scope, actor, token, version, badges, art):
    changed = db.execute("""UPDATE growth_members SET badges_layout=?,art_layout=?,
        layout_version=layout_version+1,profile_version=profile_version+1
        WHERE scope=? AND actor=? AND layout_version=?""",
        (json.dumps(badges, ensure_ascii=False), json.dumps(art, ensure_ascii=False), scope, actor, version))
    if not changed.rowcount:
        raise LayoutConflict("主页布局已在另一端发布，请重新载入后编辑。")
    return receipts.record(db, scope, actor, "profile", token, "completed",
                           {"主页布局": "已发布", "查看方式": "/主页", "主页图片": "缓存由后台刷新"})


def publish(store, view, token):
    scope, actor = scope_for(view), identity_for(view)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        handle = receipts.find(db, scope, actor, "profile", token)
        if handle:
            return handle
        pending = db.execute("SELECT * FROM growth_edits WHERE scope=? AND actor=? AND token=? AND expires>=?",
                             (scope, actor, token, time.time())).fetchone()
        if not pending:
            raise ValueError("预览已过期或不属于本人")
        handle = commit_layout(db, scope, actor, token, pending["layout_version"],
                               json.loads(pending["badges"]), json.loads(pending["art"]))
        db.execute("DELETE FROM growth_edits WHERE scope=? AND actor=?", (scope, actor))
    schedule(store, scope, actor)
    return handle


def invalidate_art(store, owner, ident, slot, *, clear=False):
    affected = []
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("""SELECT m.scope,m.actor,m.art_layout FROM growth_members m
            JOIN identities i ON m.actor=i.identity WHERE i.target=?""", (owner,)).fetchall()
        for row in rows:
            scope, actor = row["scope"], row["actor"]
            layout = json.loads(row["art_layout"])
            positions = [pos for pos, item in enumerate(layout)
                         if item and item.get("key") == ident and item.get("slot") == slot]
            if not positions:
                continue
            if clear:
                for pos in positions:
                    layout[pos] = None
                db.execute("UPDATE growth_members SET art_layout=?,layout_version=layout_version+1 WHERE scope=? AND actor=?",
                           (json.dumps(layout), scope, actor))
                db.execute("DELETE FROM growth_edits WHERE scope=? AND actor=?", (scope, actor))
            growth.touch(db, scope, actor)
            affected.append((scope, actor))
    for scope, actor in affected:
        schedule(store, scope, actor)


async def _send_ranking(store, sender, title, rows):
    with TemporaryDirectory(dir=store.root) as folder:
        path = Path(folder) / "list.png"

        def build():
            with render.ranking_image(store.root, title, rows) as image:
                render.save_png(image, path)

        try:
            await asyncio.to_thread(build)
            return await send_picture(sender, path, title)
        except (OSError, ValueError):
            log.warning("Could not render QQ leaderboard", exc_info=True)
            return False


def scores(store, scope, category, persona):
    with store.db() as db:
        return score_rows(db, scope, category, persona)


def score_rows(db, scope, category, persona, *, public_field=None):
    """Share scoring with the read-only agent view, without changing command visibility."""
    columns = "actor,name,stat_visibility,balance,earned" if public_field else "*"
    members = {r["actor"]: dict(r) for r in db.execute(
        f"SELECT {columns} FROM growth_members WHERE scope=?", (scope,))
        if not public_field or growth.visibility(r)[public_field]}
    if category in ("余额", "累计"):
        field = "balance" if category == "余额" else "earned"
        result = [(actor, member[field], str(member[field]))
                  for actor, member in members.items() if member["earned"]]
    elif category == "好感":
        result = [(r["actor"], r["exp"], f"{r['exp']} EXP") for r in db.execute(
            "SELECT actor,exp FROM growth_bonds WHERE scope=? AND persona=?", (scope, persona)) if r["actor"] in members]
    else:
        rows = db.execute("SELECT actor,result,chance FROM growth_draws WHERE scope=? ORDER BY created,order_id",
                          (scope,))
        totals = {}
        for row in rows:
            actor = row["actor"]
            if public_field and actor not in members:
                continue
            items = json.loads(row["result"])
            if category == "收藏":
                seen = totals.setdefault(actor, {})
                for item in items:
                    seen.setdefault(collection.item_key(item), item["rarity"])
            else:
                total = totals.setdefault(actor, [0, 0, 0.0])
                total[0] += len(items)
                total[1] += sum(item["rarity"] >= 5 for item in items)
                total[2] += row["chance"] * len(items)
        if category == "收藏":
            weights = {3: 1, 4: 2, 5: 5, 6: 10}
            result = [(actor, sum(weights.get(rarity, 0) for rarity in cards.values()), f"{len(cards)} 种")
                      for actor, cards in totals.items()]
        else:
            result = [(actor, 100 * (hit + 3) / (expected + 3),
                       f"{n} 抽 · 命中 {hit} · 预期 {expected:.1f}")
                      for actor, (n, hit, expected) in totals.items() if n >= 50]
    result.sort(key=lambda row: (-row[1], row[0]))
    return [(actor, members.get(actor, {}), score, extra) for actor, score, extra in result]


async def rank(store, view, sender, args):
    parts = args.split()
    category = parts[0] if parts else "累计"
    if category in {"淫乱", "淫乱榜", "淫乱度"}:
        from . import growth_judge
        await growth_judge.rank(store, view, sender, " ".join(parts[1:]))
        return
    if category in {"狗托", "狗托榜", "托", "托榜"}:
        await _luck_rank(store, view, sender, " ".join(parts[1:]))
        return
    if category not in RANKS:
        raise ValueError("请选择 余额、累计、好感、收藏、好运、狗托 或 淫乱")
    page = int(parts[1]) if len(parts) > 1 else 1
    if page < 1:
        raise ValueError("页码至少为 1")
    scope, actor = scope_for(view), identity_for(view)
    config = store.group(scope)["config"]
    persona = parts[2] if len(parts) > 2 and category == "好感" else config["persona"]
    result = scores(store, scope, category, persona)
    first = (page - 1) * 8
    rows = []
    title = f"{RANKS[category]} · {page} 页"
    own = next((index for index, row in enumerate(result, 1) if row[0] == actor), None)
    for position, (_, member, score, extra) in enumerate(result[first:first+8], first + 1):
        name, avatar = member.get("name") or "群成员", member.get("avatar") or ""
        value = (f"{score:.1f} · {extra}" if category == "好运" else
                 f"{score} 分 · {extra}" if category == "收藏" else extra)
        rows.append((position, name, avatar, value))
    buttons = []
    if category in RANK_SWITCH_CATEGORIES:
        buttons = [[Btn(f"{other}榜", f"/群榜 {other}", reply=True)
                    for other in RANK_SWITCH_CATEGORIES if other != category]]
    if config["features"].get("judge"):
        buttons.append([Btn("淫乱榜", "/淫乱榜", reply=True)])
    message = f"你的本群排名为第 {own} 位" if own is not None else "你暂未上榜"
    await _present_rank(store, sender, config, title, rows, message, buttons)


async def _luck_rank(store, view, sender, arg):
    from lucima_bridge import client
    from lucima_bridge.luck import member_tag

    if not client.enabled():
        await GroupReply("星陨狗托榜", ["本机器人暂未启用璐茜玛服务。"]).send(sender)
        return
    actor = (view.platform, str(view.self_id), str(view.user_id), str(view.message_id), str(view.group_id))
    response = await client.request_lucima(actor, "luck_board", arg)
    board = response.get("board")
    if not board:
        await GroupReply("星陨狗托榜", [response.get("message") or "榜单暂不可用。"]).send(sender)
        return

    scope = scope_for(view)
    tags = {entry["tag"] for entry in board["rows"]}
    profiles = {}
    if tags:
        with store.db() as db:
            for member in db.execute("SELECT actor,name,avatar FROM growth_members WHERE scope=?", (scope,)):
                try:
                    user_id = json.loads(member["actor"])[-1]
                except (TypeError, ValueError, IndexError, KeyError):
                    continue
                if _actor(view, user_id) != member["actor"]:
                    continue
                tag = member_tag(actor[0], actor[1], actor[4], user_id)
                if tag in tags:
                    profiles[tag] = (member["name"] or "群成员", member["avatar"] or "")
    rows = []
    for entry in board["rows"]:
        name, avatar = profiles.get(entry["tag"], ("群成员", ""))
        rows.append((entry["rank"], name, avatar, f"好运分 {entry['score'] / 100:.2f}"))
    page, pages = board["page"], board["pages"]
    buttons = [[Btn("加入并同步", "/狗托榜 加入", reply=True), Btn("刷新", "/狗托榜 刷新", reply=True),
                Btn("退出", "/狗托榜 退出", reply=True)]]
    navigation = [Btn(label, f"/狗托榜 {target}", reply=True)
                  for label, target in (("上一页", page - 1), ("下一页", page + 1)) if 1 <= target <= pages]
    if navigation:
        buttons.append(navigation)
    title = f"星陨狗托榜 · {page}/{pages} 页"
    message = (f"{board['own']}。每周三 08:00 起往前六周至今，至少 {board['minimum']} 抽。"
               "按卡池概率和保底计算好运百分位。\n加入即同步并保存当前账号抽卡记录，在本群显示昵称、头像与分数。")
    await _present_rank(store, sender, store.group(scope)["config"], title, rows, message, buttons)


async def _present_rank(store, sender, config, title, rows, message, buttons):
    slots = getattr(sender, "group_reply_slots", None)
    if (rows and config["features"].get("image", True)
            and (not isinstance(slots, int) or slots >= 2)
            and await _send_ranking(store, sender, title, rows)):
        await GroupReply(message, rows=buttons, command_fallback=bool(buttons)).send(sender)
        return
    lines = [f"{number}. {name} · {value}" for number, name, _, value in rows] or ["本页暂无上榜记录"]
    await GroupReply(title, [*lines, message], buttons, command_fallback=bool(buttons)).send(sender)

