import json
import time
from unittest.mock import patch

from nonebot.adapters.qq.adapter import Adapter
from nonebot.adapters.qq.event import EVENT_CLASSES, GroupAtMessageCreateEvent, GroupMessageCreateEvent
from nonebot.adapters.qq.models import Dispatch

from adapters import qq_card_diagnostics as diag


GROUP = "A" * 32
MARKER = "卡片字段验收"
SENSITIVE = "query-value-must-not-appear"


def dispatch(kind, **fields):
    return Dispatch.model_validate({
        "op": 0, "t": kind, "s": 1, "id": "synthetic-dispatch",
        "d": {
            "id": "synthetic-message", "timestamp": "2026-12-05T09:57:25+08:00",
            "group_id": GROUP, "group_openid": GROUP, "content": MARKER,
            "author": {"id": "synthetic-user", "member_openid": "synthetic-user",
                       "bot": False, "member_role": "member"},
            **fields,
        },
    })


def lease(path, seconds=480):
    path.write_text(json.dumps({"group_openid": GROUP, "expires_at": int(time.time()) + seconds,
                                "marker": MARKER}), encoding="utf-8")


def event_log(logger):
    packets = [args for args, _ in logger.info.call_args_list if args[0] == "[qq_card_diag] {} {}"]
    return [(args[1], json.loads(args[2])) for args in packets]


def test_quote_diagnostic_records_raw_and_parsed_selected_elements(tmp_path):
    path = tmp_path / "lease.json"
    lease(path)
    with patch.dict(EVENT_CLASSES), patch.object(diag, "logger") as logger:
        diag.register_card_diagnostics(path)
        event = Adapter.payload_to_event(dispatch(
            "GROUP_AT_MESSAGE_CREATE", message_type=103,
            message_scene={"source": "default", "ext": ["ref_msg_idx=selected"]},
            msg_elements=[
                {"msg_idx": "other", "content": "", "ark_data": {"bvid": "BV1xx411c7mD"}},
                {"msg_idx": "selected", "content": "", "message_type": 3,
                 "ark_data": {"fields": [{"key": "jumpUrl",
                                         "value": "https://b23.tv/abc?token=" + SENSITIVE},
                                        {"key": "title", "value": SENSITIVE}]}}
            ],
        ))
    assert isinstance(event, GroupAtMessageCreateEvent)
    assert event.content == MARKER
    [(kind, result)] = event_log(logger)
    assert kind == "GROUP_AT_MESSAGE_CREATE"
    assert result["raw"]["matched_reference_count"] == result["parsed"]["matched_reference_count"] == 1
    assert result["raw"]["elements_with_ark"] == 2
    assert result["raw"]["quoted"]["card_keys"] == ["jumpurl", "title"]
    assert result["raw"]["quoted"]["destinations"] == ["bilibili_shortlink"]
    assert not result["raw"]["quoted"]["has_bvid"]
    assert result["parsed"]["quoted"]["ark_fields"] == []
    assert SENSITIVE not in str(logger.mock_calls)
    assert GROUP not in str(logger.mock_calls)
    assert MARKER not in str(logger.mock_calls)


def test_full_diagnostic_separates_cover_from_source_url(tmp_path):
    path = tmp_path / "lease.json"
    lease(path)
    with patch.dict(EVENT_CLASSES), patch.object(diag, "logger") as logger:
        diag.register_card_diagnostics(path)
        event = Adapter.payload_to_event(dispatch(
            "GROUP_MESSAGE_CREATE", message_type=3,
            ark_data={"title": "bilibili", "preview": "https://media.example/cover"},
        ))
    assert isinstance(event, GroupMessageCreateEvent)
    [(kind, result)] = event_log(logger)
    assert kind == "GROUP_MESSAGE_CREATE"
    assert result["raw"] == result["parsed"]
    assert result["raw"]["top"]["ark_fields"] == ["ark_data"]
    assert result["raw"]["top"]["card_keys"] == ["preview", "title"]
    assert result["raw"]["top"]["destinations"] == []


def test_lease_limits_logging_and_expires_without_restarting(tmp_path):
    path = tmp_path / "lease.json"
    lease(path, seconds=900)
    with patch.dict(EVENT_CLASSES), patch.object(diag, "logger") as logger:
        old = EVENT_CLASSES["GROUP_MESSAGE_CREATE"]
        diag.register_card_diagnostics(path)
        assert EVENT_CLASSES["GROUP_MESSAGE_CREATE"] is old
        lease(path)
        diag.register_card_diagnostics(path)
        Adapter.payload_to_event(dispatch("GROUP_MESSAGE_CREATE", group_openid="B" * 32, message_type=3))
        Adapter.payload_to_event(dispatch("GROUP_MESSAGE_CREATE", message_type=0, content="ordinary chat"))
        with patch.object(diag.time, "time", return_value=time.time() + 700):
            Adapter.payload_to_event(dispatch("GROUP_MESSAGE_CREATE", message_type=3))
        assert event_log(logger) == []
