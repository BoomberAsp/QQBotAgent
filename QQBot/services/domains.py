"""Private wire contracts. Extra parameters are constructed only by the Host."""
from .contracts import PUBLIC

WEB = ("search_web", "web_fetch")
DOMAINS = {
    "growth": ("group_growth_stats", "group_growth_leaderboard"),
    "support": ("lucima_diagnose",),
    "web": WEB,
    "ark": ("list_characters", "search_character_effects", "search_bond_effects",
            "lookup_character_rating", "character_detail", "bond_detail", "calculate_speed",
            "compare_speed_probability", "redeem_code"),
    "document": ("read_file", "summarize_pdf", "parse_battle_screenshots"),
    "media": ("search_images", "discover_images", "find_image_source"),
}


def schema(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def rows(limit):
    return {"type": "array", "maxItems": limit, "items": {"type": "object"}}


STRING = {"type": "string"}
HOSTS = {"type": "array", "items": STRING}
TICKET = {"type": "string", "pattern": "^[0-9a-f]{48}$"}

# No database locator, QQ identity, group ID or unrestricted records on the wire.
GROWTH_MEMBER = {"type": "string", "maxLength": 80}
GROWTH_PERIOD = {"type": "string", "enum": ["", *PUBLIC["group_growth_stats"][1]["properties"]["period"]["enum"]]}

PRIVATE = {
    "group_growth_stats": schema(
        nickname=GROWTH_MEMBER, period=GROWTH_PERIOD,
        values={"type": "object", "additionalProperties": False, "minProperties": 1, "properties": {
            key: {"type": "number"} for key in ("balance", "earned", "exp", "level", "judge")}}),
    "group_growth_leaderboard": schema(
        category=PUBLIC["group_growth_leaderboard"][1]["properties"]["category"],
        period=GROWTH_PERIOD, page={"type": "integer", "minimum": 1, "maximum": 9999},
        entries={"type": "array", "maxItems": 8,
                 "items": schema(nickname=GROWTH_MEMBER, score={"type": "number"})},
        more={"type": "boolean"}),
    "summarize_pdf": schema(ticket=TICKET),
    "read_file": schema(ticket=TICKET, offset={"type": "integer"}),
    "parse_battle_screenshots": schema(ticket=TICKET, mode={"type": "string", "enum": ["full", "light"]}),
    "search_images": schema(query=STRING, limit={"type": "integer", "minimum": 1, "maximum": 6},
                            pixiv={"type": ["object", "null"]}, test_mode={"type": "boolean"}),
    "discover_images": schema(url=STRING, site=STRING, pages=HOSTS, images=HOSTS),
    "find_image_source": schema(action={"type": "string", "enum": ["search", "verify_source", "lookup_watermark"]},
                                target=STRING, ticket=STRING),
    "redeem_code": schema(
        scope=PUBLIC["redeem_code"][1]["properties"]["scope"],
        active=rows(30), recent_expired=rows(10), lt=rows(30),
        counts={"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "integer"}},
    ),
    "web_fetch": schema(url={"type": "string"}, group={"type": "boolean"}),
}


def contracts(domain):
    return {name: {"name": name, "description": PUBLIC[name][0] if name in PUBLIC else "Host-authorized " + name,
                   "parameters": PRIVATE[name] if name in PRIVATE else PUBLIC[name][1]}
            for name in DOMAINS[domain]}
