"""Persistent state for scoped image requests and their audit records."""
import json
import re
import secrets
import sqlite3
import time

from . import image_moderation as moderation
from . import media_ledger as ledger

RETENTION = 24 * 3600
# Six candidates can run in two waves of three, with up to three 60-second
# requests each. Leave time for search, download, redaction and final selection.
PROCESSING_TIMEOUT = 8 * 60
_SEND_STALE_AFTER = 180
MAX_IMAGE_BYTES = 512 * 1024 * 1024
ID = re.compile(r"[a-f0-9]{16}")


def db():
    return ledger.db()


def init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS image_jobs (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, origin TEXT NOT NULL,
        query TEXT NOT NULL, wanted INTEGER NOT NULL, state TEXT NOT NULL,
        items TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
        site TEXT NOT NULL DEFAULT '', UNIQUE(scope, origin))""")
    if not any(row[1] == "site" for row in conn.execute("PRAGMA table_info(image_jobs)")):
        try:
            conn.execute("ALTER TABLE image_jobs ADD COLUMN site TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            # Another process may have migrated the same ledger.
            if not any(row[1] == "site" for row in conn.execute("PRAGMA table_info(image_jobs)")):
                raise
    conn.execute("CREATE INDEX IF NOT EXISTS image_jobs_scope ON image_jobs(scope, created)")
    conn.execute("""CREATE TABLE IF NOT EXISTS image_job_send_events (
        job TEXT NOT NULL, event TEXT NOT NULL, PRIMARY KEY (job, event))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS image_job_link_receipts (
        job TEXT PRIMARY KEY, event TEXT NOT NULL, status TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS image_job_files (
        job TEXT NOT NULL, idx INTEGER NOT NULL, size INTEGER NOT NULL, PRIMARY KEY (job, idx))""")


def _decode(row, now):
    if not row:
        return None
    job = dict(zip(("id", "scope", "origin", "query", "wanted", "state",
                    "items", "created", "updated", "site"), row))
    job["items"] = json.loads(job["items"])
    if job["state"] == "working" and now - job["created"] > PROCESSING_TIMEOUT:
        job["state"] = "interrupted"
    elif job["state"] == "sending" and now - job["updated"] > _SEND_STALE_AFTER:
        job["state"] = "uncertain"
    return job


def get(scope, ident=""):
    now = time.time()
    with db() as conn:
        init(conn)
        sql = "SELECT * FROM image_jobs WHERE scope=? AND created>?"
        args = [scope, now - RETENTION]
        if ident:
            sql += " AND id=?"
            args.append(ident)
        row = conn.execute(sql + " ORDER BY created DESC LIMIT 1", args).fetchone()
    return _decode(row, now)


def create(scope, origin, query, wanted, *, site=""):
    now = time.time()
    ident = secrets.token_hex(8)
    with db() as conn:
        init(conn)
        result = conn.execute(
            """INSERT OR IGNORE INTO image_jobs
               (id,scope,origin,query,wanted,state,items,created,updated,site)
               VALUES (?,?,?,?,?,'working','[]',?,?,?)""",
            (ident, scope, origin, query, wanted, now, now, site))
        row = conn.execute("SELECT * FROM image_jobs WHERE scope=? AND origin=?",
                           (scope, origin)).fetchone()
        return _decode(row, now), result.rowcount == 1


def update(ident, old, new, items=None):
    with db() as conn:
        init(conn)
        params = [new, time.time()]
        sql = "UPDATE image_jobs SET state=?, updated=?"
        if items is not None:
            sql += ", items=?"
            params.append(json.dumps(items, ensure_ascii=False))
        return conn.execute(sql + " WHERE id=? AND state=?",
                            (*params, ident, old)).rowcount == 1


def claim_delivery(job, event):
    with db() as conn:
        init(conn)
        conn.execute("BEGIN IMMEDIATE")
        replay = conn.execute("SELECT 1 FROM image_job_send_events WHERE job=? AND event=?",
                              (job["id"], event)).fetchone()
        if replay:
            return False
        claimed = conn.execute("""UPDATE image_jobs SET state='sending', updated=?
            WHERE id=? AND state=? AND updated=?""",
            (time.time(), job["id"], job["state"], job["updated"])).rowcount
        if claimed:
            conn.execute("INSERT INTO image_job_send_events VALUES (?,?)", (job["id"], event))
        return bool(claimed)


def claim_links(ident, event):
    with db() as conn:
        init(conn)
        return bool(conn.execute("""
            INSERT INTO image_job_link_receipts VALUES (?,?,'sending')
            ON CONFLICT(job) DO UPDATE SET event=excluded.event, status='sending'
            WHERE status='failed' AND event<>excluded.event
        """, (ident, event)).rowcount)


def finish_links(ident, event, status):
    with db() as conn:
        init(conn)
        conn.execute("""UPDATE image_job_link_receipts SET status=?
            WHERE job=? AND event=? AND status='sending'""", (status, ident, event))


def record_file(ident, index, data):
    path = image_path(ident, index)
    with db() as conn:
        init(conn)
        conn.execute("BEGIN IMMEDIATE")
        used, = conn.execute("SELECT COALESCE(SUM(size),0) FROM image_job_files").fetchone()
        if used + len(data) > MAX_IMAGE_BYTES:
            return False
        conn.execute("INSERT INTO image_job_files VALUES (?,?,?)", (ident, index, len(data)))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        except OSError:
            path.unlink(missing_ok=True)
            raise
    return True


def finish_delivery(job, state, items, ticket, status):
    from . import conversation_events
    with db() as conn:
        init(conn)
        if ticket:
            conn.execute("UPDATE tickets SET status=? WHERE id=? AND status='queued'", (status, ticket))
        result = conn.execute("UPDATE image_jobs SET state=?, items=?, updated=? WHERE id=? AND state='sending'",
                              (state, json.dumps(items, ensure_ascii=False), time.time(), job["id"]))
        if result.rowcount:
            conversation_events.record_image(job, state, items, conn=conn)


def cleanup():
    with db() as conn:
        init(conn)
        expiry = time.time() - RETENTION
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("SELECT id FROM image_jobs WHERE created<=?", (expiry,)).fetchall()
        # Remove generated files before releasing their accounting entries.
        for (ident,) in rows:
            directory = image_path(ident, 0).parent
            if not directory.is_dir():
                continue
            for index in range(6):
                image_path(ident, index).unlink(missing_ok=True)
            (directory / "batch.jpg").unlink(missing_ok=True)
            directory.rmdir()
        conn.execute("DELETE FROM image_job_send_events WHERE job IN (SELECT id FROM image_jobs WHERE created<=?)",
                     (expiry,))
        conn.execute("DELETE FROM image_job_link_receipts WHERE job IN (SELECT id FROM image_jobs WHERE created<=?)",
                     (expiry,))
        conn.execute("DELETE FROM image_job_files WHERE job IN (SELECT id FROM image_jobs WHERE created<=?)",
                     (expiry,))
        conn.execute("DELETE FROM image_jobs WHERE created<=?", (expiry,))


def image_path(ident, index):
    if not ID.fullmatch(ident) or not 0 <= index < 6:
        raise ValueError("图片编号无效")
    return ledger.root() / "image_jobs" / ident / f"{index}.png"


def audit():
    now = time.time()
    with db() as conn:
        init(conn)
        rows = conn.execute("SELECT * FROM image_jobs WHERE created>? ORDER BY created DESC LIMIT 50",
                            (now - RETENTION,)).fetchall()
    jobs = []
    for row in rows:
        job = _decode(row, now)
        items = []
        for index, item in enumerate(job["items"]):
            items.append({
                "index": index,
                "state": item["state"],
                "reason": item.get("reason", ""),
                "description": item.get("description", ""),
                "display_order": item.get("display_order"),
                "delivery": item.get("delivery", ""),
                "source_host": item.get("source_host", ""),
                "download_host": item.get("download_host", ""),
                "route": item.get("route", ""),
                "error_code": item.get("error_code", ""),
                "http_status": item.get("http_status"),
                "moderation": item.get("moderation", ""),
                "moderation_code": item.get("moderation_code", ""),
                **({"pixiv": item["pixiv"]} if "pixiv" in item else {}),
                "preview": (item.get("moderation_policy") == moderation.POLICY
                            and item.get("moderation") in moderation.SENDABLE
                            and image_path(job["id"], index).is_file()),
            })
        media_scope = json.loads(json.loads(job["scope"])[0])
        jobs.append({key: job[key] for key in ("id", "query", "wanted", "state", "updated", "site")}
                    | {"channel": media_scope[2], "items": items})
    return jobs


def preview(ident, index):
    path = image_path(ident, index)
    now = time.time()
    with db() as conn:
        init(conn)
        row = conn.execute("SELECT items FROM image_jobs WHERE id=? AND created>?",
                           (ident, now - RETENTION)).fetchone()
    items = json.loads(row[0]) if row else []
    if index >= len(items) or not moderation.verify_file(path, items[index]):
        raise ValueError("没有可预览的图片")
    return path


def approve(ident, index, check):
    path = image_path(ident, index)
    now = time.time()
    with db() as conn:
        init(conn)
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM image_jobs WHERE id=? AND created>?",
                           (ident, now - RETENTION)).fetchone()
        job = _decode(row, now)
        if not job or job["state"] not in ("ready", "no_images", "send_failed"):
            raise ValueError("此请求已结束投递或仍在处理中")
        items = job["items"]
        if index >= len(items) or items[index]["state"] != "uncertain":
            raise ValueError("只有视觉判定不确定的图片可人工通过")
        if sum(item["state"] == "pass" for item in items) >= job["wanted"]:
            raise ValueError("本次请求已达到图片数量")
        item = items[index]
        if not check(path, item):
            raise ValueError("图片已变化或不符合当前抓取规则")
        item.update(state="pass", reason="人工复核通过")
        conn.execute("UPDATE image_jobs SET items=?, state='ready', updated=? WHERE id=?",
                     (json.dumps(items, ensure_ascii=False), now, ident))
        from . import conversation_events
        conversation_events.record_manual_image_selection(conn, job, items)
    return {"state": "ready"}
