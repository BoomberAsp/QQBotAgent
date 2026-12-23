"""Independent user-facing profile editor. The administrator panel stays on its own origin."""

import json
import logging
import os
import sys
from functools import lru_cache
from pathlib import Path

from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

ROOT = Path(__file__).resolve().parent
BOT_DIR = ROOT / "QQBot"
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))

from agent import growth_collection as collection, growth_profiles as profiles, profile_editor as editor
from agent import growth_media, profile_generation as generation
from agent.group_state import GroupStore
from lib.paths import user_data_root

STATIC = ROOT / "public_profile_ui"
log = logging.getLogger(__name__)


async def read_body(request, limit):
    data = bytearray()
    try:
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                raise HTTPException(413, "文件或请求超过大小限制。")
            data.extend(chunk)
    except ClientDisconnect:
        raise HTTPException(400, "上传已中断。") from None
    return bytes(data)


def create_app(*, origin=None, store=None):
    if origin is None:
        config = dotenv_values(BOT_DIR / ".env")
        for name in ("USER_DATA_ROOT", "GROUP_DATA_ROOT", "GROUP_DATA_MOUNT",
                     "GROWTH_IMAGE_PRICE", "GROWTH_IMAGE_DAILY_LIMIT", "GROWTH_IMAGE_CONCURRENCY"):
            if config.get(name):
                os.environ.setdefault(name, config[name])
        origin = os.environ.get("PROFILE_EDITOR_URL") or config.get("PROFILE_EDITOR_URL") or "http://127.0.0.1:8094"
    origin = editor.editor_origin(origin)
    if not origin:
        raise ValueError("缺少主页编辑器地址。")
    secure = origin.startswith("https://")
    cookie = "__Host-qq-profile" if secure else "qq-profile-local"

    @lru_cache(maxsize=1)
    def get_store():
        return store or GroupStore(os.environ.get("GROUP_DATA_ROOT") or Path(user_data_root()).parent / "groups_store")

    app = FastAPI(title="QQBotAgent 主页编辑器", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/assets", StaticFiles(directory=STATIC), name="assets")

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; "
                                       "object-src 'none'; base-uri 'none'; form-action 'self'",
        })
        return response

    @app.exception_handler(HTTPException)
    async def http_error(_request, error):
        return JSONResponse({"error": error.detail}, status_code=error.status_code, headers=error.headers)

    def write_origin(request):
        if request.headers.get("origin") != origin:
            raise HTTPException(403, "请从主页编辑器发起操作。")

    async def json_body(request):
        write_origin(request)
        if request.headers.get("content-type", "").partition(";")[0].strip() != "application/json":
            raise HTTPException(415, "需要 JSON 请求。")
        try:
            value = json.loads(await read_body(request, 16 * 1024))
        except (ValueError, RecursionError):
            raise HTTPException(400, "请求格式无效。") from None
        if not isinstance(value, dict):
            raise HTTPException(400, "请求格式无效。")
        return value

    async def call(fn, *args, **kwargs):
        try:
            return await run_in_threadpool(fn, get_store(), *args, **kwargs)
        except editor.Unauthorized as exc:
            raise HTTPException(401, str(exc)) from None
        except collection.SlotOccupied:
            raise HTTPException(409, "立绘槽位已被占用或已经变更，请刷新上传状态后重新选择槽位。") from None
        except profiles.LayoutConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except (KeyError, FileNotFoundError):
            raise HTTPException(404, "图片或记录不存在。") from None

    async def signed_in(request):
        return await call(editor.session, request.cookies.get(cookie))

    def rebuild_profile(current):
        # Keep completed edits and transactions usable if their cached image cannot be rebuilt.
        try:
            profiles.schedule(get_store(), current.scope, current.actor)
        except (OSError, ValueError):
            log.warning("Could not schedule profile cache rebuild", exc_info=True)

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.post("/api/pair")
    async def pair(request: Request):
        body = await json_body(request)
        link = body.get("request")
        if not isinstance(link, str) or len(link) != 32:
            raise HTTPException(400, "请从 QQ 群打开编辑链接。")
        token, code = await call(editor.begin_pair, link)
        response = JSONResponse({"code": code})
        response.set_cookie(cookie, token, max_age=editor.SESSION_TTL + editor.PAIR_TTL,
                            secure=secure, httponly=True, samesite="strict", path="/")
        return response

    @app.get("/api/session")
    async def status(request: Request):
        try:
            result = await call(editor.session, request.cookies.get(cookie), pending=True)
        except HTTPException as error:
            if error.status_code == 401:
                return {"state": "new"}
            raise
        return {"state": "ready" if result else "pending"}

    @app.post("/api/logout")
    async def logout(request: Request):
        write_origin(request)
        await call(editor.logout, request.cookies.get(cookie))
        response = JSONResponse({"ok": True})
        response.delete_cookie(cookie, path="/", secure=secure, httponly=True, samesite="strict")
        return response

    @app.get("/api/editor")
    async def editor_data(request: Request):
        return await call(editor.editor_state, await signed_in(request))

    @app.put("/api/visibility")
    async def visibility(request: Request):
        current = await signed_in(request)
        result = await call(editor.set_visibility, current, await json_body(request))
        rebuild_profile(current)
        return result

    @app.get("/api/badges/{key}")
    async def badge(request: Request, key: str):
        await signed_in(request)
        if key not in editor.growth.BADGES:
            raise HTTPException(404, "徽章不存在。")
        path = editor.render.PROFILE_ART / "badges" / f"{key}.png"
        if not path.is_file():
            raise HTTPException(404, "徽章图片不存在。")
        return FileResponse(path, media_type="image/png")

    @app.get("/api/items/{key}/image/{slot}")
    async def item_image(request: Request, key: str, slot: int):
        current = await signed_in(request)
        if not 0 <= slot <= 3:
            raise HTTPException(404, "槽位不存在。")
        return Response(await call(editor.item_preview, current, key, slot), media_type="image/png")

    @app.put("/api/draft")
    async def save(request: Request):
        current = await signed_in(request)
        body = await json_body(request)
        version, prior = body.get("layout_version"), body.get("prior")
        if type(version) is not int or (prior is not None and not isinstance(prior, str)):
            raise HTTPException(400, "缺少布局版本。")
        return await call(editor.save_draft, current, version, prior, body.get("layout"))

    @app.delete("/api/draft")
    async def discard(request: Request):
        current = await signed_in(request)
        token = (await json_body(request)).get("token")
        if not isinstance(token, str):
            raise HTTPException(400, "缺少草稿编号。")
        await call(editor.discard_draft, current, token)
        return {"ok": True}

    @app.get("/api/preview")
    async def preview(request: Request):
        return Response(await call(editor.draft_preview, await signed_in(request)), media_type="image/png")

    @app.post("/api/publish")
    async def publish(request: Request):
        current = await signed_in(request)
        token = (await json_body(request)).get("token")
        if not isinstance(token, str) or not token:
            raise HTTPException(400, "缺少草稿编号。")
        await call(editor.publish_draft, current, token)
        rebuild_profile(current)
        return {"published": True}

    @app.get("/api/generation")
    async def generation_state(request: Request):
        return await call(generation.state, await signed_in(request))

    @app.post("/api/generation/references")
    async def generation_reference(request: Request):
        write_origin(request)
        current = await signed_in(request)
        return await call(generation.stage_reference, current, await read_body(request, editor.UPLOAD_LIMIT))

    @app.post("/api/generation/preview")
    async def generation_preview(request: Request):
        current = await signed_in(request)
        body = await json_body(request)
        reference = body.get("reference")
        brief, reference_path = await call(generation.check_preview, current, body.get("description"), reference)
        prompt = await growth_media._expand(brief, reference=reference_path, standalone=True)
        return await call(generation.prepare, current, prompt, reference, brief)

    @app.delete("/api/generation/preview")
    async def generation_cancel(request: Request):
        current = await signed_in(request)
        await call(generation.cancel, current, (await json_body(request)).get("id"))
        return {"ok": True}

    @app.post("/api/generation/quotes")
    async def generation_quote(request: Request):
        write_origin(request)
        return await call(generation.quote, await signed_in(request))

    @app.post("/api/generation/purchase")
    async def generation_purchase(request: Request):
        current = await signed_in(request)
        purchased = await call(generation.purchase, current, (await json_body(request)).get("id"))
        if "quota" in purchased:
            rebuild_profile(current)
        return purchased

    @app.post("/api/generation/jobs")
    async def generation_job(request: Request):
        current = await signed_in(request)
        job, payload = await call(generation.reserve, current, (await json_body(request)).get("id"))
        if payload:
            prompt, reference = payload
            growth_media._launch(get_store(), job, prompt, reference, temporary_reference=reference)
        return {"id": job["id"], "state": job["state"]}

    @app.get("/api/generation/jobs/{ident}/image")
    async def generation_image(request: Request, ident: str):
        path = await call(generation.result_path, await signed_in(request), ident)
        return FileResponse(path, media_type="image/png")

    @app.post("/api/generation/jobs/{ident}/review")
    async def generation_review(request: Request, ident: str):
        write_origin(request)
        return await call(generation.review, await signed_in(request), ident)

    @app.post("/api/uploads/{key}")
    async def upload(request: Request, key: str):
        write_origin(request)
        current = await signed_in(request)
        return await call(editor.upload_image, current, key, await read_body(request, editor.UPLOAD_LIMIT))

    @app.get("/api/uploads/{ident}/image")
    async def upload_image(request: Request, ident: str):
        current = await signed_in(request)
        return Response(await call(editor.upload_preview, current.scope, ident, current=current), media_type="image/png")

    @app.delete("/api/uploads/{ident}")
    async def withdraw(request: Request, ident: str):
        write_origin(request)
        await call(editor.withdraw_upload, await signed_in(request), ident)
        return {"ok": True}

    return app


app = create_app()
