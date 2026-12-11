"""Member-owned img2img offers, paid extra quota, recoverable previews and saved art."""
import asyncio
import logging
import re
import secrets
import time
from pathlib import Path

from PIL import Image

from lib import media_gen
from lib.button_spec import Btn

from . import group_growth as growth, growth_collection as collection, growth_profiles as profiles
from . import growth_policy, growth_reference, growth_receipts as receipts
from .group_reply import GroupReply
from .group_state import identity_for, scope_for

log = logging.getLogger(__name__)
RUN_LIMIT = 180
LEASE = RUN_LIMIT + 60
PREVIEW_TTL = 2 * 86400
NEGATIVE = "低清晰度，脸部变形，身份变化，体型变化，肢体畸形，空洞和重复的背景，画面文字，水印"
_tasks = set()


def _quota_balance(db, scope, actor):
    row = db.execute("SELECT balance FROM growth_quota WHERE scope=? AND actor=? AND resource='image'",
                     (scope, actor)).fetchone()
    return row[0] if row else 0


def _capacity(store, scope, actor, owner):
    with store.db() as db:
        config = growth._config(db, scope)
        remaining, _ = growth_policy.usage(db, config, scope, actor, owner, str(growth_policy.day_at()))
        return _quota_balance(db, scope, actor), min(remaining.values())


def _available(config, *, purchase=False):
    flags = config.get("features", {})
    if config.get("status", "active") != "active" or not flags.get("image", True):
        raise ValueError("本群已关闭生图")
    if purchase and not flags.get("wallet"):
        raise ValueError("本群生图兑换需要开启群币")
    if not media_gen.is_image_available():
        raise ValueError("生图服务当前未配置")


class QuotaPriceChanged(ValueError):
    pass


class ImageQuotaRequired(ValueError):
    pass


def _image_navigation(label="开始生图"):
    return [Btn(label, "/生图 ", enter=False, reply=True), Btn("群商店", "/群商店", reply=True)]


def _quota_navigation(config):
    buttons = [Btn("群商店", "/群商店", reply=True)]
    if config.get("features", {}).get("wallet"):
        buttons.insert(0, Btn("兑换配额", "/兑换生图", reply=True))
    return buttons


def _image_guide(config):
    lines = [
        "文生图：发送 /生图 加画面描述，也可以说「帮我画一张雨夜书店」。",
        "参考图：上传或引用一张图片，再 @ 机器人说「把这张图改成雨夜」。",
        "收藏立绘：发 /立绘生成，再填写藏品名、参考槽位和场景。槽位 0 是原画。",
        "预览免费，点确认才使用 1 次生图配额。",
    ]
    rows = [[Btn("填写描述", "/生图 ", enter=False, reply=True),
             Btn("藏品生图", "/立绘生成 ", enter=False, reply=True)], _quota_navigation(config)]
    return GroupReply("群聊生图指引", lines, rows, command_fallback=True)


def _quota_offer(store, scope, actor, *, replaced="", authorize=None):
    token, now = secrets.token_urlsafe(10), time.time()
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if authorize:
            authorize(db)
        config = growth._config(db, scope)
        _available(config, purchase=True)
        price = growth_policy.group_prices(config)["image"]
        if replaced and db.execute("DELETE FROM growth_quota_offers WHERE id=? AND scope=? AND actor=?",
                                   (replaced, scope, actor)).rowcount:
            receipts.record(db, scope, actor, "quota", replaced, "superseded", {"原因": "配额价格已更新"})
        db.execute("DELETE FROM growth_quota_offers WHERE expires<?", (now - PREVIEW_TTL,))
        db.execute("INSERT INTO growth_quota_offers VALUES (?,?,?,?,?)", (token, scope, actor, price, now + 600))
        receipts.record(db, scope, actor, "quota", token, "waiting",
                        {"预计消耗群币": price, "追加生图配额": 1}, deadline=now + 600, when=now)
        return token, price, growth._member(db, scope, actor)["balance"]


