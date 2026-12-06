"""Member-owned img2img offers, paid extra quota, recoverable previews and saved art."""
import asyncio
import logging
import os
import re
import secrets
import time
from datetime import datetime
from pathlib import Path

from PIL import Image

from lib import media_gen
from lib.button_spec import Btn

from . import group_growth as growth, growth_collection as collection, growth_profiles as profiles
from . import growth_receipts as receipts
from .group_reply import GroupReply
from .group_state import identity_for, scope_for

log = logging.getLogger(__name__)
RUN_LIMIT = 180
LEASE = RUN_LIMIT + 60
PREVIEW_TTL = 2 * 86400
NEGATIVE = "低清晰度，脸部变形，身份变化，体型变化，肢体畸形，空洞和重复的背景，画面文字，水印"
_tasks = set()


def _positive(text, default):
    try:
        return max(1, int(os.environ.get(text, default)))
    except ValueError:
        return default


def _price():
    return _positive("GROWTH_IMAGE_PRICE", 35)


def _available(config, *, purchase=False):
    flags = config.get("features", {})
    if config.get("status", "active") != "active" or not flags.get("image", True):
        raise ValueError("本群已关闭生图")
    if purchase and not flags.get("wallet"):
        raise ValueError("本群生图兑换需要开启群币")
    if not media_gen.is_image_available():
        raise ValueError("生图服务当前未配置")


def _charge(store, scope, actor, event):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        purchase = db.execute("SELECT amount FROM growth_ledger WHERE scope=? AND actor=? AND event=? AND kind='image'",
                              (scope, actor, event)).fetchone()
        if purchase:
            price = -purchase["amount"]
        else:
            _available(growth._config(db, scope), purchase=True)
            price = _price()
            if growth._member(db, scope, actor)["balance"] < price:
                raise ValueError(f"一次额外生图配额需 {price} 群币，余额不足")
            growth._wallet(db, scope, actor, event, "image", -price, time.time())
            _add_quota(db, scope, actor)
        receipts.record(db, scope, actor, "quota", event, "completed",
                        {"已扣群币": price, "追加生图配额": 1})
        return db.execute("SELECT balance FROM growth_quota WHERE scope=? AND actor=? AND resource='image'", (scope, actor)).fetchone()[0]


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


async def _expand(text, *, anchored=True):
    try:
        from .turn import _model_router
        response = await asyncio.wait_for(_model_router.flash_client.chat_completion(
            message=text[:700],
            history=[{"role": "system", "content": (
                "把用户提供的创作想法扩写为 160 字内的中文插画场景描述。"
                "保留原主题。具体描写前景、中景、远景、材质、光源、镜头和动作。只输出描述。"
                + ("角色来自给定原画，保留其身份、脸型、体型和标志特征。" if anchored else ""))}],
            timeout_set=10,
            purpose="growth_art_prompt",
        ), 12)
        output = response.strip()
        if output and not output.startswith(("思考超时", "请求失败", "发生错误", "请求出错")):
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


def _reserve(store, scope, actor, offer, owner):
    now = time.time()
    day = datetime.fromtimestamp(now, growth.LOCAL_TIME).date().isoformat()
    output = collection.user_home(owner) / "collection" / "previews" / (offer["id"] + ".png")
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM growth_media WHERE id=?", (offer["id"],)).fetchone()
        if row:
            return dict(row), False
        current = db.execute("""SELECT * FROM growth_media_offers
            WHERE id=? AND scope=? AND actor=? AND expires>=?""", (offer["id"], scope, actor, now)).fetchone()
        if not current or dict(current) != offer:
            raise ValueError("预览已变更，请重新确认")
        _available(growth._config(db, scope))
        daily = db.execute("""SELECT count(*) FROM growth_media WHERE owner=? AND day=?
                             AND state IN ('running','ready')""", (owner, day)).fetchone()[0]
        busy = db.execute("SELECT count(*) FROM growth_media WHERE state='running'").fetchone()[0]
        if daily >= _positive("GROWTH_IMAGE_DAILY_LIMIT", 1):
            raise ValueError("今天已达到账号追加生图上限")
        if busy >= _positive("GROWTH_IMAGE_CONCURRENCY", 2):
            raise ValueError("生图队列已满，请稍后重新确认")
        if not db.execute("UPDATE growth_quota SET balance=balance-1 WHERE scope=? AND actor=? AND resource='image' AND balance>0",
                          (scope, actor)).rowcount:
            raise ValueError("没有追加生图配额，可先用 /群商店 兑换")
        db.execute("INSERT INTO growth_media VALUES (?,?,?,?,?,?,?,?,?)",
                   (offer["id"], scope, actor, owner, day, "running", str(output), offer["item"], now))
        job = db.execute("SELECT * FROM growth_media WHERE id=?", (offer["id"],)).fetchone()
        _job_receipt(db, job, "running")
        return dict(job), True


async def _generate(store, job, label, expanded, reference):
    output = Path(job["path"])
    temporary = output.with_suffix(".part.png")
    success = False
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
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


