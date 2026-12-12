"""The profile editor's authenticated entry points for shared group image generation."""

import re
import time
from functools import partial
from pathlib import Path

from . import group_growth as growth, growth_media as media, growth_policy as policy
from . import growth_reference as inputs, profile_editor as editor


def _token(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{14}", value):
        raise ValueError("缺少有效的生图操作编号。")
    return value


def _member(current):
    return current.scope, current.actor, current.owner


def _job(db, current, ident):
    return db.execute("SELECT * FROM growth_media WHERE scope=? AND actor=? AND owner=? AND id=?",
                      (*_member(current), ident)).fetchone()


def _image_enabled(config):
    return config.get("status", "active") == "active" and config.get("features", {}).get("image", True)


def state(store, current):
    with store.db() as db:
        editor._recheck(db, current)
        stale = db.execute("SELECT 1 FROM growth_media WHERE scope=? AND actor=? AND owner=? "
                           "AND state='running' AND created<? LIMIT 1", (*_member(current), time.time() - media.LEASE)).fetchone()
    if stale:
        media._recover(store)
    with store.db() as db:
        db.execute("BEGIN")
        editor._recheck(db, current)
        config = growth._config(db, current.scope)
        try:
            media._available(config)
            unavailable = ""
        except ValueError as exc:
            unavailable = str(exc)
        wallet = bool(config.get("features", {}).get("wallet"))
        daily, _ = policy.usage(db, config, *_member(current), str(policy.day_at()))
        jobs = db.execute("SELECT id,state,created FROM growth_media WHERE scope=? AND actor=? AND owner=? AND created>=? "
                          "ORDER BY created DESC LIMIT 10", (*_member(current), time.time() - media.PREVIEW_TTL)).fetchall()
        balance = None
        if wallet:
            row = db.execute("SELECT balance FROM growth_members WHERE scope=? AND actor=?",
                             (current.scope, current.actor)).fetchone()
            balance = row["balance"] if row else 0
        return {
            "unavailable": unavailable,
            "coins": balance,
            "price": policy.group_prices(config)["image"] if wallet else None,
            "quota": media._quota_balance(db, current.scope, current.actor),
            "remaining": min(daily.values()),
            "jobs": [{"id": job["id"], "state": job["state"], "created": job["created"],
                      "image": _image_enabled(config) and job["state"] == "ready"} for job in jobs],
        }


def _stage_gate(db, current):
    editor._recheck(db, current)
    media._available(growth._config(db, current.scope))


def stage_reference(store, current, raw):
    with store.db() as db:
        _stage_gate(db, current)
    media._recover(store)
    reference = inputs.save_input(store, raw)
    try:
        with store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            _stage_gate(db, current)
            db.execute("INSERT INTO growth_web_image_inputs VALUES (?,?,?,?,?)",
                       (reference, *_member(current), time.time() + 900))
    except Exception:
        inputs.path_for(store, reference).unlink(missing_ok=True)
        raise
    return {"reference": reference}


def _staged(db, store, current, reference, *, consume=False):
    path = inputs.path_for(store, reference)
    action = "DELETE" if consume else "SELECT reference"
    row = db.execute(f"{action} FROM growth_web_image_inputs "
                     "WHERE reference=? AND scope=? AND actor=? AND owner=? AND expires>=?",
                     (reference, *_member(current), time.time()))
    exists = bool(row.rowcount) if consume else bool(row.fetchone())
    if not exists or not path.is_file():
        raise ValueError("参考图不可用，请重新上传。")
    return path


def check_preview(store, current, brief, reference):
    if not isinstance(brief, str) or not 1 <= len(brief.strip()) <= 700:
        raise ValueError("请输入 1 至 700 字的画面描述。")
    with store.db() as db:
        _stage_gate(db, current)
        reference_path = _staged(db, store, current, reference) if reference is not None else None
    media._recover(store)
    return brief.strip(), reference_path


def prepare(store, current, prompt, reference, brief=""):
    def authorize(db):
        editor._recheck(db, current)
        if reference:
            _staged(db, store, current, reference, consume=True)

    ident, _ = media._create_offer(store, current.scope, current.actor, prompt,
                                   reference=reference or "", brief=brief, authorize=authorize)
    return {"id": ident, "prompt": prompt}


def cancel(store, current, ident):
    media._cancel_offer(store, current.scope, current.actor, _token(ident),
                        authorize=partial(editor._recheck, current=current))


def quote(store, current, *, replaced=""):
    ident, price, balance = media._quota_offer(store, current.scope, current.actor, replaced=replaced,
                                               authorize=partial(editor._recheck, current=current))
    return {"id": ident, "price": price, "coins": balance}


def purchase(store, current, ident):
    ident = _token(ident)
    try:
        quota = media._charge(store, current.scope, current.actor, ident,
                              authorize=partial(editor._recheck, current=current),
                              requote_hint="请重新获取报价。")
    except media.QuotaPriceChanged:
        return {"quote": quote(store, current, replaced=ident)}
    return {"quota": quota}


def reserve(store, current, ident):
    ident = _token(ident)
    with store.db() as db:
        editor._recheck(db, current)
        existing = _job(db, current, ident)
        if existing:
            return dict(existing), None
    media._recover(store)
    offer = media._offer_for(store, current.scope, current.actor, ident)
    reference = None
    if offer["reference"]:
        reference = inputs.path_for(store, offer["reference"])
        if not reference.is_file():
            # A concurrent confirmation could have finished and cleared the reference.
            with store.db() as db:
                editor._recheck(db, current)
                existing = _job(db, current, ident)
                if existing:
                    return dict(existing), None
            raise ValueError("参考图不可用，请重新上传。")
    if offer["item"]:
        raise ValueError("此藏品生图预览请回 QQ 群确认。")
    job, fresh = media._reserve(store, current.scope, current.actor, offer, current.owner, channel="web",
                               authorize=partial(editor._recheck, current=current))
    return job, (offer["prompt"], reference) if fresh else None


def result_path(store, current, ident):
    with store.db() as db:
        editor._recheck(db, current)
        config = growth._config(db, current.scope)
        if not _image_enabled(config):
            raise ValueError("本群已关闭生图。")
        job = _job(db, current, _token(ident))
    if not job or job["state"] != "ready" or job["created"] < time.time() - media.PREVIEW_TTL:
        raise FileNotFoundError
    path = Path(job["path"])
    if not path.is_file():
        raise FileNotFoundError
    return path


def review(store, current, ident):
    with result_path(store, current, ident).open("rb") as image:
        raw = image.read(editor.UPLOAD_LIMIT + 1)
    return editor.upload_image(store, current, editor.CUSTOM_TARGET, raw)