def _charge(store, scope, actor, event, *, authorize=None, requote_hint="请重新发送 /兑换生图"):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if authorize:
            authorize(db)
        purchase = db.execute("SELECT amount FROM growth_ledger WHERE scope=? AND actor=? AND event=? AND kind='image'",
                              (scope, actor, event)).fetchone()
        if purchase:
            price = -purchase["amount"]
        else:
            config = growth._config(db, scope)
            _available(config, purchase=True)
            quoted = db.execute("SELECT price FROM growth_quota_offers WHERE id=? AND scope=? AND actor=? AND expires>=?",
                                (event, scope, actor, time.time())).fetchone()
            if not quoted:
                raise ValueError(f"配额报价已过期或不属于当前成员，{requote_hint}")
            price = growth_policy.group_prices(config)["image"]
            if quoted["price"] != price:
                raise QuotaPriceChanged("配额价格已更新，请确认新报价")
            if growth._member(db, scope, actor)["balance"] < price:
                raise ValueError(f"一次额外生图配额需 {price} 群币，余额不足")
            growth._wallet(db, scope, actor, event, "image", -price, time.time())
            _add_quota(db, scope, actor)
        receipts.record(db, scope, actor, "quota", event, "completed",
                        {"已扣群币": price, "追加生图配额": 1})
        return _quota_balance(db, scope, actor)


def _add_quota(db, scope, actor):
    db.execute("""INSERT INTO growth_quota VALUES (?,?,'image',1)
                  ON CONFLICT(scope,actor,resource) DO UPDATE SET balance=balance+1""", (scope, actor))


def _finish(store, ident, success):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM growth_media WHERE id=? AND state='running'", (ident,)).fetchone()
        if row:
            db.execute("UPDATE growth_media SET state=? WHERE id=?", ("ready" if success else "failed", ident))
            if not success:
                _add_quota(db, row["scope"], row["actor"])
            _job_receipt(db, row, "ready" if success else "failed")


def _job_receipt(db, job, state):
    if state == "running":
        return receipts.record(db, job["scope"], job["actor"], "image", job["id"], "running",
                               {"生图配额": "已预留 1 次"}, deadline=job["created"] + LEASE)
    if state == "failed":
        return receipts.record(db, job["scope"], job["actor"], "image", job["id"], "failed",
                               {"生图配额": "已返还预留的 1 次配额"})
    return receipts.record(db, job["scope"], job["actor"], "image", job["id"], "completed",
                           {"生图配额": "已使用 1 次", "预览": "已生成"},
                           deadline=job["created"] + PREVIEW_TTL)


def _valid_image(path):
    try:
        with Image.open(path) as image:
            if not 256 <= image.width <= 5000 or not 256 <= image.height <= 5000:
                return False
            image.verify()
        return True
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


def _recover(store):
    with store.db() as db:
        jobs = db.execute("SELECT id,path FROM growth_media WHERE state='running' AND created<?",
                          (time.time() - LEASE,)).fetchall()
        old = db.execute("SELECT id,path FROM growth_media WHERE state='ready' AND created<?",
                         (time.time() - PREVIEW_TTL,)).fetchall()
        db.executemany("UPDATE growth_media SET state='expired' WHERE id=?", [(job["id"],) for job in old])
    for job in jobs:
        _finish(store, job["id"], _valid_image(job["path"]))
        Path(job["path"]).with_suffix(".part.png").unlink(missing_ok=True)
    for job in old:
        Path(job["path"]).unlink(missing_ok=True)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        expired = db.execute("SELECT id,reference FROM growth_media_offers WHERE expires<? AND reference<>'' "
                             "AND id NOT IN (SELECT id FROM growth_media WHERE state='running')", (time.time(),)).fetchall()
        for offer in expired:
            growth_reference.path_for(store, offer["reference"]).unlink(missing_ok=True)
        db.executemany("UPDATE growth_media_offers SET reference='' WHERE id=?", [(row["id"],) for row in expired])
        unclaimed = db.execute("DELETE FROM growth_web_image_inputs WHERE expires<? RETURNING reference", (time.time(),)).fetchall()
        for row in unclaimed:
            growth_reference.path_for(store, row["reference"]).unlink(missing_ok=True)


