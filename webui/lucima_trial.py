"""Panel controls for the Lucima trial invitation store."""
import os
import re
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import config
from lucima_bridge.trial_access import admin_credential

router = APIRouter()
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{16}\Z")


def failure(message, status=503):
    return JSONResponse({"detail": message}, status_code=status, headers={"Cache-Control": "no-store"})


async def bridge_request(method, suffix="", payload=None):
    explicit = os.environ.get("LUCIMA_TRIAL_ADMIN_TOKEN") or config.bot_env("LUCIMA_TRIAL_ADMIN_TOKEN")
    internal = os.environ.get("LUCIMA_INTERNAL_TOKEN") or config.bot_env("LUCIMA_INTERNAL_TOKEN")
    token = admin_credential(explicit, internal)
    base = os.environ.get("LUCIMA_INTERNAL_URL") or config.bot_env("LUCIMA_INTERNAL_URL", "http://127.0.0.1:8092")
    if not token:
        return failure("管理面板无法读取有效的 Lucima 内部令牌或体验管理密钥。")
    try:
        parsed = urlsplit(base)
        loopback = parsed.hostname in {"127.0.0.1", "::1"} and parsed.port != 0
    except ValueError:
        loopback = False
    if (not loopback or parsed.scheme != "http" or parsed.username or parsed.password or parsed.query
            or parsed.fragment or parsed.path not in ("", "/")):
        return failure("体验管理需要同机的 Lucima 回环地址。请检查 LUCIMA_INTERNAL_URL。")
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=6) as client:
            response = await client.request(method, base.rstrip("/") + "/internal/trial/invites" + suffix,
                                            json=payload, headers={"Authorization": "Bearer " + token})
        if response.status_code == 403:
            return failure("桥接服务拒绝邀请码管理。请确认两端版本一致，并核对两端配置的内部令牌或体验管理密钥。")
        return JSONResponse(response.json(), status_code=response.status_code, headers={"Cache-Control": "no-store"})
    except (httpx.HTTPError, ValueError):
        return failure("暂时无法连接璐茜玛桥接服务。")


def mutation_origin(request):
    try:
        origin = urlsplit(request.headers.get("Origin", ""))
    except ValueError:
        return False
    if (origin.scheme not in {"https", "http"} or not origin.hostname or origin.username or origin.password
            or origin.path or origin.query or origin.fragment):
        return False
    fetch_site = request.headers.get("Sec-Fetch-Site")
    if fetch_site is not None:
        # The browser generates this header; a reverse proxy may replace Host.
        return fetch_site == "same-origin"
    return origin.netloc == request.url.netloc


@router.get("/lucima-trial")
async def page(request: Request):
    from .main import _render

    return _render(request, "lucima-trial.html")


@router.get("/api/lucima-trial/invites")
async def entries():
    return await bridge_request("GET")


@router.post("/api/lucima-trial/invites")
async def create(request: Request):
    if not mutation_origin(request):
        return failure("请从管理面板操作。", 403)
    try:
        data = await request.json()
    except ValueError:
        return failure("备注格式无效。", 400)
    note = data.get("note", "") if isinstance(data, dict) else None
    if not isinstance(note, str) or len(note) > 120:
        return failure("备注格式无效。", 400)
    return await bridge_request("POST", payload={"note": note})


@router.delete("/api/lucima-trial/invites/{invite}")
async def remove(request: Request, invite: str):
    if not mutation_origin(request) or not IDENTIFIER.fullmatch(invite):
        return failure("请求无效。", 403)
    return await bridge_request("DELETE", "/" + invite)
