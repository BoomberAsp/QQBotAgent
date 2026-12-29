"""Commands for group growth; platform IDs and prices are supplied by the service."""
import asyncio
import io
import json
import logging
import re

from lib.button_spec import Btn

from . import group_growth as growth, growth_gacha, growth_collection as collection, growth_profiles as profiles
from . import growth_receipts as receipts, growth_render as render
from .group_reply import GroupReply
from .group_state import identity_for, scope_for
from .outbound import OutImage, SendFailed

log = logging.getLogger(__name__)


def draw_lines(record):
    items = json.loads(record["result"])
    lines = [f"{record['pool']} · {len(items)} 抽 · 消耗 {record['cost']} 群币"]
    lines += [f"★{item['rarity']} {item['name']} · {'羁绊' if item['kind'] == 'bond' else '角色'}"
              for item in items]
    return lines


async def recruit(view, sender, store, pool, up, count, *, confirm=False, token=""):
    scope, actor = scope_for(view), identity_for(view)
    order = ("offer:" + token) if token else ("event:" + view.message_id)
    record = growth.existing_draw(store, scope, actor, order) if not confirm else None
    if not record:
        growth._allow_draw(store.group(scope)["config"])
        expected = growth.confirm_offer(store, scope, actor, token) if token else None
        if expected:
            pool, up, count = expected["pool"], expected["up"], expected["count"]
        if up:
            from tools.name_resolver import get_resolver
            up = get_resolver().resolve_character(up) or up
        banner = await asyncio.to_thread(growth_gacha.snapshot, store, pool, up)
        if not confirm:
            store.identity(view)
            try:
                record = growth.draw(store, scope, actor, order, banner, count, expected=expected)
            except growth.DrawQuoteRequired:
                confirm = True
        if confirm:
            ident, cost, balance = growth.offer(store, scope, actor, banner, count, replaced=token if expected else "")
            command = f"/确认抽卡 {ident}"
            title = f"{banner.pool} · {count} 抽"
            if expected:
                title += " · 请确认新报价"
            info = growth.profile(store, scope, actor)
            current = f"，当前 {balance} 群币" if info and info["wallet_label"] != "--" else ""
            lines = [f"需 {cost} 群币{current}", f"UP {banner.up}" if banner.up else "", command]
            handle = receipts.get_handle(store, scope, actor, "draw", "offer:" + ident)
            reply = GroupReply(title, [line for line in lines if line], [[Btn("确认抽卡", command, reply=True)]])
            return await receipts.send(store, handle, reply, sender)
    try:
        await asyncio.to_thread(collection.inventory, store, store.resolve(actor)["canonical"])
    except (OSError, ValueError):
        # The collection is rebuilt on the next access from the committed order.
        pass
    profiles.schedule(store, scope, actor)
    if store.group(scope)["config"]["features"].get("image", True):
        from tools.legacy_tools import play_gacha_animation_for_sender
        try:
            await play_gacha_animation_for_sender(sender, max(i["rarity"] for i in json.loads(record["result"])),
                                                  is_single=len(json.loads(record["result"])) == 1)
        except Exception:
            # Animation is optional; the receipt is always recoverable.
            pass
    handle = receipts.get_handle(store, scope, actor, "draw", order)
    if handle is None:
        with store.db() as db:
            # Replays can originate from orders committed before structured receipts.
            handle = receipts.record(db, scope, actor, "draw", order, "completed",
                                     {"卡池": record["pool"], "抽数": len(json.loads(record["result"])),
                                      "已扣群币": record["cost"], "查结果": "/抽卡记录"},
                                     when=record["created"])
    actions = [[Btn("我的仓库", "/收藏", reply=True), Btn("抽卡记录", "/抽卡记录", reply=True)]]
    reply = GroupReply("抽卡结果", draw_lines(record), actions, command_fallback=True)
    return await receipts.send(store, handle, reply, sender)


async def lookup_tool(nickname=""):
    from .group_runtime import current_group_run, get_store
    run = current_group_run.get()
    if not run or not run.valid():
        return "群主页查询只能在原群会话中进行。"
    await profiles.lookup(get_store(), run.growth_view, run.growth_sender, nickname)
    return "已向当前群发送查询结果或同名确认选项，请简短告知用户查看。"


async def recruit_tool(pool, count=1, up=""):
    from .group_runtime import current_group_run, get_store
    run = current_group_run.get()
    if not run or run.autonomous or not run.valid():
        return "请由群成员在原群明确召唤机器人发起抽卡。"
    store = get_store()
    try:
        outcome = await recruit(run.growth_view, run.growth_sender, store, pool, up, count, confirm=True)
    except ValueError as exc:
        receipts.record_rejection(store, run.growth_view, "draw", exc)
        return str(exc)
    if outcome == "sent":
        return "QQ 接口已确认发送抽卡预览，请用户核对币数并亲自确认。业务尚未扣币。"
    return "抽卡预览已建立，未确认送达。业务尚未扣币。"


