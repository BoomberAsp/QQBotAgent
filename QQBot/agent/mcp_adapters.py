"""All context-sensitive steps run on the caller's task, outside the RPC timeout."""
from pathlib import Path

from services.bridge import current_call


def valid():
    from .group_runtime import current_group_run
    group = current_group_run.get()
    from services.bridge import generation_valid
    guard = generation_valid.get()
    return group.valid() if group is not None else guard is None or guard()


async def dispatch(name, args, local, rpc):
    if not valid():
        return "[Error] 当前会话已失效。"
    if name in {"search_character_effects", "search_bond_effects"}:
        from lib.story_router import active, current_story_scope
        from tools.character_effects import _error
        scope = current_story_scope.get()
        if scope is not None and (scope.game != "ark_re" or not active(scope)):
            return _error("本轮没有有效的 Ark 资料作用域。")
        result = await rpc(**args)
        if scope is not None and not active(scope):
            return _error("本轮 Ark 资料作用域已失效。")
        return result
    if name in {"read_file", "summarize_pdf"}:
        from .group_documents import remote_document
        return await remote_document(name, rpc, **args)
    if name in {"group_growth_stats", "group_growth_leaderboard",
                "lucima_diagnose", "redeem_code", "parse_battle_screenshots", "find_image_source",
                "discover_images", "search_images"}:
        token = current_call.set(rpc)
        try:
            return await local(**args)
        finally:
            current_call.reset(token)

    if name == "web_fetch":
        from .context import _current_group_id
        from .group_runtime import current_group_run
        args = dict(args, group=bool(_current_group_id.get() or current_group_run.get()))
    data = await rpc(**args)
    if name in {"web_fetch", "search_web"}:
        from tools.builtin_tools import _archive_tool_result
        text = data["text"]
        if data["archive"]:
            text += _archive_tool_result(name, (args["url"] if name == "web_fetch" else args["query"]).strip(), text, data["raw"])
        return text
    if name in {"character_detail", "bond_detail"}:
        from tools import character_detail, bond_detail
        from tools.card_renderer import _CARD_DIR, _BOND_CARD_DIR
        module, folder = ((character_detail, _CARD_DIR) if name == "character_detail"
                          else (bond_detail, _BOND_CARD_DIR))
        text, filename = data
        if filename and Path(filename).name == filename:
            path = Path(folder) / filename
            if (path.suffix.lower() in {".png", ".jpg", ".webp"} and path.is_file()
                    and not path.is_symlink() and path.stat().st_size <= 12 * 1024 * 1024):
                return await module.deliver_card(text, str(path))
        return text
    if name == "calculate_speed" and data.startswith("敌方估速"):
        from tools.legacy_tools import reserve_speed_buttons
        reserve_speed_buttons()
    return data