def _offer_for(store, scope, actor, token):
    with store.db() as db:
        row = db.execute("SELECT * FROM growth_media_offers WHERE id=? AND scope=? AND actor=? AND expires>=?",
                         (token, scope, actor, time.time())).fetchone()
    if not row:
        raise ValueError("生图预览已过期或不属于当前成员")
    return dict(row)


def _job_for(store, scope, actor, job):
    with store.db() as db:
        row = db.execute("SELECT * FROM growth_media WHERE id=? AND scope=? AND actor=?",
                         (job, scope, actor)).fetchone()
    return dict(row) if row else None


def _reference(store, owner, item, slot):
    card = collection.owned(store, owner, item)[1]
    path = collection.image_for(store, owner, item, card, slot)
    if not path:
        raise ValueError("参考立绘暂不可用")
    return card, path


async def _expand(text, *, anchored=True, standalone=False):
    try:
        if standalone:
            from lib.model_router import ModelRouter
            router = ModelRouter()
        else:
            from .turn import _model_router as router
        response = await asyncio.wait_for(router.flash_client.chat_completion(
            message=text[:700],
            history=[{"role": "system", "content": (
                "把用户提供的创作想法扩写为 160 字内的中文插画场景描述。"
                "保留原主题。具体描写前景、中景、远景、材质、光源、镜头和动作。只输出描述。"
                + ("以参考图中的主体和场景为准，分别描述用户要求保留的特征和要修改的元素。"
                   "对人物默认保留身份、五官比例、体型和标志特征。仅在用户明确要求时改变。" if anchored else ""))}],
            timeout_set=10,
            purpose="growth_art_prompt",
        ), 12)
        output = response.strip()
        if output and not output.startswith(("思考超时", "响应超时", "请求失败", "发生错误", "请求出错",
                                               "调用DeepSeek API时出错")):
            return output[:1000]
    except (AttributeError, RuntimeError, ValueError, KeyError, IndexError, TypeError, TimeoutError, OSError):
        pass
    return (text[:700] + "。采用有叙事感的镜头，补足符合主题的前景细节、明确的中景主体和有空间层次的远景。"
            "通过环境反光和清晰主光分开人物及背景，刻画丰富自然的材质。")


def _prompt(name, expanded):
    return (f"根据输入立绘创作同一角色「{name}」的全新竖版高质量立绘或剧情 CG。"
            "忠实保留参考图的面部轮廓、五官比例、发型发色、身体比例、身份特征和标志配饰。"
            "用户要求的场景和服饰变化限于可变元素。主体脸部清晰且肢体完整。"
            "背景具有清晰的景深、材质和环境光，画面无文字。场景与画面要求为\n" + expanded)


def _reserve(store, scope, actor, offer, owner, *, authorize=None):
    now = time.time()
    day = str(growth_policy.day_at(now))
    output = collection.user_home(owner) / "collection" / "previews" / (offer["id"] + ".png")
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if authorize:
            authorize(db)
        row = db.execute("SELECT * FROM growth_media WHERE id=?", (offer["id"],)).fetchone()
        if row:
            if (row["scope"], row["actor"], row["owner"]) != (scope, actor, owner):
                raise ValueError("生图作业不属于当前成员")
            return dict(row), False
        current = db.execute("""SELECT * FROM growth_media_offers
            WHERE id=? AND scope=? AND actor=? AND expires>=?""", (offer["id"], scope, actor, now)).fetchone()
        if not current or dict(current) != offer:
            raise ValueError("预览已变更，请重新确认")
        config = growth._config(db, scope)
        _available(config)
        remaining, concurrency = growth_policy.usage(db, config, scope, actor, owner, day)
        for target, quota in remaining.items():
            if not quota:
                raise ValueError(f"今天已达到{target}的生图上限")
        busy = db.execute("SELECT count(*) FROM growth_media WHERE state='running'").fetchone()[0]
        if busy >= concurrency:
            raise ValueError("生图队列已满，请稍后重新确认")
        if not db.execute("UPDATE growth_quota SET balance=balance-1 WHERE scope=? AND actor=? AND resource='image' AND balance>0",
                          (scope, actor)).rowcount:
            raise ImageQuotaRequired("没有可用生图配额，请先兑换后再确认这份预览")
        db.execute("INSERT INTO growth_media VALUES (?,?,?,?,?,?,?,?,?)",
                   (offer["id"], scope, actor, owner, day, "running", str(output), offer["item"], now))
        job = db.execute("SELECT * FROM growth_media WHERE id=?", (offer["id"],)).fetchone()
        _job_receipt(db, job, "running")
        return dict(job), True


