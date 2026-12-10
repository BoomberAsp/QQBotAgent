"""Opt-in, metadata-only diagnostics around official QQ group event validation."""

import json
import re
import time
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit

from nonebot import logger
from nonebot.adapters.qq.event import (
    GroupAtMessageCreateEvent, GroupMessageCreateEvent, register_event_class,
)
from pydantic import model_validator


LEASE = Path(__file__).resolve().parents[1] / "data" / "qq_card_diagnostic.json"
_MAX_LEASE_SECONDS = 600
_ARK_KEYS = ("ark_data", "ark")
_URL_FIELDS = {"url", "jumpurl", "qqdocurl", "shareurl", "contenturl", "webpageurl", "link"}
_FIELDS = _URL_FIELDS | {"title", "prompt", "preview", "coverurl", "source", "sourcelogo", "bvid", "aid"}
_PAYLOAD_FIELDS = {"content", "message_type", "message_scene", "msg_elements", *_ARK_KEYS}
_MARKERS = ("[卡片消息]", "[QQ小程序]")
_BVID = re.compile(r"\bBV[a-zA-Z0-9]{10}\b")
_HTTPS = re.compile(r"""https://[^\s<>"'\]\)]+""")


def _lease(path):
    try:
        with path.open(encoding="utf-8") as file:
            config = json.loads(file.read(512))
        group = config["group_openid"]
        expires = int(config["expires_at"])
        marker = config.get("marker", "")
        if (isinstance(group, str) and re.fullmatch(r"[a-fA-F0-9]{32}", group)
                and isinstance(marker, str) and len(marker) <= 48):
            if 0 < expires - time.time() <= _MAX_LEASE_SECONDS:
                return group, expires, marker
    except (OSError, TypeError, ValueError, KeyError):
        pass
    return None


def _name(key):
    return str(key).lower().replace("_", "").replace("-", "")


def _entries(card):
    if isinstance(card, str) and len(card) <= 32768:
        try:
            card = json.loads(card)
        except (ValueError, RecursionError):
            return
    pending = [card]
    for _ in range(192):
        if not pending:
            return
        value = pending.pop()
        if isinstance(value, dict):
            key = _name(value.get("key", ""))
            if key in _FIELDS and "value" in value:
                yield key, value["value"]
            for key, child in islice(value.items(), 40):
                key = _name(key)
                if key in _FIELDS:
                    yield key, child
                if isinstance(child, (dict, list)):
                    pending.append(child)
        elif isinstance(value, list):
            pending.extend(islice(value, 40))


def _destination(url):
    if not isinstance(url, str) or len(url) > 2048:
        return None
    try:
        target = urlsplit(url)
        host = target.hostname or ""
    except ValueError:
        return None
    if target.scheme != "https" or not host or target.username:
        return None
    if host == "b23.tv" or host in {"bili2233.cn", "bili22.cn", "bili23.cn", "bili33.cn"}:
        return "bilibili_shortlink"
    if host in {"bilibili.com", "www.bilibili.com", "m.bilibili.com"} and target.path.startswith("/video/"):
        return "bilibili_video"
    if host in {"m.q.qq.com", "link.qq.com"}:
        return "qq_redirect"
    return "other_https"


def _record(data):
    card_fields = [key for key in _ARK_KEYS if data.get(key) is not None]
    names, destinations = set(), set()
    content = data.get("content")
    content = content[:4096] if isinstance(content, str) else ""
    found_bvid = bool(_BVID.search(content))
    for key in card_fields:
        for field, value in _entries(data[key]):
            if value in (None, "", [], {}):
                continue
            names.add(field)
            if field in _URL_FIELDS and (destination := _destination(value)):
                destinations.add(destination)
            if field in {"bvid", *_URL_FIELDS} and isinstance(value, str):
                found_bvid |= bool(_BVID.search(value[:2048]))
    return {
        "ark_fields": card_fields, "card_keys": sorted(names), "destinations": sorted(destinations),
        "has_bvid": found_bvid, "text_has_https": bool(_HTTPS.search(content)),
        "text_has_bilibili_link": any(
            _destination(match[0]) in {"bilibili_video", "bilibili_shortlink"}
            for match in islice(_HTTPS.finditer(content), 12)
        ),
    }


def _shape(data):
    scene = data.get("message_scene")
    refs = scene.get("ext") if isinstance(scene, dict) else []
    index = next((entry.partition("=")[2] for entry in (refs or [])
                  if isinstance(entry, str) and entry.startswith("ref_msg_idx=")), "")
    items = data.get("msg_elements")
    items = [item for item in islice(items, 100) if isinstance(item, dict)] if isinstance(items, list) else []
    matched = [item for item in items if index and item.get("msg_idx") == index]
    return {
        "message_type": data.get("message_type") if type(data.get("message_type")) is int else None,
        "top": _record(data), "reference_present": bool(index), "elements": len(items),
        "elements_with_ark": sum(any(item.get(key) is not None for key in _ARK_KEYS) for item in items),
        "matched_reference_count": len(matched),
        "quoted": _record(matched[0]) if len(matched) == 1 else None,
    }


def _eligible(data, group, expires, marker):
    if not isinstance(data, dict) or data.get("group_openid") != group or time.time() >= expires:
        return False
    content = data.get("content")
    sample = content[:4096] if isinstance(content, str) else ""
    attention = any(prefix in sample for prefix in _MARKERS) or bool(marker and marker in sample)
    return data.get("message_type") in (3, 103) or attention or any(data.get(key) for key in _ARK_KEYS)


def _diagnostic_event(base, group, expires, marker):
    class ObservedEvent(base):
        @model_validator(mode="wrap")
        @classmethod
        def observe_card_fields(cls, data, handler):
            if not _eligible(data, group, expires, marker):
                return handler(data)
            try:
                before = _shape(data)
            except Exception:
                logger.warning("[qq_card_diag] unable to inspect raw field structure")
                return handler(data)
            event = handler(data)
            try:
                after = _shape(event.model_dump(include=_PAYLOAD_FIELDS, exclude_none=True))
                logger.info("[qq_card_diag] {} {}", base.__type__.value,
                            json.dumps({"raw": before, "parsed": after}, separators=(",", ":")))
            except Exception:
                logger.warning("[qq_card_diag] unable to inspect parsed field structure")
            return event

    return ObservedEvent


def register_card_diagnostics(lease_path=LEASE, event_classes=(GroupMessageCreateEvent, GroupAtMessageCreateEvent)):
    lease = _lease(lease_path)
    if lease is None:
        return
    for event_class in event_classes:
        register_event_class(_diagnostic_event(event_class, *lease))
    logger.info("[qq_card_diag] enabled for one group until unix={}", lease[1])
