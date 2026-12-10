"""Public browser endpoints and loopback-only invitation management."""
from __future__ import annotations

import hmac
import base64
import mimetypes
import os
from pathlib import Path
import re
import secrets
import time

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from .service import COMPLETED_LOGIN_LINK, TICKET_TTL, WebJob, read_auth
from .trial_access import admin_credential
from .trial import CONFIRMATIONS, ERROR_EXPIRED, LOCAL_POSTS, TRIAL_COOKIE, TRIAL_GATE_TTL, TRIAL_SESSION_TTL, TRIAL_TOKEN, Session

router = APIRouter()
FILES = Path(__file__).resolve().parent
PUBLIC_ID = re.compile(r"[A-Za-z0-9_-]{16}\Z")
MAX_BODY = 8 * 1024 * 1024
SAFE_FILES = {".html", ".js", ".css", ".json", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico",
              ".woff", ".woff2", ".mp3", ".ogg", ".wav", ".wasm", ".webm", ".mp4", ".bin"}


def trial(request):
    return request.app.state.trial


def cookie(request):
    token = request.cookies.get(TRIAL_COOKIE, "")
    return token if TRIAL_TOKEN.fullmatch(token) else ""


def set_cookie(response, token, lifetime):
    response.set_cookie(TRIAL_COOKIE, token, max_age=lifetime, secure=True, httponly=True, samesite="strict", path="/")
    return response


def error(status, detail):
    return JSONResponse({"detail": detail, "message": detail}, status_code=status)


def same_origin(request):
    return request.headers.get("Origin") == trial(request).bridge.public_origin


async def body(request, maximum=8192):
    from .web import json_body
    if maximum == 8192:
        return await json_body(request)
    if request.headers.get("content-type", "").partition(";")[0].lower() != "application/json":
        return None
    import json

    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > maximum:
            return None
        raw.extend(chunk)
    try:
        result = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        return None
    return result if isinstance(result, dict) else None


@router.get("/app")
async def app_redirect():
    return RedirectResponse("/app/", 307)


@router.get("/app/")
async def app_page(request: Request):
    app = trial(request)
    if not app.session(cookie(request)):
        return FileResponse(FILES / "trial.html", media_type="text/html")
    page = app.root / "frontend/index.html"
    if not page.is_file():
        return error(503, "网页资源未安装。")
    content = web_paths(page.read_bytes()).replace(
        b"</head>", b'<link rel="stylesheet" href="/app/trial-toolbar.css"><script src="/app/web-mode.js"></script></head>', 1)
    return Response(content, media_type="text/html")


@router.get("/app/entry.js")
async def entry_js():
    return FileResponse(FILES / "trial-entry.js", media_type="application/javascript")


@router.get("/app/trial-toolbar.css")
async def toolbar_style(request: Request):
    if not trial(request).session(cookie(request)):
        return error(401, ERROR_EXPIRED)
    return Response(
        ".trial-toolbar{position:fixed;z-index:999;top:.5rem;right:.5rem;display:flex;align-items:center;"
        "gap:.5rem;padding:.25rem .5rem;border-radius:8px;background:#172030;color:#fff;font-size:.8rem}"
        ".trial-toolbar button{font:inherit;color:inherit;background:transparent;border:1px solid #8791a1;"
        "border-radius:5px;padding:.25rem .4rem;cursor:pointer}",
        media_type="text/css",
    )


@router.get("/app/web-mode.js")
async def web_mode_js(request: Request):
    if not trial(request).session(cookie(request)):
        return error(401, ERROR_EXPIRED)
    return FileResponse(FILES / "trial-mode.js", media_type="application/javascript")


def web_paths(content):
    result = re.sub(rb"(?<!/app)/(?=(?:static|assets)/)", b"/app/", content)
    return result.replace(b"/api/encyclopedia/objects/", b"/app/api/encyclopedia/objects/")


@router.get("/app/static/{name:path}")
@router.get("/app/assets/{name:path}")
async def static_asset(request: Request, name: str):
    kind = request.url.path.split("/", 3)[2]
    app = trial(request)
    if not app.session(cookie(request)):
        return error(401, ERROR_EXPIRED)
    base = (app.root / ("frontend" if kind == "static" else "assets")).resolve()
    path = (base / name).resolve()
    if not path.is_relative_to(base) or path.suffix not in SAFE_FILES or not path.is_file():
        return error(404, "文件不存在。")
    if path.suffix in {".js", ".html", ".css", ".json"}:
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return Response(web_paths(path.read_bytes()), media_type=mime)
    return FileResponse(path)


