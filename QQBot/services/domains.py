"""Private wire contracts. Extra parameters are constructed only by the Host."""
from .contracts import PUBLIC

WEB = ("search_web", "web_fetch")
DOMAINS = {"web": WEB, "ark": tuple(k for k in PUBLIC if k not in WEB)}


def schema(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def rows(limit):
    return {"type": "array", "maxItems": limit, "items": {"type": "object"}}


PRIVATE = {
    "redeem_code": schema(
        scope=PUBLIC["redeem_code"][1]["properties"]["scope"],
        active=rows(30), recent_expired=rows(10), lt=rows(30),
        counts={"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "integer"}},
    ),
    "web_fetch": schema(url={"type": "string"}, group={"type": "boolean"}),
}


def contracts(domain):
    return {name: {"name": name, "description": PUBLIC[name][0],
                   "parameters": PRIVATE.get(name, PUBLIC[name][1])}
            for name in DOMAINS[domain]}
