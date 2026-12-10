"""Read-only community ratings for Ark Re:Code role comparisons."""

import asyncio
from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path
import unicodedata

from lib.wiki_catalog import WikiCatalog


_SNAPSHOT = Path(__file__).resolve().parents[1] / "config" / "characters" / "community_ratings.json"
_TIER_ORDER = {tier: index for index, tier in enumerate(("T0", "T0.5", "T1", "T1.5"))}
SCOPES = ("overall", "arena_offense", "arena_defense", "gvg_offense", "gvg_defense", "rta", "pve")


def _term(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


@lru_cache(maxsize=1)
def _snapshot():
    return json.loads(_SNAPSHOT.read_text(encoding="utf-8"))


def _lookup(roles, scope, limit):
    snapshot = _snapshot()
    ratings = snapshot["roles"]
    catalogue = {row["id"].upper(): row for row in WikiCatalog().entries_with_aliases().values() if row["id"]}
    role_ids = catalogue.keys() | ratings.keys()

    def describe(role_id):
        card, rating = catalogue.get(role_id, {}), ratings.get(role_id, {})
        return {
            "role_id": role_id,
            "name": card.get("name_cn") or rating.get("name") or role_id,
            "release_status": card.get("release_status", "unknown"),
            "tier": rating.get("tier"),
            "source_row": rating.get("sourceRow"),
        }

    result = {
        "source": snapshot["source"], "updated_on": snapshot["updatedOn"], "field": snapshot["field"],
        "rating_scope": "overall", "requested_scope": scope, "scope_matches": scope == "overall",
        "coverage": len(ratings),
    }
    if not roles:
        ordered = sorted(ratings, key=lambda rid: (_TIER_ORDER[ratings[rid]["tier"]], ratings[rid]["sourceRow"]))
        result["items"] = [describe(rid) for rid in ordered
                           if catalogue.get(rid, {}).get("release_status") != "unreleased"][:limit]
        return result

    aliases = defaultdict(set)
    for role_id, row in catalogue.items():
        for name in row["search_terms"]:
            aliases[_term(name)].add(role_id)
    for role_id, row in ratings.items():
        aliases[_term(row["name"])].add(role_id)
    items = []
    for query in roles:
        term = _term(query)
        role_id = term.upper()
        matches = {role_id} if role_id in role_ids else aliases.get(term, set())
        if len(matches) == 1:
            entry = describe(next(iter(matches)))
            items.append({"query": query, "status": "rated" if entry["tier"] else "unrated", **entry})
        elif matches:
            items.append({"query": query, "status": "ambiguous",
                          "candidates": [{"role_id": rid, "name": describe(rid)["name"]}
                                         for rid in sorted(matches)[:5]]})
        else:
            items.append({"query": query, "status": "unknown"})
    result["items"] = items
    return result


async def lookup_character_rating(roles=None, scope="overall", limit=8):
    """Look up names or IDs exactly, or return a small overall shortlist."""
    if not isinstance(scope, str) or scope not in SCOPES:
        return "[Error] 无效的强度评级场景。"
    if type(limit) is not int or not 1 <= limit <= 12:
        return "[Error] limit 必须是 1 到 12 之间的整数。"
    if roles is not None and (
        not isinstance(roles, list) or not 1 <= len(roles) <= 12
        or any(not isinstance(name, str) or not 1 <= len(name.strip()) <= 64 for name in roles)
    ):
        return "[Error] roles 必须包含 1 至 12 个角色名、别名或 ID，或省略以获取综合候选。"
    try:
        result = await asyncio.to_thread(_lookup, roles, scope, limit)
    except (OSError, ValueError, KeyError, TypeError):
        return "[Error] 暂时无法读取社区强度表。"
    return json.dumps(result, ensure_ascii=False)
