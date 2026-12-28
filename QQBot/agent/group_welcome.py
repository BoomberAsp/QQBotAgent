"""Event-driven group welcomes. The chat agent cannot trigger a send."""
import asyncio
import hashlib
import re
import time

from loguru import logger

from .group_state import key

DEFAULT_TEXT = "欢迎加入本群！请先看看群公告，有问题可以 @ 我。"
BATCH_SECONDS = 3
_pending = {}


TOOL = "configure_group_welcome"
DESCRIPTION = (
    "仅在管理员明确要求管理本群入群欢迎时调用。无参数查看当前设置。"
    "变更只生成待本人确认的预览，不能宣称已生效。不会向新成员发送消息。"
)
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "enabled": {"type": "boolean", "description": "开启或关闭本群入群欢迎，省略则保留原设置"},
        "template": {"type": "string", "maxLength": 200,
                     "description": "欢迎语纯文本，支持 {人数}。空字符串恢复默认，省略则保留原文"},
    },
}


def describe(config):
    state = "开启" if config["welcome_enabled"] else "关闭"
    return [f"入群欢迎：{state}", "欢迎语：" + (config["welcome_template"] or DEFAULT_TEXT)]


async def configure_group_welcome(enabled=None, template=None):
    from .group_runtime import current_group_run, get_store

    run = current_group_run.get()
    if not run or run.autonomous or TOOL not in run.tools or not run.valid():
        return "只有本群管理员或机器人管理员可管理入群欢迎。"
    changes = {}
    if enabled is not None:
        if type(enabled) is not bool:
            return "开关需要布尔值。"
        changes["welcome_enabled"] = enabled
    if template is not None:
        try:
            validate_template(template)
        except ValueError as exc:
            return str(exc)
        changes["welcome_template"] = template
    if not changes:
        return "\n".join(describe(get_store().group(run.scope)["config"]))
    # Never issue a reusable command or write configuration from model arguments.
    run.welcome_change = changes
    return "已准备入群欢迎设置预览，尚未生效，稍后由系统发送确认选项。"


def preview(store, state, view, changes):
    from .group_commands import operation_button
    from .group_reply import GroupReply
    from .group_service import GroupService
    from .group_state import identity_for, scope_for

    # The existing group action verifies actor, scope, role and revision on consumption.
    button = operation_button(GroupService(store), scope_for(view), identity_for(view),
                              "确认设置", {"kind": "patch", "patch": changes}, state["config_revision"])
    lines = describe({**state["config"], **changes})
    lines.append("尚未修改。请发起人在 10 分钟内确认，忽略即可取消。")
    if view.member_events_enabled is False:
        lines.append("本实例尚未订阅群成员事件，请机器人管理员开启 group_members 并重启。")
    return GroupReply("入群欢迎设置预览", lines, [[button]], command_fallback=True)


def validate_template(text):
    if not isinstance(text, str) or len(text) > 200 or (text and not text.strip()):
        raise ValueError("欢迎语需为 1 到 200 字的纯文本。")
    if re.search(r"[\x00-\x1f<>]|\[CQ:|[{}]", text.replace("{人数}", ""), re.I):
        raise ValueError("欢迎语仅支持单行纯文本和 {人数}，不支持消息标签。")


def _enabled(config):
    from .group_runtime import quiet_now

    return (config["welcome_enabled"] and config["status"] == "active"
            and config["active_enabled"] and not quiet_now(config["quiet"]))


async def welcome(store, *, platform, bot_id, group_id, member_id, timestamp, send,
                  event_id="", check_active=None):
    """Batch nearby joins, then re-check platform consent and local policy.

    The first handler owns the batch. Other handlers only add a member, so
    there's no detached background task to survive shutdown or a config reset.
    """
    if not all((bot_id, group_id, member_id)) or member_id == bot_id:
        return
    if not -60 <= time.time() - timestamp <= 300:
        return  # avoid stale reconnect backlogs
    scope = key(platform, bot_id, "group", group_id)
    state = store.group(scope)
    if not _enabled(state["config"]):
        return
    identity = event_id or key(member_id, int(timestamp))
    event = "welcome:" + hashlib.sha256(identity.encode()).hexdigest()
    if not store.claim(scope, event):
        return

    batch = (scope, state["generation"])
    if batch in _pending:
        _pending[batch].add(member_id)
        return
    members = _pending[batch] = {member_id}
    try:
        await asyncio.sleep(BATCH_SECONDS)
        if check_active:
            # On QQ the bot's member_openid differs from its app ID.
            own_member = await asyncio.wait_for(check_active(), timeout=5)
            if not own_member:
                return
            members.discard(own_member)
    except Exception as exc:
        logger.warning("Welcome permission check failed ({}): {}", platform, type(exc).__name__)
        return
    finally:
        _pending.pop(batch, None)

    current = store.group(scope)
    config = current["config"]
    if not members or current["generation"] != state["generation"] or not _enabled(config):
        return
    if not store.reserve_auto(scope, config):
        return
    text = (config["welcome_template"] or DEFAULT_TEXT).replace("{人数}", str(len(members)))
    mentions = sorted(members) if len(members) <= 5 else []
    try:
        delivered = await asyncio.wait_for(send(mentions, text), timeout=10)
        outcome = "sent" if delivered else "failed"
    except Exception as exc:
        # A timeout can follow a successful send. Don't retry an uncertain delivery.
        logger.warning("Group welcome failed ({}): {}", platform, type(exc).__name__)
        outcome = "uncertain"
    store.delivery(scope, event, outcome)