def _collection_png(store, owner, label, page, pages, rows):
    characters, bonds = [], []
    for key, card, element in rows:
        if card["kind"] == "bond":
            bonds.append(card)
        else:
            icon, art = collection.portrait_sources(store, owner, key, card)
            characters.append((card, element, icon, art))
    with render.collection_image(label, page, pages, characters, bonds) as image, io.BytesIO() as buffer:
        image.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue()


async def _send_collection_picture(store, view, sender, owner, label, page, pages, rows):
    if view.is_group:
        if not store.group(scope_for(view))["config"]["features"].get("image", True):
            return False
        slots = getattr(sender, "group_reply_slots", None)
        if isinstance(slots, int) and slots < 2:
            return False
        send = getattr(sender, "send_group_reply_image", None)
    else:
        send = getattr(sender, "send_media_confirmed", None) or getattr(sender, "send_image", None)
    if send is None:
        return False
    try:
        data = await asyncio.to_thread(_collection_png, store, owner, label, page, pages, rows)
        result = await send(OutImage(label="我的仓库", data=data))
        return result in ("sent", None)
    except (OSError, ValueError, RuntimeError, SendFailed):
        log.warning("Could not send QQ collection snapshot", exc_info=True)
        return False


async def collection_command(store, view, sender, command, text):
    scope = scope_for(view)
    owner = store.identity(view)["canonical"]

    async def reply(message):
        if view.is_group:
            await message.send(sender)
        else:
            await sender.send_text(message.plain())
    words = text.split()
    if command == "/收藏" and (not words or words[0] in {"列表", "角色", "羁绊"}):
        entries = await asyncio.to_thread(collection.inventory, store, owner)
        category = words[0] if words else "列表"
        kind = {"角色": "character", "羁绊": "bond"}.get(category)
        page = int(words[1]) if len(words) > 1 else 1
        rarity = int(words[2]) if len(words) > 2 else 0
        if page < 1 or rarity not in (0, 3, 4, 5, 6):
            raise ValueError("页码至少为 1，星级可选 3 至 6")
        entries = [(key, card) for key, card in entries.items()
                   if (not kind or card["kind"] == kind) and (not rarity or card["rarity"] == rarity)]
        ordered = await asyncio.to_thread(collection.sorted_entries, entries)
        page_size = 24
        pages = max(1, (len(ordered) + page_size - 1) // page_size)
        page = min(page, pages)
        first = (page - 1) * page_size
        rows = ordered[first:first + page_size]
        label = "全部" if category == "列表" else category
        if rarity:
            label += f" · {rarity} 星"
        guide = "发送 /收藏 藏品名称 查看详情"
        if rows and await _send_collection_picture(store, view, sender, owner, label, page, pages, rows):
            lines = [guide]
        elif rows:
            lines = [f"{card['name']} · {card['rarity']} 星 · {element or collection.KIND_LABELS[card['kind']]} ×{card['count']}"
                     for _, card, element in rows]
            lines.insert(0, guide)
        else:
            lines = ["本页没有收藏"]
        if view.is_group:
            suffix = f" {rarity}" if rarity else ""
            filters = [Btn(label, f"/收藏 {target} 1{suffix}", reply=True)
                       for target, label in (("列表", "全部"), ("角色", "角色"), ("羁绊", "羁绊"))
                       if target != category]
            links = [Btn(label, f"/收藏 {category} {target}{suffix}", reply=True)
                     for label, target in (("上一页", page - 1), ("下一页", page + 1))
                     if 1 <= target <= pages]
            links.append(Btn("返回主页", "/主页", reply=True))
            await reply(GroupReply(f"我的仓库 · {label} · {page}/{pages} 页", lines,
                                   [filters, links], command_fallback=True))
        else:
            lines.append("/收藏 列表|角色|羁绊 [页码] [星级]")
            await reply(GroupReply(f"我的仓库 · {label} · {page}/{pages} 页", lines))
        return
    if command == "/收藏编辑":
        match = re.fullmatch(r"(.+?)\s+([0-3])\s+(改名|封面|删除)(?:\s+(.+))?", text)
        if not match or (match[3] == "改名" and not match[4]):
            raise ValueError("用法 /收藏编辑 藏品名称 槽位 改名|封面|删除 [名称]")
        name, number, operation, new_name = match.groups()
        ident, _ = await asyncio.to_thread(collection.owned, store, owner, name)
        slot = int(number)
        await asyncio.to_thread(collection.set_variant, owner, ident, slot,
                                name=new_name if operation == "改名" else "",
                                cover=operation == "封面", delete=operation == "删除")
        profiles.invalidate_art(store, owner, ident, slot, clear=operation == "删除")
        await reply(GroupReply("立绘已更新"))
        return
    target, _, suffix = text.rpartition(" ")
    has_slot = target and suffix in ("0", "1", "2", "3")
    ident, card = await asyncio.to_thread(collection.owned, store, owner, target if has_slot else text)
    artwork = collection.variants(owner, ident)
    slot = int(suffix) if has_slot else artwork.get("cover", 0)
    if slot not in (0, 1, 2, 3):
        raise ValueError("请选择 0 至 3 号立绘槽位")
    pic = collection.image_for(store, owner, ident, card, slot) if card["kind"] == "character" else None
    if pic and (not view.is_group or store.group(scope)["config"]["features"].get("image", True)):
        await profiles.send_picture(sender, pic, card["name"], group=view.is_group)
    slots = [f"{i} · {entry['name']}" for i, entry in artwork.get("slots", {}).items()]
    lines = [f"{collection.KIND_LABELS[card['kind']]} · {card['rarity']} 星 · 持有 {card['count']} 张", "0 · 原图", *slots]
    await reply(GroupReply(card["name"], lines))


async def dispatch(view, sender, store, command, text):
    scope, actor = scope_for(view), identity_for(view)
    if command == "/群签到":
        award = growth.reward(store, view, "checkin")
        profiles.schedule(store, scope, actor)
        receipt = receipts.get_handle(store, scope, actor, "checkin", view.message_id)
        if not award:
            reply = GroupReply("本群签到暂未启用")
        elif award.get("coins") or award.get("exp"):
            lines = [f"群币 +{award['coins']} · 余额 {award['balance']}" if award["coins"] else "",
                     f"好感经验 +{award['exp']}" if award["exp"] else ""]
            if award.get("level_up"):
                lines.append(f"好感升至{award['level_up']}")
            reply = GroupReply("今日群签到成功", [line for line in lines if line])
        else:
            reply = GroupReply("今天已完成群签到")
        await receipts.send(store, receipt, reply, sender)
        return
    elif command == "/群币":
        with store.db() as db:
            db.execute("BEGIN")
            if not growth._config(db, scope).get("features", {}).get("wallet"):
                raise ValueError("本群未开启群币。")
            row = db.execute("SELECT balance,earned FROM growth_members WHERE scope=? AND actor=?",
                             (scope, actor)).fetchone()
        balance, earned = row or (0, 0)
        reply = GroupReply("我的群币", [f"余额 {balance} · 累计获得 {earned}"])
    elif command == "/群好感":
        persona = store.group(scope)["config"]["persona"]
        level, title, exp, following = growth.relationship(store, scope, actor, persona)
        lines = [f"{persona} · Lv{level} {title}", f"经验 {exp}"]
        if following is not None:
            lines[-1] += f" / {following}"
        reply = GroupReply("本群好感", lines)
    elif command == "/抽卡记录":
        records = growth.history(store, scope, actor, 3)
        lines = [" · ".join(draw_lines(record)) for record in records]
        reply = GroupReply("最近三笔抽卡", lines or ["还没有收藏抽卡记录"])
    elif command == "/确认抽卡":
        if not text:
            raise ValueError("请从抽卡预览获取确认指令")
        await recruit(view, sender, store, "", "", 0, token=text)
        return
    elif command == "/抽卡预览":
        parts = text.split(maxsplit=2)
        if len(parts) < 2 or parts[0] not in ("1", "10"):
            raise ValueError("用法 /抽卡预览 1|10 卡池 [UP角色]")
        await recruit(view, sender, store, parts[1], parts[2] if len(parts) == 3 else "",
                      int(parts[0]), confirm=True)
        return
    elif command == "/主页":
        await profiles.lookup(store, view, sender, text)
        return
    elif command == "/主页确认":
        await profiles.confirm_target(store, view, sender, text)
        return
    elif command == "/主页编辑":
        await profiles.preview_edit(store, view, sender, text)
        return
    elif command == "/主页授权":
        from . import profile_editor

        if not profile_editor.editor_origin():
            raise ValueError("网页版主页编辑器尚未配置。")
        try:
            await asyncio.to_thread(profile_editor.confirm_pair, store, view, text)
        except profile_editor.Unauthorized as exc:
            raise ValueError(str(exc)) from exc
        reply = GroupReply("网页已授权", ["回到显示配对码的浏览器即可编辑本群主页。"])
    elif command == "/发布主页":
        handle = profiles.publish(store, view, text)
        await receipts.send(store, handle, GroupReply("主页已发布", ["发送 /主页 查看"]), sender)
        return
    elif command in ("/淫乱榜", "/我的淫乱度", "/主页隐私"):
        from . import growth_judge
        if command == "/主页隐私":
            await growth_judge.privacy(store, view, sender, text)
        else:
            await growth_judge.rank(store, view, sender, text, personal_only=command == "/我的淫乱度")
        return
    elif command in ("/群榜", "/狗托榜"):
        await profiles.rank(store, view, sender, "狗托 " + text if command == "/狗托榜" else text)
        return
    elif command in ("/收藏", "/收藏编辑"):
        await collection_command(store, view, sender, command, text)
        return
    else:
        raise ValueError("未知群养成命令")
    await reply.send(sender)

