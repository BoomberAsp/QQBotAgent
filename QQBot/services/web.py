"""Network access with checked redirects. Leave archive writes to the Host."""
import asyncio
from agent.context import _current_group_id
from tools import builtin_tools


async def execute(name, args):
    captured = []
    capture = builtin_tools.archive_capture.set(captured)
    group = _current_group_id.set("group" if args.pop("group", False) else "")
    try:
        if name == "search_web":
            text = await asyncio.to_thread(builtin_tools.search_web, **args)
        else:
            text = await builtin_tools.web_fetch(**args)
        return {"text": text, "archive": bool(captured), "raw": captured[0] if captured else None}
    finally:
        _current_group_id.reset(group)
        builtin_tools.archive_capture.reset(capture)
