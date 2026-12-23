"""Verified group-member access, editable profile drafts and image moderation."""

import hashlib
import io
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from PIL import Image, ImageOps

from . import group_growth as growth, growth_collection as collection, growth_profiles as profiles
from . import growth_receipts as receipts, growth_render as render
from .group_state import identity_for, scope_for

UPLOAD_LIMIT = 10_000_000
CUSTOM_TARGET = "profile"
PAIR_TTL = 300
SESSION_TTL = 1800
UPLOAD_ID = re.compile(r"[a-f0-9]{32}")
ITEM_KEY = re.compile(r"[RB][a-f0-9]{12}")


class Unauthorized(PermissionError):
    pass


@dataclass(frozen=True)
class Session:
    token: str
    scope: str
    actor: str
    owner: str


def editor_origin(value=None):
    value = (os.environ.get("PROFILE_EDITOR_URL", "") if value is None else value).strip().rstrip("/")
    if not value:
        return ""
    parsed = urlsplit(value)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
            or (parsed.scheme != "https" and not (local and parsed.scheme == "http"))):
        raise ValueError("主页编辑器地址需要 HTTPS，开发时可使用本机 HTTP 地址。")
    return value


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _active(db, scope):
    row = db.execute("SELECT config FROM groups WHERE scope=?", (scope,)).fetchone()
    if not row or json.loads(row["config"]).get("status", "active") != "active":
        raise Unauthorized("本群的主页编辑当前不可用。")


def _live_identity(db, row):
    identity = db.execute("SELECT target,revision FROM identities WHERE identity=?", (row["actor"],)).fetchone()
    if not identity or (identity["target"], identity["revision"]) != (row["owner"], row["identity_revision"]):
        raise Unauthorized("群身份已变更，请从 QQ 重新打开编辑器。")
    _active(db, row["scope"])


def issue_link(store, view, origin):
    scope, actor = scope_for(view), identity_for(view)
    identity = store.identity(view)
    ident, now = secrets.token_urlsafe(24), time.time()
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        _active(db, scope)
        growth.observe_member(db, scope, actor, view.sender_name, view.sender_avatar)
        db.execute("DELETE FROM growth_editor_sessions WHERE expires<=?", (now,))
        db.execute("""DELETE FROM growth_editor_links WHERE expires<=?
                      AND id NOT IN (SELECT link FROM growth_editor_sessions)""", (now,))
        db.execute("INSERT INTO growth_editor_links VALUES (?,?,?,?,?,?,0)",
                   (ident, scope, actor, identity["canonical"], identity["revision"], now + PAIR_TTL))
    return f"{origin}/?request={ident}"


def begin_pair(store, link):
    now = time.time()
    code, token = secrets.token_hex(5).upper(), secrets.token_urlsafe(32)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM growth_editor_links WHERE id=? AND expires>? AND claimed=0",
                         (link, now)).fetchone()
        if not row:
            raise Unauthorized("编辑链接已过期或已使用，请从 QQ 重新打开。")
        _live_identity(db, row)
        count = db.execute("SELECT COUNT(*) FROM growth_editor_sessions WHERE link=? AND expires>?",
                           (link, now)).fetchone()[0]
        if count >= 12:
            raise ValueError("这个链接的待配对会话过多，请从 QQ 重新打开。")
        db.execute("INSERT INTO growth_editor_sessions VALUES (?,?,?,0,?)",
                   (_hash(token), link, _hash(code), row["expires"]))
    return token, code


