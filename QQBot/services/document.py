"""Parse only per-call snapshots, never an LLM-supplied filesystem path."""
import asyncio

from .resources import consume


async def execute(name, args):
    paths = consume(name, args["ticket"])
    if name == "parse_battle_screenshots":
        from tools.battle_parser import parse_battle_screenshots
        return await parse_battle_screenshots([str(p) for p in paths], args["mode"], repair_paths=False)

    from tools import builtin_tools, file_tools
    from agent.context import _current_user_workspace
    path, = paths
    token = _current_user_workspace.set(str(path.parent))
    try:
        if name == "summarize_pdf":
            return await asyncio.to_thread(builtin_tools.summarize_pdf, str(path), page_limit=200)
        if path.suffix.lower() == ".pdf":
            return await asyncio.to_thread(file_tools._read_pdf_file, str(path), page_limit=200)
        if path.suffix.lower() in file_tools._TEXT_EXTENSIONS:
            return await asyncio.to_thread(file_tools._read_text_file, str(path), offset=max(0, args["offset"]))
        return await file_tools.read_file(str(path), args["offset"])
    finally:
        _current_user_workspace.reset(token)