@router.post("/app/auth/start")
async def start(request: Request):
    app = trial(request)
    if not same_origin(request):
        return error(403, "请从体验入口继续。")
    data = await body(request) or {}
    key = data.get("key")
    if not isinstance(key, str) or key and not TRIAL_TOKEN.fullmatch(key):
        return error(400, "邀请码格式无效。")
    address = request.client.host if request.client else "unknown"
    token, message = app.start(key, address)
    if not token:
        return error(403, message)
    return set_cookie(JSONResponse({"state": "qq"}), token, TRIAL_GATE_TTL)


@router.post("/app/auth/claim")
async def claim(request: Request):
    app = trial(request)
    if not same_origin(request):
        return error(403, "请从体验入口继续。")
    data = await body(request) or {}
    secret = data.get("ticket")
    gate = app.gate(cookie(request))
    if not gate:
        return error(401, "请先输入邀请码，或选择已激活用户继续。")
    if not isinstance(secret, str) or not TRIAL_TOKEN.fullmatch(secret):
        return error(410, "请在 QQ 重新获取体验链接。")
    result = app.bridge.claim(secret, gate.browser, purpose="trial")
    if isinstance(result, str):
        return error(410, result)
    gate.browser, _, _ = result
    return await auth_status(request)


@router.get("/app/auth/status")
async def auth_status(request: Request):
    app = trial(request)
    token = cookie(request)
    if app.session(token):
        return {"state": "ready"}
    gate = app.gate(token)
    if not gate:
        return error(401, "请先输入邀请码，或选择已激活用户继续。")
    if not gate.browser:
        return {"state": "qq"}
    selected = app.bridge.browser_ticket(gate.browser, purpose="trial")
    if not selected:
        return error(410, "浏览器核对已失效，请重新打开 QQ 发来的体验链接。")
    ticket, claim = selected
    if not claim.confirmed:
        return {"state": "waiting", "pin": claim.pin, "group": ticket.group}
    invite = app.invites.activate(gate.invite, ticket.owner)
    if not invite:
        app.bridge.close_ticket(ticket, "本次体验申请已结束。请重新输入有效的邀请码。")
        return error(403, "邀请码无效、已撤销或已由其他 QQ 身份激活。")
    if len(app.sessions) >= 256:
        await app.prune()
    if len(app.sessions) >= 256:
        return error(429, "网页会话暂时已满，请稍后再试。")
    app.gates.pop(token, None)
    app.bridge.close_ticket(ticket, COMPLETED_LOGIN_LINK)
    session_token = secrets.token_urlsafe(32)
    app.sessions[session_token] = Session(ticket.owner, invite, time.monotonic() + TRIAL_SESSION_TTL)
    return set_cookie(JSONResponse({"state": "ready"}), session_token, TRIAL_SESSION_TTL)


@router.post("/app/auth/logout")
async def logout(request: Request):
    if not same_origin(request):
        return error(403, "请从体验入口继续。")
    trial(request).sessions.pop(cookie(request), None)
    response = JSONResponse({"ok": True})
    response.delete_cookie(TRIAL_COOKIE, secure=True, httponly=True, samesite="strict", path="/")
    return response


def payload_urls(data):
    if isinstance(data, dict):
        return {key: payload_urls(value) for key, value in data.items()}
    if isinstance(data, list):
        return [payload_urls(value) for value in data]
    if isinstance(data, str) and data.startswith(("/assets/", "/static/", "/api/encyclopedia/objects/")):
        return "/app" + data
    return data


def confirmation_message(app, slot, path, data):
    parts = [app.bridge.accounts.label(slot), CONFIRMATIONS[path]]
    for key, label in (("sceneId", "关卡"), ("teamId", "队伍"), ("family", "活动"), ("index", "档位"),
                       ("rounds", "轮数"), ("action", "操作")):
        value = data.get(key)
        if isinstance(value, (str, int)) and len(str(value)) <= 80:
            parts.append(f"{label} {value}")
    if path == "/api/shop/reset":
        quote = app.bridge.secret_shop_quote if data.get("useGold", True) else None
        if data.get("useGold", True):
            parts.append(f"本次刷新预计消耗 {quote['unitPrice']} 钻石" if quote else "本次消耗以游戏报价为准")
        else:
            parts.append("免费刷新")
        if data.get("autoBuy"):
            parts.append("普通目标按货架金币价自动购买")
    return " · ".join(parts)


