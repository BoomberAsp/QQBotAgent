"""Administration endpoints for the local HSR instance."""

import json
from threading import Lock

from fastapi import APIRouter, HTTPException, Request

from QQBot import instances
from . import config_editor, data_reader, group_admin
from agent.group_service import GroupService
from agent.group_state import GroupStore

router = APIRouter(prefix="/api/hsr")
_settings_lock = Lock()
_permission_fields = ("QQ_OFFICIAL_SUPERUSERS", "QQ_OFFICIAL_VIP_USERS")


def _read_settings() -> dict:
    root = instances.instance_root()
    state = config_editor.json_config_read(root / "data" / "personality_config.json", {"default": "herta"})
    if "error" in state:
        raise HTTPException(422, "星穹铁道人格设置文件无效")
    permissions = config_editor.permissions_read(env_file=root / ".env")
    return {
        "default_persona": json.loads(state["content"])["default"],
        "personas": list(instances.HSR_PERSONAS),
        "permissions": {key: permissions[key] for key in _permission_fields},
    }


def _save_settings(data: dict) -> dict:
    with _settings_lock:
        try:
            root = instances.prepare_state()
        except (OSError, ValueError) as error:
            raise HTTPException(400, str(error)) from None
        if set(data) == {"default_persona"} and data["default_persona"] in instances.HSR_PERSONAS:
            result = config_editor.json_config_write(
                root / "data" / "personality_config.json", json.dumps({"default": data["default_persona"]}),
                backup_dir=root / "backups",
            )
        elif set(data) == set(_permission_fields) and all(isinstance(data[key], str) for key in data):
            result = config_editor.permissions_write(
                qq_official_superusers=data[_permission_fields[0]], qq_official_vip_users=data[_permission_fields[1]],
                env_file=root / ".env", backup_dir=root / "backups",
            )
        else:
            raise HTTPException(400, "请填写有效的星穹铁道人格或 QQ 官方权限名单")
        if "error" in result:
            raise HTTPException(400, result["error"])
        return _read_settings()


def _group_service() -> GroupService:
    root = instances.prepare_state()
    return GroupService(GroupStore(root / "data" / "groups_store", mount_env=None))


@router.get("/settings")
def settings():
    return _read_settings()


@router.put("/settings")
async def save_settings(request: Request):
    data, _ = await group_admin.payload(request, revision=False)
    return await group_admin.call(_save_settings, data)


@router.get("/sessions")
def sessions():
    return data_reader.sessions_list(instances.instance_root() / "data" / "sessions")


@router.get("/groups")
async def groups():
    def listing():
        return _group_service().listing()
    return await group_admin.call(listing)


@router.get("/groups/{gid}")
async def group(gid: str):
    def detail():
        service = _group_service()
        return service.snapshot(service.scope(gid))
    return await group_admin.call(detail)


@router.put("/groups/{gid}")
async def save_group(gid: str, request: Request):
    data, revision = await group_admin.payload(request)
    if set(data) - {"memo", "quiet", "persona", "history",
                    "announcements_enabled", "welcome_enabled", "welcome_template"}:
        raise HTTPException(400, "包含不可写字段")
    if "persona" in data and data["persona"] not in instances.HSR_PERSONAS:
        raise HTTPException(400, "请选择星穹铁道人格")

    def save():
        service = _group_service()
        scope = service.scope(gid)
        service.patch(scope, data, "webui", "admin", revision)
        return service.snapshot(scope)

    return await group_admin.call(save)
