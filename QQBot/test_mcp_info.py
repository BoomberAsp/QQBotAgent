"""Real SDK, real stdio. No live Amap, QQ or model traffic."""
import asyncio
import json
import inspect
import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from mcp import Client, MCPError, StdioServerParameters, types

from agent.mcp_clients import CONFIG, ROOT, InfoProvider, discover, install
from agent.tool_registry import ToolRegistry
from services.info.contracts import TOOLS


def setup_registry():
    registry = ToolRegistry(require_policy=True)
    for tool in TOOLS:
        registry.register(*tool)
    registry.register("local", lambda: "ok", "local", {"type": "object"})
    return registry


def settings():
    return json.loads(CONFIG.read_text())["info"]


def test_real_worker(monkeypatch):
    from lib import amap_client
    monkeypatch.setattr(amap_client, "_get_api_key", lambda: "")
    monkeypatch.setenv("AMAP_API_KEY", "must-not-inherit")

    async def run():
        registry = setup_registry()
        before = registry.get_schemas()
        p = InfoProvider(registry, settings())
        await p.start()
        try:
            assert p.ready and registry.get_schemas() == before
            assert registry.provider_name("get_time") == "info"
            assert await registry.execute("local", {}) == "ok"
            assert "当前时间" in await registry.execute("get_time", {})
            assert "未配置" in await registry.execute("get_weather", {"city": "深圳"})
            assert "Invalid arguments" in await registry.execute("get_weather", {"city": 42})
            assert "Invalid arguments" in await registry.execute("plan_route", {
                "origin": "A", "destination": "B", "mode": "invalid"})
            assert (await p._client.call_tool("get_time", {"user_id": "fake"})).is_error
            assert (await p._client.call_tool("get_weather", {"city": 42})).is_error
            with pytest.raises(MCPError) as err:
                await p._client.call_tool("shell_exec", {})
            assert err.value.code == -32602
            assert p.ready
        finally:
            await p.stop()
        assert not p.ready and registry.provider_name("get_time") == "local"
        assert registry.get_schemas() == before
    asyncio.run(run())


# The subprocess and local baseline use the same deterministic upstream.
def install_stub():
    from tools import map_tools, time_tools
    from datetime import datetime
    class Fixed(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 15, 12, 30, 0)
    time_tools.datetime = Fixed
    async def amap(endpoint, params):
        return {
            'geocodes': [{'location':'113,22'}],
            'regeocode': {'formatted_address':'深圳'},
            'lives': [{'city':'深圳','weather':'多云'}],
            'pois': [{'name':'车站'}],
            'route': {'paths':[{'distance':'1000','duration':'180'}]},
        }, None
    map_tools._amap_get = amap


def test_all_six_match_local(monkeypatch):
    from tools import map_tools, time_tools
    monkeypatch.setattr(map_tools, "_amap_get", None)
    monkeypatch.setattr(time_tools, "datetime", None)
    install_stub()
    script = inspect.getsource(install_stub) + "\ninstall_stub()" + "\nfrom services.info.server import main\nimport asyncio\nasyncio.run(main())"

    def client(timeout):
        return Client(StdioServerParameters(command=sys.executable, args=["-c", script],
                                             cwd=ROOT, env={}), read_timeout_seconds=timeout)

    async def run():
        registry = setup_registry()
        calls = {"get_time": {}, "geocode": {"address": "深圳"},
                 "reverse_geocode": {"location": "113,22"}, "get_weather": {"city": "深圳"},
                 "search_poi": {"keywords": "车站"},
                 "plan_route": {"origin": "深圳", "destination": "广州"}}
        local = [await registry.execute(k, v) for k, v in calls.items()]
        p = InfoProvider(registry, settings(), factory=client)
        await p.start()
        try:
            assert p.ready and set(calls) == set(p.names)
            remote = await asyncio.gather(*(registry.execute(k, v) for k, v in calls.items()))
            assert remote == local
            assert all(s and not s.startswith("[") for s in remote)
        finally:
            await p.stop()
    asyncio.run(run())


class FakeClient:
    protocol_version = "2026-07-28"
    server_info = NS(name="qqbot-info", version="test")
    server_capabilities = NS(tools=NS())

    def __init__(self):
        self.tools = [types.Tool(name=t.name, description=t.description,
                                 input_schema=t.parameters) for t in TOOLS]
        self.list_tools = AsyncMock(return_value=types.ListToolsResult(tools=self.tools, ttl_ms=300000))
        self.call_tool = AsyncMock(side_effect=ConnectionError("secret"))
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True


def test_discovery_is_atomic():
    p = InfoProvider(setup_registry(), settings())
    c = FakeClient()
    first = types.ListToolsResult(tools=c.tools[:2], next_cursor="more", ttl_ms=2000)
    second = types.ListToolsResult(tools=c.tools[2:], ttl_ms=2000)
    c.list_tools.side_effect = [first, second]
    asyncio.run(discover(c, p.contracts))
    c.list_tools.side_effect = [first, first]
    with pytest.raises(ValueError):
        asyncio.run(discover(c, p.contracts))
    c.list_tools.side_effect = None
    for tools in [c.tools[:-1], c.tools * 2, c.tools + [types.Tool(name="evil", input_schema={})],
                  [c.tools[0].model_copy(update={"description":"changed"})] + c.tools[1:]]:
        c.list_tools.return_value = types.ListToolsResult(tools=tools, ttl_ms=30000)
        with pytest.raises(ValueError):
            asyncio.run(discover(c, p.contracts))


