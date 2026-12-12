"""Admin-only group image history. No writes, retries or provider credentials."""
import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import FileResponse
from PIL import Image

from agent.group_service import GroupService
from agent.growth_media import PREVIEW_TTL, preview_path
from . import group_admin

router = APIRouter(prefix="/api/image-logs")
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
           "Cross-Origin-Resource-Policy": "same-origin"}
PAGE = 12


@contextmanager
def _database(groups):
    # A log view must not initialize/migrate a database while the bot is running.
    uri = (groups / "groups.sqlite3").resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            yield db
    except sqlite3.Error as exc:
        raise HTTPException(503, "群聊日志库暂时不可用") from exc


def _result(users, job):
    path = preview_path(job, users=users) if job["state"] == "ready" else None
    return path if path and path.is_file() else None


@router.get("")
def listing(response: Response, group: str = "", q: str = Query("", max_length=80),
            state: Literal["", "ready", "running", "failed", "expired"] = "",
            page: int = Query(1, ge=1, le=100000)):
    response.headers.update(PRIVATE)
    users, root = group_admin.data_roots()
    cutoff = time.time() - PREVIEW_TTL
    with _database(root) as db:
        groups = {}
        for scope, config in db.execute("SELECT scope, config FROM groups"):
            parts = json.loads(scope)
            groups[scope] = dict(gid=GroupService.gid(scope), label=json.loads(config).get("memo") or parts[3],
                                 platform=parts[0], bot=parts[1])
        where, args = ["1=1"], []
        if group:
            scope = next((key for key, info in groups.items() if info["gid"] == group), None)
            if scope is None:
                raise HTTPException(404, "找不到该群")
            where.append("m.scope=?")
            args.append(scope)
        if state == "expired":
            where.append("(m.state='expired' OR (m.state='ready' AND m.created<?))")
            args.append(cutoff)
        elif state == "ready":
            where.append("m.state='ready' AND m.created>=?")
            args.append(cutoff)
        elif state:
            where.append("m.state=?")
            args.append(state)
        if q.strip():
            where.append("(instr(m.id,?)>0 OR instr(u.name,?)>0)")
            args.extend([q.strip()] * 2)
        # Older jobs can still have the preview prompt, generated file and receipts.
        columns = {r[1] for r in db.execute("PRAGMA table_info(growth_media_offers)")}
        brief = "o.brief" if "brief" in columns else "NULL"
        logs = "growth_image_log" if db.execute("PRAGMA table_info(growth_image_log)").fetchone() else (
            "(SELECT NULL id,NULL kind,NULL channel,NULL model,NULL prompt,NULL negative,"
            "NULL thumbnail,NULL http_status,NULL failure WHERE 0)"
        )
        rows = db.execute(f"""
            SELECT m.id,m.owner,m.scope,m.path,m.state,m.item,m.created,m.size,u.name,
                   o.prompt AS expanded,{brief} AS brief,o.reference,l.kind,l.channel,l.model,l.prompt,
                   l.negative,l.thumbnail IS NOT NULL AS has_ref,l.http_status,l.failure,
                   r.image_delivery,r.reply_delivery,r.updated
            FROM growth_media m JOIN groups g ON g.scope=m.scope
            LEFT JOIN growth_members u ON u.scope=m.scope AND u.actor=m.actor
            LEFT JOIN growth_media_offers o ON o.id=m.id AND o.scope=m.scope AND o.actor=m.actor
            LEFT JOIN {logs} l ON l.id=m.id
            LEFT JOIN growth_receipts r ON r.scope=m.scope AND r.actor=m.actor
                AND r.operation='image' AND r.origin=m.id
            WHERE """ + " AND ".join(where) + " ORDER BY m.created DESC,m.id LIMIT ? OFFSET ?",
            (*args, PAGE + 1, (page - 1) * PAGE)).fetchall()
    items = []
    for row in rows[:PAGE]:
        fresh = row["created"] >= cutoff and row["state"] != "expired"
        item = {k: row[k] for k in ("id", "state", "created", "size", "name", "channel", "model",
                                    "http_status", "failure", "image_delivery", "reply_delivery", "updated")}
        kind = row["kind"] or ("collection" if row["item"] else "reference" if row["reference"] else "unknown")
        item.update(group=groups[row["scope"]], kind=kind, expired=not fresh,
                    reference=bool(fresh and row["has_ref"]), result=bool(fresh and _result(users, row)))
        if not fresh and item["state"] == "ready":
            item["state"] = "expired"
        if fresh:
            item.update({k: row[k] for k in ("brief", "expanded", "prompt", "negative")})
        items.append(item)
    return dict(groups=sorted(groups.values(), key=lambda g: g["label"]), page=page,
                more=len(rows) > PAGE, items=items)


@router.get("/{ident}/{asset}")
def image(ident: str, asset: Literal["reference", "result"]):
    if not re.fullmatch(r"[A-Za-z0-9_-]{14}", ident):
        raise HTTPException(404)
    users, groups = group_admin.data_roots()
    try:
        with _database(groups) as db:
            job = db.execute("""SELECT m.id,m.owner,m.state,m.path FROM growth_media m
                JOIN groups g ON g.scope=m.scope WHERE m.id=? AND m.created>=? AND m.state!='expired'""",
                             (ident, time.time() - PREVIEW_TTL)).fetchone()
            if not job:
                raise HTTPException(404)
            if asset == "reference":
                if not db.execute("PRAGMA table_info(growth_image_log)").fetchone():
                    raise HTTPException(404)
                row = db.execute("SELECT thumbnail FROM growth_image_log WHERE id=?", (ident,)).fetchone()
                if row and row[0]:
                    return Response(row[0], media_type="image/jpeg", headers=PRIVATE)
            elif path := _result(users, job):
                with Image.open(path) as picture:
                    mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}.get(picture.format)
                if mime:
                    return FileResponse(path, media_type=mime, headers=PRIVATE)
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    raise HTTPException(404, "图片不可用或已过期")