async def _generate(store, job, label, expanded, reference, temporary_reference=None):
    output = Path(job["path"])
    temporary = output.with_suffix(".part.png")
    success = False
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        if temporary_reference:
            prompt = ("以参考图为基础，按用户描述调整画面。保留用户指定的主体特征和构图，"
                      "依照描述改动指定元素，补足前景、中景、远景的层次和光线。\n" + expanded)
        else:
            prompt = _prompt(label, expanded) if reference else expanded
        produced = await asyncio.wait_for(media_gen.generate_image(
            prompt, out_path=str(temporary), reference_image_path=str(reference) if reference else None,
            require_reference=bool(reference), negative_prompt=NEGATIVE, size="1024*1536",
        ), RUN_LIMIT)
        if produced and await asyncio.to_thread(_valid_image, temporary):
            temporary.replace(output)
            success = True
    except (OSError, RuntimeError, ValueError, TimeoutError):
        log.warning("QQ collection generation failed", exc_info=True)
    finally:
        temporary.unlink(missing_ok=True)
        _finish(store, job["id"], success)
        if temporary_reference:
            temporary_reference.unlink(missing_ok=True)


def _savable_card(store, owner, job):
    if job["owner"] != owner or job["state"] != "ready" or not job["item"]:
        raise ValueError("这个作业还没有可保存的预览")
    if time.time() - job["created"] > PREVIEW_TTL:
        raise ValueError("预览已过期")
    if not Path(job["path"]).is_file():
        raise ValueError("预览原图暂不可用")
    return collection.owned(store, owner, job["item"])[1]


def _save(store, scope, actor, owner, job, slot, replace, revision=""):
    card = _savable_card(store, owner, job)
    collection.set_variant(owner, job["item"], slot, source=job["path"],
                           name=f"{card['name']} CG", allow_replace=replace, expected_revision=revision)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        growth._badge(db, scope, actor, "art", time.time(), job["id"])


def _create_offer(store, scope, actor, prompt, *, item="", slot=0, reference="", authorize=None):
    token, now = secrets.token_urlsafe(10), time.time()
    deadline = now + 900
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if authorize:
            authorize(db)
        _available(growth._config(db, scope))
        db.execute("DELETE FROM growth_media_offers WHERE expires<? AND reference=''", (now - PREVIEW_TTL,))
        db.execute("INSERT INTO growth_media_offers VALUES (?,?,?,?,?,?,?,?)",
                   (token, scope, actor, item, slot, prompt, deadline, reference))
        handle = receipts.record(db, scope, actor, "image", token, "waiting",
                                 {"预览": "等待本人确认", "生图配额": "尚未预留"}, deadline=deadline)
    return token, handle


def _launch(store, job, prompt, reference=None, *, label="参考图主体", temporary_reference=None):
    task = asyncio.create_task(_generate(store, job, label, prompt, reference, temporary_reference=temporary_reference))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _cancel_offer(store, scope, actor, token, *, authorize=None):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if authorize:
            authorize(db)
        if db.execute("SELECT 1 FROM growth_media WHERE id=? AND scope=? AND actor=?", (token, scope, actor)).fetchone():
            raise ValueError("这个生图作业已经提交")
        row = db.execute("DELETE FROM growth_media_offers WHERE id=? AND scope=? AND actor=? AND expires>=? "
                         "RETURNING reference", (token, scope, actor, time.time())).fetchone()
        if not row:
            raise ValueError("生图预览已过期或不属于当前成员")
        handle = receipts.record(db, scope, actor, "image", token, "cancelled", {"预览": "已取消"})
    if row["reference"]:
        growth_reference.path_for(store, row["reference"]).unlink(missing_ok=True)
    return handle