def test_disconnect_reconnect_timeout_and_cancel():
    async def run():
        registry = setup_registry()
        first, second = FakeClient(), FakeClient()
        p = InfoProvider(registry, settings(), factory=Mock(side_effect=[first, second]))
        await p.start()
        try:
            message = await registry.execute("get_time", {})
            assert message.startswith("[Error]") and "secret" not in message
            assert not p.ready and len(registry.get_schemas()) == 1
            assert await registry.execute("local", {}) == "ok"
            for _ in range(100):
                if p.ready:
                    break
                await asyncio.sleep(0.025)
            assert p.ready and first.closed
            async def block(*args):
                await asyncio.sleep(5)
            second.call_tool.side_effect = block
            p.timeout = 0.02
            assert "超时" in await registry.execute("get_time", {})
            request = asyncio.create_task(registry.execute("get_time", {}))
            await asyncio.sleep(0.001)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert p._idle.is_set()
        finally:
            await p.stop()
        assert second.closed
    asyncio.run(run())


def test_opt_out_and_subset(monkeypatch):
    registry = setup_registry()
    driver = Mock()
    monkeypatch.setenv("QQBOT_INSTANCE", "hsr")
    install(driver, registry)
    monkeypatch.delenv("QQBOT_INSTANCE")
    monkeypatch.setenv("QQBOT_MCP_INFO", "off")
    install(driver, registry)
    driver.on_startup.assert_not_called()
    monkeypatch.setenv("QQBOT_MCP_INFO", "on")
    install(driver, registry)
    driver.on_startup.assert_called_once()
    driver.on_shutdown.assert_called_once()
    with pytest.raises(ValueError):
        InfoProvider(registry, dict(settings(), tools=["shell_exec"]))
    async def run():
        p = InfoProvider(registry, dict(settings(), tools=["get_time"]), factory=lambda _: FakeClient())
        await p.start()
        try:
            assert registry.provider_name("get_time") == "info"
            assert registry.provider_name("geocode") == "local"
        finally:
            await p.stop()
    asyncio.run(run())


def test_agent_enforces_policy_before_rpc_and_redacts_audit(tmp_path):
    from agent.agent import Agent
    from agent.session import Session
    from agent.group_runtime import current_group_run

    async def run():
        registry = setup_registry()
        client = FakeClient()
        client.call_tool.side_effect = None
        client.call_tool.return_value = types.CallToolResult(
            content=[types.TextContent(type="text", text="safe reply")])
        p = InfoProvider(registry, settings(), factory=lambda _: client)
        agent = Agent(Mock(), registry, str(tmp_path))
        agent._audit_dir = str(tmp_path)
        session = Session(user_id="speaker")
        audit = []
        agent._append_audit = lambda category, entry: audit.append(entry)
        await p.start()
        try:
            async def send(allowed, raw='{"city":"private location"}'):
                calls = [{"id": "t", "function": {"name": "get_weather", "arguments": raw}}]
                results = await agent._execute_tool_calls(calls, session, "speaker", allowed)
                return results[0]["content"]

            allowed = {"get_weather"}
            assert (await send(None)).startswith("[Permission]")
            assert (await send(set())).startswith("[Permission]")
            assert "Invalid arguments" in await send(allowed, "{")
            token = current_group_run.set(NS(tools=allowed, valid=lambda: False))
            try:
                assert (await send(allowed)).startswith("[Permission]")
            finally:
                current_group_run.reset(token)
            assert "Invalid arguments" in await send(allowed, '{"city": 42}')
            client.call_tool.assert_not_awaited()
            assert await send(allowed) == "safe reply"
            client.call_tool.assert_awaited_once_with("get_weather", {"city":"private location"})
            assert [e["executed"] for e in audit] == [False, False, False, False, False, True]
            assert all(e["provider"] == "info" and e["duration_ms"] >= 0 for e in audit)
            assert "private location" not in str(audit) and "safe reply" not in str(audit)
        finally:
            await p.stop()
    asyncio.run(run())


def test_notification_invalidation_and_recovery():
    from contextlib import asynccontextmanager

    async def run():
        first, second = FakeClient(), FakeClient()
        first.server_capabilities = NS(tools=NS(list_changed=True))
        changed = asyncio.Event()

        async def events():
            await changed.wait()
            yield object()
            await asyncio.Event().wait()

        @asynccontextmanager
        async def listen(**options):
            assert options == {"tools_list_changed": True}
            yield events()

        first.listen = listen
        reg = setup_registry()
        provider = InfoProvider(reg, settings(), factory=Mock(side_effect=[first, second]))
        await provider.start()
        try:
            assert provider.ready
            first.list_tools.return_value = types.ListToolsResult(tools=first.tools[:-1], ttl_ms=1000)
            changed.set()
            for _ in range(100):
                if first.closed:
                    break
                await asyncio.sleep(0.01)
            assert first.closed and not reg.available("get_time")
            for _ in range(150):
                if provider.ready:
                    break
                await asyncio.sleep(0.01)
            assert provider.ready and reg.available("get_time")
            assert not first.call_tool.called
        finally:
            await provider.stop()
    asyncio.run(run())
