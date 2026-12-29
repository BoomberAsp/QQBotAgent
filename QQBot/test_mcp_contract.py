"""P0: production order & OpenAI contracts frozen from mcpv b44b55c."""
import asyncio
import hashlib
import json

import pytest

from agent.experience_service import tool_versions
from agent.group_runtime import allowed_group_tools
from agent.permissions import PermissionManager, UserRole
from agent.tool_registry import ToolRegistry


def test_production_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("USER_DATA_ROOT", str(tmp_path / "users"))
    monkeypatch.setenv("GROUP_DATA_ROOT", str(tmp_path / "groups"))
    monkeypatch.delenv("QQBOT_INSTANCE", raising=False)
    from lib.model_router import ModelRouter
    from unittest.mock import Mock
    monkeypatch.setattr(ModelRouter, "_default_client", lambda self: Mock())
    from agent.turn import _tool_registry as registry

    schemas = registry.get_schemas()
    assert "lucima_diagnose" in registry
    scoped = {"get_group_announcements", "configure_group_welcome",
              "group_growth_stats", "group_growth_leaderboard"}
    assert scoped <= set(registry.list_tools())
    # These tools are granted dynamically by the group runtime.
    original = [s for s in schemas if s["function"]["name"] not in scoped | {"lucima_diagnose"}]
    raw = json.dumps(original, ensure_ascii=False, separators=(",", ":")).encode()
    assert len(schemas) == len(set(registry.list_tools())) == 67
    assert hashlib.sha256(raw).hexdigest() == "3f4f032dc2c95090e50521d38462cfaf9067b4471cfab8edc643198a5f4d1640"
    permissions = PermissionManager()
    for role, count in [(UserRole.REGULAR, 37), (UserRole.VIP, 41), (UserRole.ADMIN, 42)]:
        allowed = permissions.get_allowed_tools(role)
        assert not scoped.intersection(allowed)
        assert len(registry.get_schemas_for(allowed)) == count
        group = allowed_group_tools(allowed)
        assert "compare_speed_probability" in group
        assert len(registry.get_schemas_for(group)) == 30
    monkeypatch.setenv("QQBOT_INSTANCE", "hsr")
    assert len(permissions.get_allowed_tools(UserRole.REGULAR)) == 6
    assert len(permissions.get_allowed_tools(UserRole.ADMIN)) == 7


def test_atomic_routes_and_versions():
    registry = ToolRegistry()
    registry.register("clock", lambda: "local", "clock", {"type": "object"})
    local = tool_versions(registry)
    schema = registry.get_schema("clock")
    schema["function"]["name"] = "other"
    assert registry.get_schema("clock")["function"]["name"] == "clock"
    with pytest.raises(ValueError):
        registry.register("clock", lambda: "override", "", {})

    class Fake:
        name = "test"
        version = "1"
        ready = False

        async def call(self, name, arguments):
            return "remote"

    provider = Fake()
    with pytest.raises(ValueError):
        registry.bind(provider, ["clock", "unknown"])
    assert registry.provider_name("clock") == "local"
    registry.bind(provider, ["clock"])
    assert registry.get_schemas() == []
    assert asyncio.run(registry.execute("clock", {})).startswith("[Error]")
    provider.ready = True
    assert registry.get_schemas_for(set()) == []
    assert tool_versions(registry) != local
    assert asyncio.run(registry.execute("clock", {})) == "remote"
    registry.unbind(provider)
    assert tool_versions(registry) == local
    assert asyncio.run(registry.execute("clock", {})) == "local"