async def dispatch(view, sender, store, command, text):
    scope, actor = scope_for(view), identity_for(view)
    owner = store.identity(view)["canonical"]
    _recover(store)
    if command == "/群商店":
        config = store.group(scope)["config"]
        prices = growth_policy.group_prices(config)
        balance, remaining = _capacity(store, scope, actor, owner)
        lines = [f"兑换 1 次生图配额需 {prices['image']} 群币",
                 f"已兑换 {balance} 次 · 今日限额还剩 {remaining} 次",
                 " · ".join(f"{pool} {price} 币/抽" for pool, price in prices["draw"].items())]
        rows = []
        try:
            _available(config)
        except ValueError as exc:
            lines.append(str(exc))
        else:
            buttons = [Btn("生图指引", "/生图", reply=True),
                       Btn("藏品生图", "/立绘生成 ", enter=False, reply=True)]
            if config.get("features", {}).get("wallet"):
                buttons.insert(0, Btn("兑换配额", "/兑换生图", reply=True))
            else:
                lines.append("本群尚未开启群币，暂时无法兑换配额。")
            rows.append(buttons)
        await GroupReply("群商店", lines, rows, command_fallback=True).send(sender)
        return
    if command == "/兑换生图":
        before, _, token = text.strip().partition(" ")
        if before not in ("", "确认"):
            raise ValueError("请发 /兑换生图 获取报价，或点击报价上的确认按钮")
        changed = False
        if token:
            try:
                balance = _charge(store, scope, actor, token.strip())
            except QuotaPriceChanged:
                changed = True
            else:
                profiles.schedule(store, scope, actor)
                handle = receipts.get_handle(store, scope, actor, "quota", token.strip())
                reply = GroupReply("兑换成功", [f"当前已兑换配额 {balance} 次"],
                                   [_image_navigation()], command_fallback=True)
                await receipts.send(store, handle, reply, sender)
                return
        token, price, balance = _quota_offer(store, scope, actor, replaced=token.strip() if changed else "")
        confirm = f"/兑换生图 确认 {token}"
        handle = receipts.get_handle(store, scope, actor, "quota", token)
        title = "配额价格已更新，请确认新报价" if changed else "兑换生图配额"
        reply = GroupReply(title, [f"兑换 1 次需 {price} 群币 · 当前余额 {balance}"],
                           [[Btn("确认兑换", confirm, reply=True), Btn("群商店", "/群商店", reply=True)]],
                           command_fallback=True)
        await receipts.send(store, handle, reply, sender)
        return
    if command in ("/立绘生成", "/生图"):
        config = store.group(scope)["config"]
        _available(config)
        card_id, slot, brief = "", 0, text.strip()
        if not brief:
            await _image_guide(config).send(sender)
            return
        if command == "/立绘生成":
            terms = text.split(maxsplit=2)
            if len(terms) != 3 or terms[1] not in ("0", "1", "2", "3"):
                raise ValueError("用法 /立绘生成 藏品名称 参考槽位 场景描述。0 为原画")
            card_id, card = await asyncio.to_thread(collection.owned, store, owner, terms[0])
            slot, brief = int(terms[1]), terms[2]
            if not collection.image_for(store, owner, card_id, card, slot):
                raise ValueError("参考立绘暂不可用")
        reference = await growth_reference.capture(store, view, brief) if command == "/生图" else ""
        try:
            expanded = await _expand(brief, anchored=bool(card_id or reference))
            token, handle = _create_offer(store, scope, actor, expanded, item=card_id, slot=slot, reference=reference)
        except BaseException:
            if reference:
                growth_reference.path_for(store, reference).unlink(missing_ok=True)
            raise
        await _preview(store, handle, sender, token, expanded, scope, actor, owner, item=card_id, reference=reference)
        return
    if command == "/取消生图":
        handle = _cancel_offer(store, scope, actor, text.strip())
        await receipts.send(store, handle, GroupReply("已取消生图预览"), sender)
        return
    if command in ("/立绘改词", "/确认生图"):
        terms = text.split(maxsplit=1)
        if not terms:
            raise ValueError("请提供生图预览编号")
        token = terms[0]
        if command == "/立绘改词":
            if len(terms) != 2:
                raise ValueError("用法 /立绘改词 预览编号 新提示词")
            _available(store.group(scope)["config"])
            offer = _offer_for(store, scope, actor, token)
            expanded = await _expand(terms[1], anchored=bool(offer["item"] or offer["reference"]))
            updated = secrets.token_urlsafe(10)
            deadline = time.time() + 900
            with store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM growth_media WHERE id=?", (token,)).fetchone():
                    raise ValueError("该作业已提交，请发起新的预览")
                if not db.execute("""UPDATE growth_media_offers SET id=?,prompt=?,expires=?
                    WHERE id=? AND scope=? AND actor=? AND expires>=?""",
                    (updated, expanded, deadline, token, scope, actor, time.time())).rowcount:
                    raise ValueError("这份生图预览已被更新")
                receipts.record(db, scope, actor, "image", token, "superseded",
                                {"预览": "提示词已更新，请使用新版预览"})
                handle = receipts.record(db, scope, actor, "image", updated, "waiting",
                                         {"预览": "等待本人确认", "生图配额": "尚未预留"}, deadline=deadline)
            await _preview(store, handle, sender, updated, expanded, scope, actor, owner,
                           item=offer["item"], reference=offer["reference"])
            return
        job = _job_for(store, scope, actor, token)
        if job:
            await _deliver(store, sender, job)
            return
        offer = _offer_for(store, scope, actor, token)
        card, reference, own_input = ({}, None, None)
        if offer["item"]:
            card, reference = await asyncio.to_thread(_reference, store, owner, offer["item"], offer["slot"])
        if offer["reference"]:
            reference = own_input = growth_reference.path_for(store, offer["reference"])
            if not reference.is_file():
                raise ValueError("参考图暂不可用，请重新上传并发起预览")
        try:
            job, fresh = _reserve(store, scope, actor, offer, owner)
        except ImageQuotaRequired as exc:
            rows = [_quota_navigation(store.group(scope)["config"])]
            reply = GroupReply("暂时无法生图", [str(exc)], rows, command_fallback=True)
            await receipts.reject(store, view, "image", reply, sender, exc)
            return
        if fresh:
            _launch(store, job, offer["prompt"], reference, label=card.get("name", "参考图主体"),
                    temporary_reference=own_input)
        await _deliver(store, sender, job)
        return
    terms = text.split()
    if not terms:
        raise ValueError("请提供生图作业编号")
    job = _job_for(store, scope, actor, terms[0])
    if not job:
        raise ValueError("没有找到本人的生图作业")
    if command == "/立绘结果":
        await _deliver(store, sender, job)
    elif command == "/保存立绘":
        token = job["id"]
        if len(terms) == 1:
            card = await asyncio.to_thread(_savable_card, store, owner, job)
            artwork = await asyncio.to_thread(collection.variants, owner, job["item"])
            slots = artwork.get("slots", {})
            lines = [f"{number} 号槽 · {slots.get(str(number), {}).get('name') or '空'}"
                     for number in (1, 2, 3)]
            buttons = [Btn(f"选{number}号槽", f"/保存立绘 {token} {number}", reply=True)
                       for number in (1, 2, 3)]
            await GroupReply(f"保存 {card['name']}", lines, [buttons], command_fallback=True).send(sender)
            return
        if (len(terms) > 4 or terms[1] not in ("1", "2", "3")
                or (len(terms) >= 3 and terms[2] != "替换")
                or (len(terms) == 4 and not re.fullmatch(r"[a-f0-9]{16}", terms[3]))):
            raise ValueError("用法 /保存立绘 作业编号 [槽位] [替换]")
        slot = int(terms[1])
        replace = len(terms) >= 3
        revision = terms[3] if len(terms) == 4 else ""
        try:
            await asyncio.to_thread(_save, store, scope, actor, owner, job, slot, replace, revision)
        except collection.SlotOccupied as exc:
            confirmation = f"/保存立绘 {token} {slot} 替换 {exc.revision}"
            await GroupReply("确认替换立绘", [f"{slot} 号槽已有作品，确认后会替换当前作品。"],
                             [[Btn("确认替换", confirmation, reply=True)]],
                             command_fallback=True).send(sender)
            return
        profiles.invalidate_art(store, owner, job["item"], slot)
        profiles.schedule(store, scope, actor)
        await GroupReply("立绘已保存", [f"已存入 {job['item']} 的 {slot} 号槽位"],
                         [[Btn("我的仓库", "/收藏", reply=True)]], command_fallback=True).send(sender)
    else:
        raise ValueError("未知生图命令")


