"""Lifecycle and dispatch for the bot's approved, local MCP info worker."""
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

from services.info.contracts import BY_NAME, validators

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "tool_providers.json"
log = logging.getLogger(__name__)


def info_client(timeout):
    # Import lazily so local mode (including HSR) does not require the SDK.
    from mcp import Client, StdioServerParameters
    from lib.amap_client import ENV_AMAP_KEY, _get_api_key

    env = {k: os.environ[k] for k in ("TZ", "LANG", "SSL_CERT_FILE", "SSL_CERT_DIR")
           if k in os.environ}
    env[ENV_AMAP_KEY] = _get_api_key()
    params = StdioServerParameters(command=sys.executable, cwd=ROOT, env=env,
                                    args=["-m", "services.info.server"])
    return Client(params, read_timeout_seconds=timeout, cache=None, input_required_max_rounds=0)


async def discover(client, expected):
    """Validate a complete private snapshot before replacing any binding."""
    if (client.protocol_version != "2026-07-28" or client.server_capabilities.tools is None
            or not client.server_info or client.server_info.name != "qqbot-info"):
        raise ValueError("Unexpected info server")
    found, cursors = set(), set()
    cursor = None
    expires = time.monotonic() + 300
    for _ in range(16):
        page = await client.list_tools(cursor=cursor)
        expires = min(expires, time.monotonic() + page.ttl_ms / 1000)
        for tool in page.tools:
            contract = expected.get(tool.name)
            if (not contract or tool.name in found or tool.output_schema is not None
                    or tool.description != contract["description"]
                    or tool.input_schema != contract["parameters"]):
                raise ValueError("Unapproved or changed tool")
            found.add(tool.name)
        cursor = page.next_cursor
        if cursor is None:
            if found != set(expected) or time.monotonic() >= expires:
                raise ValueError("Incomplete or expired info catalog")
            return expires
        if cursor in cursors:
            raise ValueError("Repeated tools/list cursor")
        cursors.add(cursor)
    raise ValueError("Too many tools/list pages")


class InfoProvider:
    """One owning task enters and exits the SDK's AnyIO context on the same task."""
    name = "info"

    def __init__(self, registry, config, *, factory=info_client):
        self.registry = registry
        self.factory = factory
        self.names = tuple(config["tools"])
        self.timeout = config["timeout_seconds"]
        limit = config["max_concurrency"]
        if (not self.names or not set(self.names) <= BY_NAME.keys()
                or len(self.names) != len(set(self.names))
                or type(limit) is not int or not 1 <= limit <= 32
                or type(self.timeout) not in (int, float) or not 0 < self.timeout <= 60):
            raise ValueError("Invalid info provider settings")
        self.contracts = {name: registry.get_schema(name)["function"] for name in BY_NAME}
        self._validators = validators()
        self.slots = asyncio.Semaphore(limit)
        self._client = None
        self._task = None
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._first = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._active = 0
        self._expires = 0
        self.version = "pending"

    @property
    def ready(self):
        return (self._client is not None and not self._stop.is_set()
                and not self._wake.is_set() and time.monotonic() < self._expires)

    async def start(self):
        if self._task is not None:
            return
        self.registry.bind(self, self.names)
        self._stop.clear()
        self._first.clear()
        self._task = asyncio.create_task(self._supervise(), name="mcp-info")
        try:
            await asyncio.wait_for(self._first.wait(), timeout=8)
        except asyncio.TimeoutError:
            log.warning("MCP info startup pending, other providers remain available")

    async def stop(self):
        if self._task is None:
            return
        self._stop.set()
        try:
            await asyncio.wait_for(self._idle.wait(), timeout=3)
        except asyncio.TimeoutError:
            log.warning("MCP info draining timed out")
        self._wake.set()
        try:
            await asyncio.wait_for(self._task, timeout=5)
        except asyncio.TimeoutError:
            log.warning("MCP info shutdown timed out")
        finally:
            self.registry.unbind(self)
            self._task = None

    async def _supervise(self):
        delay = 1
        while not self._stop.is_set():
            self._wake.clear()
            try:
                async with self.factory(self.timeout) as client:
                    while not self._stop.is_set() and not self._wake.is_set():
                        try:
                            self._expires = await asyncio.wait_for(
                                discover(client, self.contracts), self.timeout)
                        except Exception:
                            self._client = None
                            raise
                        self.version = f"stdio-v1/{client.server_info.version}"
                        self._client = client
                        if not self._first.is_set():
                            log.info("MCP info ready, %d active routes", len(self.names))
                        self._first.set()
                        delay = 1
                        try:
                            await asyncio.wait_for(self._wake.wait(),
                                                   max(0.1, (self._expires - time.monotonic()) * 0.8))
                        except asyncio.TimeoutError:
                            continue
            except Exception as exc:
                log.warning("MCP info unavailable (%s), retry in %ds", type(exc).__name__, delay)
            finally:
                self._client = None
                self._first.set()
            if not self._stop.is_set():
                try:
                    await asyncio.wait_for(self._stop.wait(), delay)
                except asyncio.TimeoutError:
                    delay = min(30, delay * 2)

    def valid_arguments(self, name, arguments):
        return name in self.names and self._validators[name].is_valid(arguments)

    async def call(self, name, arguments):
        if name not in self.names or not self.ready:
            return "[Error] 查询服务暂时不可用。"
        if not self.valid_arguments(name, arguments):
            return f"[Error] Invalid arguments for tool '{name}'"
        client = self._client

        async def invoke():
            async with self.slots:
                if not self.ready or client is not self._client:
                    return "[Error] 查询服务已切换，请重新查询。"
                self._active += 1
                self._idle.clear()
                try:
                    reply = await client.call_tool(name, arguments)
                finally:
                    self._active -= 1
                    if not self._active:
                        self._idle.set()
                if (reply.result_type != "complete" or len(reply.content) != 1
                        or reply.content[0].type != "text" or len(reply.content[0].text) > 32768):
                    return "[Error] 查询服务返回了不支持的结果。"
                text = reply.content[0].text
                if reply.is_error and not text.startswith("[Error]"):
                    return "[Error] " + text
                return text

        try:
            return await asyncio.wait_for(invoke(), self.timeout)
        except asyncio.TimeoutError:
            return "[Error] 查询服务超时。"
        except Exception as exc:
            if client is self._client:
                self._wake.set()
            log.warning("MCP info call failed (%s)", type(exc).__name__)
            return "[Error] 查询服务暂时不可用。"


def install(driver, registry):
    if os.getenv("QQBOT_INSTANCE") == "hsr" or os.getenv(
            "QQBOT_MCP_INFO", "on").strip().lower() in {"off", "0", "no", "false"}:
        return
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    provider = InfoProvider(registry, config["info"])
    driver.on_startup(provider.start)
    driver.on_shutdown(provider.stop)