async def enqueue(app, session, slot, wire, game):
    if len(app.jobs) >= 200:
        await app.prune()
        if len(app.jobs) >= 200:
            return error(429, "任务记录暂时已满，请稍后再试。")

    async def execute():
        row["started"] = True
        if app.invites.membership(session.owner) != session.invite or session.expires <= time.monotonic():
            return 401, {"detail": ERROR_EXPIRED}
        request = dict(wire)
        if wire["path"] == "/api/connect":
            auth = app.bridge.auth_for(slot)
            if not auth:
                return 409, {"detail": "请在 QQ 完成游戏账号扫码授权。"}
            request["auth"] = auth
        current = app.bridge.vault.record(slot)
        if not current or current[0] != game:
            return 403, {"detail": "当前账号绑定已变更。"}
        if not app.bridge.auth_for(slot):
            return 409, {"detail": "游戏账号授权已过期，请在 QQ 重新扫码。"}
        return await app.remote(session.owner, request)

    job = app.bridge.enqueue_web(slot, execute)
    if not job:
        return error(429, "当前已有排队任务，或执行队列已满。")
    row = {"invite": session.invite, "owner": session.owner, "future": job.outcome,
           "expires": time.monotonic() + 1800, "started": False}
    app.jobs[job.id] = row
    return JSONResponse({"webJob": job.id, "state": "queued"}, status_code=202)


@router.post("/app/confirm/{identifier}")
async def approve(request: Request, identifier: str):
    if not same_origin(request):
        return error(403, "请从体验入口继续。")
    app = trial(request)
    token = cookie(request)
    session = app.session(token)
    entry = app.confirmations.get(identifier)
    if not session or not entry or entry[0] <= time.monotonic() or entry[1] != token:
        return error(410, "操作确认已失效，请重新提交。")
    _, _, slot, wire, game = app.confirmations.pop(identifier)
    return await enqueue(app, session, slot, wire, game)


@router.get("/app/jobs/{identifier}")
async def job_status(request: Request, identifier: str):
    app = trial(request)
    session = app.session(cookie(request))
    row = app.jobs.get(identifier)
    if not session or not row or row["owner"] != session.owner or row["invite"] != session.invite:
        return error(404, "找不到此任务。")
    if not row["future"].done():
        return JSONResponse({"webJob": identifier, "state": "running" if row["started"] else "queued"},
                            status_code=202)
    status, value = row["future"].result()
    return JSONResponse(payload_urls(value), status_code=status)