async def _preview(store, handle, sender, token, prompt, scope, actor, owner, *, item="", reference=""):
    confirm, edit, cancel = f"/确认生图 {token}", f"/立绘改词 {token} ", f"/取消生图 {token}"
    balance, remaining = _capacity(store, scope, actor, owner)
    if item:
        source = "收藏立绘"
    elif reference:
        source = "引用原图" if reference.startswith("quote-") else "本轮上传的图片"
    else:
        source = "文生图"
    lines = [f"参考来源 · {source}", prompt,
             f"确认使用 1 次配额 · 已兑换 {balance} 次 · 今日限额还剩 {remaining} 次"]
    config = store.group(scope)["config"]
    if balance == 0:
        if config.get("features", {}).get("wallet"):
            lines.append("配额不足。兑换后回到这张预览卡确认。")
        else:
            lines.append("当前没有配额，本群尚未开启群币。")
    rows = [[Btn("确认生图", confirm, reply=True), Btn("修改描述", edit, enter=False, reply=True),
             Btn("取消", cancel, reply=True)],
            _quota_navigation(config) if balance == 0 else [Btn("群商店", "/群商店", reply=True)]]
    lines.append(f"如需修改描述，发送 {edit}<新描述>。")
    reply = GroupReply("生图预览", lines, rows, command_fallback=True)
    await receipts.send(store, handle, reply, sender)


