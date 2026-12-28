"""Regression coverage for dual-Bot process ownership and admin data isolation."""

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "QQBot")]

from QQBot import instances
from agent.group_state import GroupStore, key
from webui import audit, config, config_editor, data_reader, group_admin, process_manager
from webui.main import app


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    source = tmp_path / "primary"
    private = tmp_path / "private"
    source.mkdir()
    (source / "config").mkdir()
    (source / "config" / "second_bot.json").write_text(
        '{"BotID": "456", "BotSecret": "test-only"}', encoding="utf-8"
    )
    primary_env = source / ".env"
    primary_env.write_text(
        'QQ_BOTS=[{"id": "123", "secret": "test-primary"}]\nQQ_OFFICIAL_SUPERUSERS=PrimaryAdmin\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(instances, "SOURCE", source)
    monkeypatch.setattr(instances, "story_release", lambda: (source / "registry.json", source))
    monkeypatch.setenv("QQBOT_INSTANCES_DIR", str(private))
    monkeypatch.delenv("QQ_BOTS", raising=False)
    monkeypatch.setattr(config, "AUTH_FILE", tmp_path / "auth.json")
    monkeypatch.setattr(config, "PID_DIR", tmp_path)
    monkeypatch.setattr(process_manager, "_STATE_FILE", tmp_path / "watchdog.json")
    monkeypatch.setattr(config_editor, "ENV_FILE", primary_env)
    monkeypatch.setattr(audit, "log_action", lambda *args, **kwargs: None)
    return source, private


def test_hsr_admin_only_changes_hsr_context(deployment, monkeypatch):
    source, _private = deployment
    primary = (source / ".env").read_bytes()
    root = instances.prepare_state()
    sessions = root / "data" / "sessions"
    sessions.mkdir()
    (sessions / "hsr.json").write_text('{"user_id": "HSRUser", "context": []}', encoding="utf-8")
    legacy_sessions = source / "sessions"
    legacy_sessions.mkdir()
    (legacy_sessions / "legacy.json").write_text('{"user_id": "LegacyUser"}', encoding="utf-8")
    monkeypatch.setattr(data_reader, "SESSION_DIR", legacy_sessions)
    legacy_groups = GroupStore(source / "groups")
    old_scope = key("qq_official", "123", "group", "same-test-group")
    new_scope = key("qq_official", "456", "group", "same-test-group")
    legacy_groups.group(old_scope)
    new_groups = GroupStore(root / "data" / "groups_store")
    new_groups.group(new_scope)
    monkeypatch.setattr(group_admin, "service", lambda: group_admin.GroupService(legacy_groups))

    headers = {"X-Admin-Write": "1"}
    with TestClient(app) as client:
        assert client.get("/api/hsr/settings").status_code == 403
        assert client.post("/api/auth/setup", json={"password": "test-password"}).status_code == 200
        assert client.get("/hsr").status_code == 200
        assert client.put("/api/hsr/settings", json={"default_persona": "nousson"}).status_code == 403
        result = client.put("/api/hsr/settings", headers=headers, json={"default_persona": "nousson"})
        assert result.json()["default_persona"] == "nousson"
        result = client.put("/api/hsr/settings", headers=headers, json={
            "QQ_OFFICIAL_SUPERUSERS": "HsrAdmin", "QQ_OFFICIAL_VIP_USERS": "HsrVIP",
        })
        assert result.json()["permissions"]["QQ_OFFICIAL_SUPERUSERS"] == "HsrAdmin"
        assert "test-only" not in result.text
        assert "test-only" not in client.get("/api/official/status/hsr").text
        assert client.get("/api/hsr/sessions").json()[0]["user_id"] == "HSRUser"
        assert data_reader.sessions_list()[0]["user_id"] == "LegacyUser"
        assert client.get("/api/groups").json()[0]["bot_id"] == "123"
        group = client.get("/api/hsr/groups").json()[0]
        assert group["bot_id"] == "456"
        group_headers = {**headers, "If-Match": str(group["config_revision"])}
        result = client.put(f'/api/hsr/groups/{group["gid"]}', headers=group_headers,
                            json={"memo": "HSR only", "persona": "herta", "history": "keep",
                                  "welcome_enabled": True, "announcements_enabled": False,
                                  "welcome_template": "欢迎{人数}位"})
        assert result.json()["config"]["memo"] == "HSR only"
        saved = client.get(f'/api/hsr/groups/{group["gid"]}').json()["config"]
        assert saved["welcome_enabled"] and not saved["announcements_enabled"]
        assert saved["welcome_template"] == "欢迎{人数}位"
        assert not legacy_groups.group(old_scope)["config"]["welcome_enabled"]
        assert client.put(f'/api/hsr/groups/{group["gid"]}', headers=group_headers,
                          json={"memo": "stale"}).status_code == 409
    assert legacy_groups.group(old_scope)["config"]["memo"] == ""
    assert (source / ".env").read_bytes() == primary
    assert json.loads((root / "data" / "personality_config.json").read_text())["default"] == "nousson"


def test_restarting_one_process_keeps_the_other(deployment, tmp_path, monkeypatch):
    source, private = deployment
    other = tmp_path / "another-checkout"
    other.mkdir()
    stub = tmp_path / "hsr_instance.py"
    stub.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    # An independent working directory with the legacy pattern cannot be adopted.
    primary = {"cmd": [sys.executable, "-c", "import time; time.sleep(60) # nonebot.load_from_toml"],
               "cwd": str(source), "match_cwd": True, "match": [r"nonebot\.load_from_toml"]}
    specs = {
        "nonebot": {"method": "popen", **primary},
        "foreign": {"method": "popen", **primary, "cwd": str(other)},
        "hsr": {"method": "popen", "cmd": [sys.executable, str(stub)],
                "cwd": str(private), "script": str(stub)},
    }
    private.mkdir()
    monkeypatch.setattr(config, "PROCESSES", specs)
    try:
        for name in ("foreign", "nonebot", "hsr"):
            assert process_manager.start(name)["ok"]
        before = process_manager.status_all()
        assert len({before[name]["pid"] for name in specs}) == len(specs)
        for restarted, untouched in (("hsr", "nonebot"), ("nonebot", "hsr")):
            before = process_manager.status_all()
            assert process_manager.restart(restarted)["ok"]
            after = process_manager.status_all()
            assert after[restarted]["state"] == "running"
            assert after[restarted]["pid"] != before[restarted]["pid"]
            assert after[untouched]["pid"] == before[untouched]["pid"]
            assert after["foreign"]["pid"] == before["foreign"]["pid"]
    finally:
        for name in specs:
            process_manager.stop(name)


def test_rejects_duplicate_appid_and_overlapping_state(deployment, monkeypatch):
    source, _private = deployment
    with pytest.raises(ValueError, match="不同的 BotID"):
        instances.validate_identity("123")
    monkeypatch.setenv("QQBOT_INSTANCES_DIR", str(source))
    with pytest.raises(ValueError, match="运行目录.*重叠"):
        instances.prepare_state()