@router.api_route("/app/api/{name:path}", methods=["GET", "POST"])
async def app_api(request: Request, name: str):
    app = trial(request)
    token = cookie(request)
    session = app.session(token)
    if not session:
        return error(401, ERROR_EXPIRED)
    method = request.method
    if method == "POST" and not same_origin(request):
        return error(403, "请从体验入口继续。")
    if not re.fullmatch(r"[a-zA-Z0-9/_\-.]+", name) or ".." in name:
        return error(404, "接口不存在。")
    path = "/api/" + name
    if method == "GET" and path == "/api/accounts":
        rows = app.account_rows(session.owner)
        return {"accounts": rows}
    if path.startswith(("/api/dev/", "/api/update/")) and path != "/api/update/status":
        return error(404, "此接口由管理员处理。")
    if path in {"/api/login", "/api/accounts/delete", "/api/accounts/restore"}:
        return error(409, "请在原 QQ 会话绑定、解绑或切换游戏账号。")
    if path == "/api/login/saved" and method == "POST":
        path = "/api/connect"
    elif path == "/api/connect":
        return error(404, "接口不存在。")
    data = await body(request, MAX_BODY) if method == "POST" else {}
    if data is None:
        return error(400, "请求格式无效或超过大小限制。")
    query = dict(request.query_params)
    selector = data.pop("account", query.pop("account", None))
    slot = app.slot(session.owner, selector)
    if not slot:
        return error(403, "无法访问该账号。")
    binding = app.bridge.vault.record(slot)
    if selector and not binding:
        return error(403, "无法访问该账号。")
    if binding:
        position = app.bridge.accounts.position_for(slot)
        (query if method == "GET" else data)["account"] = f"slot-{position}"
    wire = {"method": method, "path": path, "body": data, "query": query,
            "binding": binding[0] if binding else None}
    if method == "POST" and path in CONFIRMATIONS:
        if not binding or not app.bridge.auth_for(slot):
            return error(409, "请先在 QQ 核对并授权此游戏账号。")
        if len(app.confirmations) >= 200:
            await app.prune()
            if len(app.confirmations) >= 200:
                return error(429, "待确认操作太多，请稍后再试。")
        identifier = secrets.token_urlsafe(12)
        app.confirmations[identifier] = (time.monotonic() + 120, token, slot, wire, binding[0])
        return JSONResponse({"confirmation": identifier, "detail": confirmation_message(app, slot, path, data)},
                            status_code=428)
    if method == "POST" and path not in LOCAL_POSTS:
        if not binding:
            return error(409, "请先在 QQ 绑定并授权游戏账号。")
        return await enqueue(app, session, slot, wire, binding[0])
    status, value = await app.remote(session.owner, wire)
    if method == "GET" and path.startswith("/api/encyclopedia/objects/") and status == 200:
        return Response(base64.b64decode(value["asset"]), media_type=value["mime"])
    return JSONResponse(payload_urls(value), status_code=status)


def admin_allowed(request):
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        return False
    internal = request.app.state.internal_token.decode()
    token = admin_credential(os.environ.get("LUCIMA_TRIAL_ADMIN_TOKEN", ""), internal)
    return bool(token and hmac.compare_digest(request.headers.get("Authorization", ""), "Bearer " + token))


@router.api_route("/internal/trial/invites", methods=["GET", "POST"])
async def invites(request: Request):
    if not admin_allowed(request):
        return error(403, "Forbidden")
    app = trial(request)
    if request.method == "GET":
        return {"entries": app.invites.entries()}
    data = await body(request) or {}
    note = data.get("note", "")
    if not isinstance(note, str) or len(note) > 120 or any(ord(char) < 32 for char in note):
        return error(400, "备注格式无效。")
    return JSONResponse(app.invites.create(note.strip()), headers={"Cache-Control": "no-store"})


@router.delete("/internal/trial/invites/{identifier}")
async def revoke(request: Request, identifier: str):
    if not admin_allowed(request) or not PUBLIC_ID.fullmatch(identifier):
        return error(403, "Forbidden")
    app = trial(request)
    row = app.invites.revoke(identifier)
    if not row:
        return error(404, "邀请码不存在或已删除。")
    for job in tuple(app.bridge.queue):
        if isinstance(job, WebJob) and app.jobs.get(job.id, {}).get("invite") == identifier:
            app.bridge.queue.remove(job)
            app.bridge.result(job, ERROR_EXPIRED, "cancelled")
    await app.prune()
    return {"ok": True}


@router.post("/internal/trial/renew")
async def renew(request: Request):
    app = trial(request)
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        return error(403, "Forbidden")
    provided = request.headers.get("Authorization", "")
    owner = next((owner for owner, proc in app.runtimes.items()
                  if hmac.compare_digest(provided, "Bearer " + proc.key)), None)
    data = await body(request) or {}
    slot = app.slot(owner, data.get("slot")) if owner and app.invites.membership(owner) else None
    auth = app.bridge.auth_for(slot) if slot else None
    if not auth or auth["user_id"] != data.get("user"):
        return error(403, "授权已失效。")
    answer = await app.bridge.worker({"action": "resume", "auth": auth}, 110)
    updated = read_auth(answer)
    current = app.bridge.auth_for(slot)
    if (not updated or updated["user_id"] != auth["user_id"] or not current
            or current["user_id"] != updated["user_id"] or not app.invites.membership(owner)):
        return error(409, "授权暂时无法续期。")
    if slot in app.bridge.sessions:
        app.bridge.sessions[slot] = (app.bridge.sessions[slot][0], updated)
    app.bridge.vault.update(slot, updated)
    return updated