async def dispatch(view, sender, store, command, text):
    scope, actor = scope_for(view), identity_for(view)
    owner = store.identity(view)["canonical"]
    _recover(store)
    if command == "/群商店":
        with store.db() as db:
            row = db.execute("SELECT balance FROM growth_quota WHERE scope=? AND actor=? AND resource='image'", (scope, actor)).fetchone()
        lines = [f"一次额外生图配额 {_price()} 群币", f"可用追加配额 {row[0] if row else 0}",
                 "/兑换生图 确认", "常规与常规UP 1 币/抽 · 神秘 3 币/抽 · 银河 5 币/抽",
                 "使用 /生图 或 /立绘生成 创建生图预览"]
        await GroupReply("群商店", lines).send(sender)
        return
    if command == "/兑换生图":
        if text != "确认":
            raise ValueError(f"如需兑换一次 {_price()} 币配额，请发送 /兑换生图 确认")
        balance = _charge(store, scope, actor, view.message_id)
        profiles.schedule(store, scope, actor)
        handle = receipts.get_handle(store, scope, actor, "quota", view.message_id)
        await receipts.send(store, handle, GroupReply("兑换成功", [f"当前可用配额 {balance} 次"]), sender)
        return
    if command in ("/立绘生成", "/生图"):
        _available(store.group(scope)["config"])
        card_id, slot, brief = "", 0, text.strip()
        if command == "/立绘生成":
            terms = text.split(maxsplit=2)
            if len(terms) != 3 or terms[1] not in ("0", "1", "2", "3"):
                raise ValueError("用法 /立绘生成 藏品名称 参考槽位 场景描述。0 为原画")
            card_id, card = await asyncio.to_thread(collection.owned, store, owner, terms[0])
            slot, brief = int(terms[1]), terms[2]
            if not collection.image_for(store, owner, card_id, card, slot):
                raise ValueError("参考立绘暂不可用")
        if not brief:
            raise ValueError("请输入想创作的画面")
        expanded = await _expand(brief, anchored=bool(card_id))
        token = secrets.token_urlsafe(10)
        deadline = time.time() + 900
        with store.db() as db:
            db.execute("DELETE FROM growth_media_offers WHERE expires<?", (time.time() - PREVIEW_TTL,))
            db.execute("INSERT INTO growth_media_offers VALUES (?,?,?,?,?,?,?)",
                       (token, scope, actor, card_id, slot, expanded, deadline))
            handle = receipts.record(db, scope, actor, "image", token, "waiting",
                                     {"预览": "等待本人确认", "生图配额": "尚未预留"}, deadline=deadline)
        await _preview(store, handle, sender, token, expanded)
        return
    if command in ("/立绘改词", "/确认生图"):
        terms = text.split(maxsplit=1)
        if not terms:
            raise ValueError("请提供生图预览编号")
        token = terms[0]
        if command == "/立绘改词":
            if len(terms) != 2:
                raise ValueError("用法 /立绘改词 预览编号 新提示词")
            _offer_for(store, scope, actor, token)
            expanded = terms[1][:1000]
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
            await _preview(store, handle, sender, updated, expanded)
            return
        job = _job_for(store, scope, actor, token)
        if job:
            await _deliver(store, sender, job)
            return
        offer = _offer_for(store, scope, actor, token)
        card, reference = ({}, None)
        if offer["item"]:
            card, reference = await asyncio.to_thread(_reference, store, owner, offer["item"], offer["slot"])
        job, fresh = _reserve(store, scope, actor, offer, owner)
        if fresh:
            task = asyncio.create_task(_generate(store, job, card.get("name", ""), offer["prompt"], reference))
            _tasks.add(task)
            task.add_done_callback(_tasks.discard)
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


async def _preview(store, handle, sender, token, prompt):
    confirm = f"/确认生图 {token}"
    reply = GroupReply("图生图预览", [prompt, confirm, f"/立绘改词 {token} 新提示词"],
                       [[Btn("确认生图", confirm, reply=True)]])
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
        reply = GroupReply("生成未完成", ["已返还预留配额"])
    elif state == "running":
        reply = GroupReply("生图已排队", rows=[[Btn("查看进度", f"/立绘结果 {token}", reply=True)]],
                           command_fallback=True)
    elif state == "expired" or time.time() - job["created"] > PREVIEW_TTL:
        await GroupReply("预览已过期").send(sender)
        return
    else:
        if store.group(job["scope"])["config"]["features"].get("image", True):
            outcome = await profiles.send_picture_status(sender, job["path"], "立绘预览")
            receipts.delivered(store, handle, outcome, image=True)
        buttons = [Btn("查看结果", f"/立绘结果 {token}", reply=True)]
        if job["item"]:
            buttons.insert(0, Btn("保存立绘", f"/保存立绘 {token}", reply=True))
        reply = GroupReply("图片已生成", rows=[buttons], command_fallback=True)
    await receipts.send(store, handle, reply, sender)

