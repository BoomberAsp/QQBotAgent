"""Game data and computation only. No NoneBot imports or chat delivery."""
import asyncio
import inspect
from pathlib import Path

from tools.character_list import list_characters
from tools.character_rating import lookup_character_rating
from tools.character_effects import search_character_effects, search_bond_effects
from tools.legacy_tools import calculate_speed, compare_speed_probability
from .codes import format_codes

QUERIES = {f.__name__: f for f in (
    list_characters, lookup_character_rating, search_character_effects, search_bond_effects,
    calculate_speed, compare_speed_probability, format_codes,
)}
QUERIES["redeem_code"] = QUERIES.pop("format_codes")


async def execute(name, args):
    if name in {"character_detail", "bond_detail"}:
        from tools.character_detail import character_detail_with_card
        from tools.bond_detail import bond_detail_with_card
        lookup = character_detail_with_card if name == "character_detail" else bond_detail_with_card
        text, path = await lookup(**args)
        return [text, Path(path).name if path else None]
    fn = QUERIES[name]
    if inspect.iscoroutinefunction(fn):
        return await fn(**args)
    return await asyncio.to_thread(fn, **args)