def confirm_pair(store, view, code):
    now = time.time()
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT l.*,s.token FROM growth_editor_sessions s
            JOIN growth_editor_links l ON s.link=l.id
            WHERE s.code=? AND s.expires>? AND l.expires>? AND l.claimed=0 AND l.scope=? AND l.actor=?""",
            (_hash(code.strip().upper()), now, now, scope_for(view), identity_for(view))).fetchone()
        if not row:
            raise ValueError("配对码无效、已用或不属于你在本群发起的编辑请求。")
        _live_identity(db, row)
        db.execute("UPDATE growth_editor_links SET claimed=1 WHERE id=?", (row["id"],))
        db.execute("UPDATE growth_editor_sessions SET approved=1,code=NULL,expires=? WHERE token=?",
                   (now + SESSION_TTL, row["token"]))


def _session_row(db, digest):
    row = db.execute("""SELECT l.*,s.approved FROM growth_editor_sessions s
        JOIN growth_editor_links l ON s.link=l.id WHERE s.token=? AND s.expires>?""",
        (digest, time.time())).fetchone()
    if not row or (row["claimed"] and not row["approved"]):
        raise Unauthorized("编辑会话已过期，请从 QQ 重新打开。")
    _live_identity(db, row)
    return row


def session(store, token, *, pending=False):
    if not token or len(token) > 80:
        raise Unauthorized("请先从 QQ 打开编辑器并完成配对。")
    digest = _hash(token)
    with store.db() as db:
        row = _session_row(db, digest)
        if row["approved"]:
            return Session(digest, row["scope"], row["actor"], row["owner"])
    if not pending:
        raise Unauthorized("请先在 QQ 群内确认配对。")
    return None


def _recheck(db, current):
    if not _session_row(db, current.token)["approved"]:
        raise Unauthorized("请先完成配对。")


def logout(store, token):
    with store.db() as db:
        db.execute("DELETE FROM growth_editor_sessions WHERE token=?", (_hash(token or ""),))


def _item(store, current, key):
    if not isinstance(key, str) or not ITEM_KEY.fullmatch(key):
        raise ValueError("请选择本人持有的藏品。")
    card = collection.inventory(store, current.owner).get(key)
    if card is None:
        raise ValueError("请选择本人持有的藏品。")
    return card


def _upload_path(store, ident):
    if not isinstance(ident, str) or not UPLOAD_ID.fullmatch(ident):
        raise KeyError(ident)
    return store.root / "growth_editor_private" / f"{ident}.png"


def _upload_row(db, ident, scope, *, current=None):
    row = db.execute("SELECT * FROM growth_editor_uploads WHERE id=? AND scope=?", (ident, scope)).fetchone()
    if not row or (current and (row["actor"], row["owner"]) != (current.actor, current.owner)):
        raise KeyError(ident)
    return row


def normalize_upload(raw):
    if len(raw) > UPLOAD_LIMIT:
        raise ValueError("单张图片不能超过 10 MB。")
    try:
        with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as source:
            if getattr(source, "is_animated", False) or source.width * source.height > 20_000_000:
                raise ValueError("仅支持 2000 万像素以内的静态图片。")
            mode = "RGBA" if "A" in source.getbands() or "transparency" in source.info else "RGB"
            with ImageOps.exif_transpose(source).convert(mode) as decoded:
                decoded.thumbnail((2048, 2560))
                # Keep only decoded pixels so review and publication use the same image.
                normalized = Image.new(mode, decoded.size)
                normalized.paste(decoded)
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("请选择可读取的静态 PNG、JPEG 或 WebP 图片。") from exc
    return normalized


def upload_image(store, current, key, raw):
    if len(raw) > UPLOAD_LIMIT:
        raise ValueError("单张图片不能超过 10 MB。")
    if key == CUSTOM_TARGET:
        key, name = "", "主页自定义立绘"
    else:
        card = _item(store, current, key)
        if card["kind"] != "character":
            raise ValueError("请选择已持有的角色，或上传为主页自定义立绘。")
        name = card["name"]
    normalized = normalize_upload(raw)
    ident, digest, now = secrets.token_hex(16), hashlib.sha256(raw).hexdigest(), time.time()
    target = _upload_path(store, ident)
    try:
        with normalized, store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            _recheck(db, current)
            prior = db.execute("""SELECT id,state FROM growth_editor_uploads WHERE scope=? AND actor=? AND owner=?
                AND item=? AND digest=? AND state IN ('pending','approved')""",
                (current.scope, current.actor, current.owner, key, digest)).fetchone()
            if prior:
                return dict(prior)
            count = db.execute("SELECT COUNT(*) FROM growth_editor_uploads WHERE owner=? AND state='pending'",
                               (current.owner,)).fetchone()[0]
            if count >= 5:
                raise ValueError("已有 5 张待审核图片，请等待审核或撤回一张后再上传。")
            render.save_png(normalized, target)
            db.execute("""INSERT INTO growth_editor_uploads(id,scope,actor,owner,item,name,digest,state,created)
                VALUES (?,?,?,?,?,?,?,'pending',?)""",
                (ident, current.scope, current.actor, current.owner, key, name, digest, now))
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return {"id": ident, "state": "pending"}


def list_uploads(store, scope=None, *, current=None, pending_only=False):
    with store.db() as db:
        if current:
            rows = db.execute("""SELECT id,item,name,state,reason,created,reviewed FROM growth_editor_uploads
                WHERE scope=? AND actor=? AND owner=? ORDER BY created DESC LIMIT 80""",
                (scope, current.actor, current.owner))
        else:
            rows = db.execute("""SELECT u.id,u.scope,u.name,u.state,u.reason,u.created,u.reviewed,m.name AS submitter
                FROM growth_editor_uploads u LEFT JOIN growth_members m ON u.scope=m.scope AND u.actor=m.actor
                WHERE (? IS NULL OR u.scope=?) AND (NOT ? OR u.state='pending')
                ORDER BY (u.state='pending') DESC,u.created DESC LIMIT 80""", (scope, scope, pending_only))
        return [dict(row) for row in rows]


def approved_custom_path(store, scope, actor, owner, ident):
    try:
        path = _upload_path(store, ident)
    except KeyError:
        return None
    with store.db() as db:
        row = db.execute("""SELECT 1 FROM growth_editor_uploads
            WHERE id=? AND scope=? AND actor=? AND owner=? AND item='' AND state='approved'""",
            (ident, scope, actor, owner)).fetchone()
    return path if row and path.is_file() else None


def upload_preview(store, scope, ident, *, current=None):
    path = _upload_path(store, ident)
    with store.db() as db:
        row = _upload_row(db, ident, scope, current=current)
        if row["state"] not in ("pending", "approved"):
            raise KeyError(ident)
        return thumbnail(path)


def withdraw_upload(store, current, ident):
    path = _upload_path(store, ident)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        _recheck(db, current)
        row = _upload_row(db, ident, current.scope, current=current)
        if row["state"] != "pending":
            raise profiles.LayoutConflict("审核状态已变更，请刷新。")
        db.execute("UPDATE growth_editor_uploads SET state='withdrawn' WHERE id=?", (ident,))
    path.unlink(missing_ok=True)


def _touch_picture_users(db, owner, item, *, revoke=False):
    minimum = ",profile_cache_min=profile_version+1" if revoke else ""
    db.execute(f"""UPDATE growth_members SET profile_version=profile_version+1{minimum}
        WHERE actor IN (SELECT identity FROM identities WHERE target=?)
        AND EXISTS (SELECT 1 FROM json_each(art_layout) a
                    WHERE json_extract(a.value,'$.key')=? AND json_extract(a.value,'$.slot')>0)""",
        (owner, item))


def review_upload(store, scope, ident, action, reason):
    path = _upload_path(store, ident)
    states = {"approve": ("pending", "approved"), "reject": ("pending", "rejected"),
              "revoke": ("approved", "revoked")}
    if action not in states or not isinstance(reason, str) or len(reason) > 240:
        raise ValueError("审核动作或理由无效。")
    before, after = states[action]
    if action != "approve" and not reason.strip():
        raise ValueError("请填写退回或下架理由。")
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = _upload_row(db, ident, scope)
        if row["state"] != before:
            raise profiles.LayoutConflict("审核状态已变更，请刷新。")
        if after == "approved" and not path.is_file():
            raise ValueError("审核图片已经不存在。")
        db.execute("UPDATE growth_editor_uploads SET state=?,reason=?,reviewed=? WHERE id=?",
                   (after, reason.strip(), time.time(), ident))
        if after == "revoked":
            if row["item"]:
                _touch_picture_users(db, row["owner"], row["item"], revoke=True)
            else:
                db.execute("""UPDATE growth_members SET art_layout='[null]',layout_version=layout_version+1,
                    profile_version=profile_version+1,profile_cache_min=profile_version+1
                    WHERE scope=? AND actor=? AND EXISTS (SELECT 1 FROM json_each(art_layout) a
                        WHERE json_extract(a.value,'$.upload')=?)""", (scope, row["actor"], ident))
    if after in ("rejected", "revoked"):
        path.unlink(missing_ok=True)
    return {"id": ident, "state": after}


def thumbnail(path):
    if path is None or not path.is_file():
        raise KeyError("图片暂不可用")
    with Image.open(path) as image, io.BytesIO() as buffer:
        image.thumbnail((640, 960))
        image.convert("RGBA").save(buffer, format="PNG")
        return buffer.getvalue()


def item_preview(store, current, key, slot):
    return thumbnail(collection.image_for(store, current.owner, key, _item(store, current, key), slot))


def _draft(db, current):
    return db.execute("SELECT * FROM growth_editor_drafts WHERE scope=? AND actor=? AND owner=?",
                      (current.scope, current.actor, current.owner)).fetchone()


def _layout(info):
    return {"badges": (info["badges_layout"] + [None] * 9)[:9],
            "portrait": profiles._featured_art(info["art_layout"])}


def set_visibility(store, current, changes):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        _recheck(db, current)
        return growth.update_visibility(db, current.scope, current.actor, changes)


def editor_state(store, current):
    info = growth.profile(store, current.scope, current.actor)
    with store.db() as db:
        row = _draft(db, current)
    cards = []
    for key, card in collection.inventory(store, current.owner).items():
        saved = collection.variants(current.owner, key).get("slots", {})
        slots = [{"slot": slot, "name": saved.get(str(slot), {}).get("name", "原画" if slot == 0 else "空槽"),
                  "revision": saved.get(str(slot), {}).get("art", "")[:16],
                  "available": bool(collection.image_for(store, current.owner, key, card, slot))}
                 for slot in range(4)]
        cards.append({"key": key, "name": card["name"], "kind": card["kind"], "slots": slots})
    cards.sort(key=lambda card: (card["kind"], card["name"]))
    return {"name": info["name"], "group": json.loads(current.scope)[-1][-6:],
            "visibility": info["visibility"],
            "layout_version": info["layout_version"], "published": _layout(info),
            "draft": {"token": row["token"], "layout_version": row["layout_version"],
                      "layout": json.loads(row["draft"])} if row else None,
            "badges": [{"key": badge, "name": growth.BADGES[badge][0], "earned": when}
                       for badge, when in info["badges"].items() if badge in growth.BADGES],
            "cards": cards, "uploads": list_uploads(store, current.scope, current=current)}


def _validate_layout(store, db, current, layout):
    if not isinstance(layout, dict):
        raise ValueError("主页布局格式无效。")
    badges = layout.get("badges")
    if (not isinstance(badges, list) or len(badges) != 9
            or any(key is not None and (not isinstance(key, str) or key not in growth.BADGES) for key in badges)):
        raise ValueError("请选择九格以内的有效徽章。")
    chosen = [key for key in badges if key]
    earned = {row[0] for row in db.execute("SELECT badge FROM growth_badges WHERE scope=? AND actor=?",
                                          (current.scope, current.actor))}
    if len(chosen) != len(set(chosen)) or set(chosen) - earned:
        raise ValueError("只能使用已获得的徽章，每枚限摆放一次。")
    portrait = layout.get("portrait")
    if portrait is None:
        return {"badges": badges, "portrait": None}
    if not isinstance(portrait, dict):
        raise ValueError("立绘选项无效。")
    key, slot, fit, focus = (portrait.get(name) for name in ("key", "slot", "fit", "focus"))
    if (fit not in ("完整", "裁切") or not isinstance(focus, list) or len(focus) != 2
            or any(type(point) not in (int, float) or not 0 <= point <= 1 for point in focus)):
        raise ValueError("立绘取景无效。")
    if key is None and (upload := portrait.get("upload")):
        path = _upload_path(store, upload)
        row = _upload_row(db, upload, current.scope, current=current)
        if row["item"] or row["state"] != "approved" or not path.is_file():
            raise ValueError("请选择审核通过的主页自定义立绘。")
        return {"badges": badges, "portrait": {"upload": upload, "fit": fit, "focus": focus}}
    if type(slot) is not int or not 0 <= slot <= 3:
        raise ValueError("立绘槽位无效。")
    card = _item(store, current, key)
    result = {"key": key, "slot": slot, "fit": fit, "focus": focus}
    if upload := portrait.get("upload"):
        path = _upload_path(store, upload)
        row = _upload_row(db, upload, current.scope, current=current)
        if row["state"] != "approved" or row["item"] != key or not path.is_file() or slot == 0:
            raise ValueError("请选择审核通过的立绘，并存入该角色的个人槽位。")
        revision = portrait.get("replace", "")
        if not isinstance(revision, str) or (revision and not re.fullmatch(r"[a-f0-9]{16}", revision)):
            raise ValueError("槽位替换确认无效。")
        result.update(upload=upload, replace=revision)
    elif not collection.image_for(store, current.owner, key, card, slot):
        raise ValueError("选中的立绘暂不可用。")
    return {"badges": badges, "portrait": result}


def save_draft(store, current, version, prior, layout):
    token = secrets.token_urlsafe(18)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        _recheck(db, current)
        member = growth._member(db, current.scope, current.actor)
        old = _draft(db, current)
        if version != member["layout_version"] or (old["token"] if old else None) != prior:
            raise profiles.LayoutConflict("布局或草稿已在另一端更新，请重新载入。")
        layout = _validate_layout(store, db, current, layout)
        db.execute("INSERT OR REPLACE INTO growth_editor_drafts VALUES (?,?,?,?,?,?)",
                   (current.scope, current.actor, token, version, json.dumps(layout, ensure_ascii=False), current.owner))
    return {"token": token, "layout_version": version, "layout": layout}


def discard_draft(store, current, token):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        _recheck(db, current)
        db.execute("DELETE FROM growth_editor_drafts WHERE scope=? AND actor=? AND owner=? AND token=?",
                   (current.scope, current.actor, current.owner, token))


def draft_preview(store, current):
    info = growth.profile(store, current.scope, current.actor)
    with store.db() as db:
        draft = _draft(db, current)
        layout = _validate_layout(store, db, current, json.loads(draft["draft"])) if draft else _layout(info)
    info["badges_layout"] = layout["badges"]
    portrait = layout["portrait"]
    if draft and portrait and portrait.get("key") and portrait.get("upload"):
        picture = (_upload_path(store, portrait["upload"]), portrait["fit"], portrait["focus"])
    else:
        picture = profiles._picture(store, current.owner, [portrait], scope=current.scope, actor=current.actor)
    with render.profile_image(store.root, info, picture) as image, io.BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return buffer.getvalue()


def publish_draft(store, current, token):
    scope, actor = current.scope, current.actor
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        _recheck(db, current)
        receipt = receipts.find(db, scope, actor, "profile", token)
        if receipt:
            return receipt
        draft = _draft(db, current)
        if not draft or draft["token"] != token or draft["layout_version"] != growth._member(db, scope, actor)["layout_version"]:
            raise profiles.LayoutConflict("主页布局或草稿已更新，请重新载入。")
        layout = _validate_layout(store, db, current, json.loads(draft["draft"]))
        portrait = layout["portrait"]
        if portrait and portrait.get("key") and (upload_id := portrait.pop("upload", None)):
            revision = portrait.pop("replace", "")
            collection.set_variant(current.owner, portrait["key"], portrait["slot"],
                                   source=_upload_path(store, upload_id), name="审核立绘",
                                   allow_replace=bool(revision), expected_revision=revision, reviewed_upload=upload_id)
            _touch_picture_users(db, current.owner, portrait["key"])
        result = profiles.commit_layout(db, scope, actor, token, draft["layout_version"], layout["badges"], [portrait])
        db.execute("DELETE FROM growth_editor_drafts WHERE scope=? AND actor=?", (scope, actor))
    return result
