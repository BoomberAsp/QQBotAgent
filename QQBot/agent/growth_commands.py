"""Commands for group growth; platform IDs and prices are supplied by the service."""
import asyncio
import json

from lib.button_spec import Btn

from . import group_growth as growth, growth_gacha, growth_collection as collection, growth_profiles as profiles
from . import growth_receipts as receipts
from .group_reply import GroupReply
from .group_state import identity_for, scope_for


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
        if confirm:
            ident, cost, balance = growth.offer(store, scope, actor, banner, count)
            command = f"/确认抽卡 {ident}"
            title = f"{banner.pool} · {count} 抽"
            lines = [f"需 {cost} 群币，当前 {balance} 群币", f"UP {banner.up}" if banner.up else "", command]
            handle = receipts.get_handle(store, scope, actor, "draw", "offer:" + ident)
            reply = GroupReply(title, [line for line in lines if line], [[Btn("确认抽卡", command, reply=True)]])
            return await receipts.send(store, handle, reply, sender)
        store.identity(view)
        record = growth.draw(store, scope, actor, order, banner, count, expected=expected)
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
        entries.sort(key=lambda row: (-row[1]["rarity"], row[1]["name"]))
        page_size = 12
        pages = max(1, (len(entries) + page_size - 1) // page_size)
        page = min(page, pages)
        first = (page - 1) * page_size
        lines = [f"{ident} · ★{card['rarity']} {card['name']} ×{card['count']}"
                 for ident, card in entries[first:first + page_size]] or ["本页没有收藏"]
        if view.is_group:
            suffix = f" {rarity}" if rarity else ""
            filters = [Btn(label, f"/收藏 {target} 1{suffix}", reply=True)
                       for target, label in (("列表", "全部"), ("角色", "角色"), ("羁绊", "羁绊"))
                       if target != category]
            links = [Btn(label, f"/收藏 {category} {target}{suffix}", reply=True)
                     for label, target in (("上一页", page - 1), ("下一页", page + 1))
                     if 1 <= target <= pages]
            links.append(Btn("返回主页", "/主页", reply=True))
            await reply(GroupReply(f"个人收藏 · {page}/{pages} 页", lines,
                                   [filters, links], command_fallback=True))
        else:
            lines.append("/收藏 列表|角色|羁绊 [页码] [星级]")
            await reply(GroupReply(f"个人收藏 · {page}/{pages} 页", lines))
        return
    if not text:
        raise ValueError("请从 /收藏 列表选择收藏编号")
    parts = text.split(maxsplit=3)
    if command == "/收藏":
        target, _, suffix = text.rpartition(" ")
        parts = [target, suffix] if target and suffix in ("0", "1", "2", "3") else [text]
    ident, card = await asyncio.to_thread(collection.owned, store, owner, parts[0])
    artwork = collection.variants(owner, ident)
    slot = int(parts[1]) if len(parts) > 1 else artwork.get("cover", 0)
    if command == "/收藏编辑":
        operations = {"改名", "封面", "删除"}
        if len(parts) < 3 or parts[2] not in operations or parts[2] == "改名" and len(parts) < 4:
            raise ValueError("用法 /收藏编辑 收藏编号 槽位 改名|封面|删除 [名称]")
        await asyncio.to_thread(collection.set_variant, owner, ident, slot,
                                name=parts[3] if parts[2] == "改名" else "",
                                cover=parts[2] == "封面", delete=parts[2] == "删除")
        profiles.invalidate_art(store, owner, ident, slot, clear=parts[2] == "删除")
        await reply(GroupReply("立绘已更新"))
        return
    if slot not in (0, 1, 2, 3):
        raise ValueError("请选择 0 至 3 号立绘槽位")
    pic = collection.image_for(store, owner, ident, card, slot)
    if pic and (not view.is_group or store.group(scope)["config"]["features"].get("image", True)):
        await profiles.send_picture(sender, pic, card["name"], group=view.is_group)
    slots = [f"{i} · {entry['name']}" for i, entry in artwork.get("slots", {}).items()]
    lines = [f"{ident} · ★{card['rarity']} · 持有 {card['count']} 张", "0 · 原画", *slots]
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
            reply = GroupReply("今日签到成功", [line for line in lines if line])
        else:
            reply = GroupReply("今天已经签到")
        await receipts.send(store, receipt, reply, sender)
        return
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
    elif command == "/发布主页":
        handle = profiles.publish(store, view, text)
        await receipts.send(store, handle, GroupReply("主页已发布", ["发送 /主页 查看"]), sender)
        return
    elif command == "/群榜":
        await profiles.rank(store, view, sender, text)
        return
    elif command in ("/收藏", "/收藏编辑"):
        await collection_command(store, view, sender, command, text)
        return
    else:
        raise ValueError("未知群养成命令")
    await reply.send(sender)

