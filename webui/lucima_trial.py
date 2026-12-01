"""Panel controls for the Lucima trial invitation store."""
import os
import re
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import config

router = APIRouter()
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{16}\Z")


def failure(message, status=503):
    return JSONResponse({"detail": message}, status_code=status)


async def bridge_request(method, suffix="", payload=None):
    token = os.environ.get("LUCIMA_TRIAL_ADMIN_TOKEN") or config.bot_env("LUCIMA_TRIAL_ADMIN_TOKEN")
    base = os.environ.get("LUCIMA_INTERNAL_URL") or config.bot_env("LUCIMA_INTERNAL_URL", "http://127.0.0.1:8092")
    parsed = urlsplit(base)
    if (len(token) < 32 or parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1"}
            or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
        return failure("请为管理面板与桥接服务配置同一个体验管理密钥。")
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=6) as client:
            response = await client.request(method, base.rstrip("/") + "/internal/trial/invites" + suffix,
                                            json=payload, headers={"Authorization": "Bearer " + token})
        if response.status_code == 403:
            return failure("桥接服务拒绝管理请求，请核对体验管理密钥。")
        return JSONResponse(response.json(), status_code=response.status_code, headers={"Cache-Control": "no-store"})
    except (httpx.HTTPError, ValueError):
        return failure("暂时无法连接璐茜玛桥接服务。")


def mutation_origin(request):
    origin = urlsplit(request.headers.get("Origin", ""))
    return origin.scheme in {"https", "http"} and origin.netloc == request.url.netloc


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