async def _deliver(store, sender, job):
    token = job["id"]
    # Read the current phase before attaching a delivery attempt. A late queued
    # message may not update a receipt that has already moved to a final phase.
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT * FROM growth_media WHERE id=? AND scope=? AND actor=?",
                         (token, job["scope"], job["actor"])).fetchone()
        if job is None:
            return
        state = job["state"]
        handle = _job_receipt(db, job, state)
    if state == "failed":
        lines = ["已返还预留配额。重新图生图时，请再次上传或引用原图。"]
        reply = GroupReply("生成未完成", lines, [_image_navigation("重新生图")], command_fallback=True)
    elif state == "running":
        reply = GroupReply("生图已排队", rows=[[Btn("查看进度", f"/立绘结果 {token}", reply=True)]],
                           command_fallback=True)
    elif state == "expired" or time.time() - job["created"] > PREVIEW_TTL:
        await GroupReply("预览已过期", ["可以重新发起生图。"],
                         [_image_navigation()], command_fallback=True).send(sender)
        return
    else:
        if store.group(job["scope"])["config"]["features"].get("image", True):
            outcome = await profiles.send_picture_status(sender, job["path"], "立绘预览")
            receipts.delivered(store, handle, outcome, image=True)
        buttons = [Btn("查看结果", f"/立绘结果 {token}", reply=True)]
        if job["item"]:
            buttons.insert(0, Btn("保存立绘", f"/保存立绘 {token}", reply=True))
        reply = GroupReply("图片已生成", rows=[buttons, _image_navigation("再画一张")], command_fallback=True)
    await receipts.send(store, handle, reply, sender)

