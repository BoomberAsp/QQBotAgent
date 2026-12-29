"""Lifecycle and dispatch for the bot's approved, local MCP workers."""
import asyncio
import json
import logging
import os
import sys
import time
from tempfile import TemporaryDirectory
from pathlib import Path

from services.info.contracts import BY_NAME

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


async def discover(client, expected, domain="info"):
    """Validate a complete private snapshot before replacing any binding."""
    if (client.protocol_version != "2026-07-28" or client.server_capabilities.tools is None
            or not client.server_info or client.server_info.name != "qqbot-" + domain):
        raise ValueError("Unexpected MCP server")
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
                raise ValueError("Incomplete or expired MCP catalog")
            return expires
        if cursor in cursors:
            raise ValueError("Repeated tools/list cursor")
        cursors.add(cursor)
    raise ValueError("Too many tools/list pages")


class StdioProvider:
    """One owning task enters and exits the SDK's AnyIO context on the same task."""

    def __init__(self, registry, config, domain, definitions, factory):
        from jsonschema import Draft202012Validator
        self.name = domain
        self.registry = registry
        self.factory = factory
        self.names = tuple(config["tools"])
        self.timeout = config["timeout_seconds"]
        limit = config["max_concurrency"]
        if (type(config.get("lazy", False)) is not bool
                or not self.names or not set(self.names) <= definitions.keys()
                or len(self.names) != len(set(self.names))
                or type(limit) is not int or not 1 <= limit <= 32
                or type(self.timeout) not in (int, float) or not 0 < self.timeout <= 180):
            raise ValueError("Invalid MCP provider settings")
        self.contracts = definitions
        self._validators = {
            name: Draft202012Validator({**registry.get_schema(name)["function"]["parameters"],
                                        "additionalProperties": False})
            for name in self.names
        }
        self.slots = asyncio.Semaphore(limit)
        self.resources = None
        self._client = None
        self._task = None
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._reserved = False
        self._changed = asyncio.Event()
        self._first = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._timeouts = 0
        self._active = 0
        self._expires = 0
        self.version = "pending"

    @property
    def ready(self):
        return (self._client is not None and not self._stop.is_set()
                and not self._wake.is_set() and time.monotonic() < self._expires)

    def reserve(self):
        if not self._reserved:
            self.registry.bind(self, self.names)
            self._reserved = True
            self._stop.clear()
            self._first.clear()

    async def start(self):
        self.reserve()
        await self.prepare()

    async def prepare(self):
        if not self._reserved or self._stop.is_set():
            return
        if self._task is None:
            if self.name in ("media", "document"):
                self.resources = TemporaryDirectory(prefix="qqbot-" + self.name + "-")
            # Do not inherit Sender, user, group, quota or workspace from a cold-start turn.
            from contextvars import Context
            self._task = Context().run(asyncio.create_task, self._supervise(), name="mcp-" + self.name)
        if not self._first.is_set():
            try:
                await asyncio.wait_for(self._first.wait(), timeout=8)
            except asyncio.TimeoutError:
                log.warning("MCP %s startup pending, other providers remain available", self.name)

    async def stop(self):
        if not self._reserved:
            return
        self._stop.set()
        try:
            if self._task is None:
                return
            try:
                await asyncio.wait_for(self._idle.wait(), timeout=3)
            except asyncio.TimeoutError:
                log.warning("MCP %s draining timed out", self.name)
            self._changed.set()
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except asyncio.TimeoutError:
                log.warning("MCP %s shutdown timed out", self.name)
        finally:
            if self.resources:
                self.resources.cleanup()
                self.resources = None
            self.registry.unbind(self)
            self._reserved = False
            self._task = None

    def invalidate(self):
        self._expires = 0
        self._changed.set()

    def _disconnect(self):
        self._wake.set()
        self.invalidate()

    async def _listen(self, events):
        try:
            async for _ in events:
                self.invalidate()
        except Exception as exc:
            log.warning("MCP %s subscription lost (%s)", self.name, type(exc).__name__)
        self._disconnect()

    async def _session(self, client):
        if getattr(client.server_capabilities.tools, "list_changed", False) is True:
            async with client.listen(tools_list_changed=True) as events:
                await self._refresh(client, events)
        else:
            await self._refresh(client)

    async def _refresh(self, client, events=None):
        from contextlib import suppress

        listener = asyncio.create_task(self._listen(events)) if events is not None else None
        try:
            while not self._stop.is_set() and not self._wake.is_set():
                self._changed.clear()
                expires = await asyncio.wait_for(
                    discover(client, self.contracts, self.name), min(8, self.timeout))
                if self._changed.is_set():
                    continue
                self._expires = expires
                self.version = f"stdio-v1/{client.server_info.version}"
                if self._client is None:
                    self._timeouts = 0
                    log.info("MCP %s ready, %d active routes", self.name, len(self.names))
                self._client = client
                self._first.set()
                self._delay = 1
                delay = min(30, max(0.1, (expires - time.monotonic()) * 0.8))
                try:
                    await asyncio.wait_for(self._changed.wait(), delay)
                except asyncio.TimeoutError:
                    pass
        finally:
            self._client = None
            if listener:
                listener.cancel()
                with suppress(asyncio.CancelledError):
                    await listener

    async def _supervise(self):
        self._delay = 1
        while not self._stop.is_set():
            self._wake.clear()
            try:
                manager = (self.factory(self.timeout, root=self.resources.name) if self.resources
                           else self.factory(self.timeout))
                async with manager as client:
                    await self._session(client)
            except Exception as exc:
                log.warning("MCP %s unavailable (%s), retry in %ds", self.name,
                            type(exc).__name__, self._delay)
            finally:
                self._client = None
                self._first.set()
            if not self._stop.is_set():
                try:
                    await asyncio.wait_for(self._stop.wait(), self._delay)
                except asyncio.TimeoutError:
                    self._delay = min(30, self._delay * 2)

    def valid_arguments(self, name, arguments):
        return name in self.names and self._validators[name].is_valid(arguments)

    async def call(self, name, arguments):
        if name not in self.names or not self.ready:
            return "[Error] 查询服务暂时不可用。"
        if not self.valid_arguments(name, arguments):
            return f"[Error] Invalid arguments for tool '{name}'"
        if self.name == "info":
            return await self._request(name, arguments)

        from .mcp_adapters import dispatch, valid
        from lib.errors import ToolError

        async def rpc(*, files=None, **payload):
            if not valid():
                raise ToolError("unavailable", "当前会话已失效。")
            if files is None:
                body = await self._request(name, payload)
            else:
                from services.resources import grant
                with grant(self.resources.name, name, files) as ticket:
                    body = await self._request(name, dict(payload, ticket=ticket))
            if body.startswith("[Error]"):
                raise ToolError("unavailable", body)
            if not valid():
                raise ToolError("unavailable", "当前会话已失效。")
            return json.loads(body)

        return await dispatch(name, arguments, self.registry.local_handler(name), rpc)

    async def _request(self, name, arguments):
        client = self._client
        sent = False

        async def invoke():
            nonlocal sent
            async with self.slots:
                if not self.ready or client is not self._client:
                    return "[Error] 查询服务已切换，请重新查询。"
                from .mcp_adapters import valid
                if not valid():
                    return "[Error] 当前会话已失效。"
                self._active += 1
                self._idle.clear()
                try:
                    sent = True
                    reply = await client.call_tool(name, arguments)
                    self._timeouts = 0
                finally:
                    self._active -= 1
                    if not self._active:
                        self._idle.set()
                if (reply.result_type != "complete" or len(reply.content) != 1
                        or reply.content[0].type != "text" or len(reply.content[0].text) > (32768 if self.name == "info" else 524288)):
                    return "[Error] 查询服务返回了不支持的结果。"
                text = reply.content[0].text
                if reply.is_error and not text.startswith("[Error]"):
                    return "[Error] " + text
                return text

        try:
            return await asyncio.wait_for(invoke(), self.timeout)
        except asyncio.TimeoutError:
            if sent and client is self._client:
                self._timeouts += 1
                if self._timeouts >= 2 and not self._active:
                    self._disconnect()
            return "[Error] 查询服务超时。"
        except Exception as exc:
            if client is self._client:
                self._disconnect()
            log.warning(f"MCP {self.name} call failed (%s)", type(exc).__name__)
            return "[Error] 查询服务暂时不可用。"


class InfoProvider(StdioProvider):
    def __init__(self, registry, config, *, factory=info_client):
        super().__init__(registry, config, "info",
                         {name: registry.get_schema(name)["function"] for name in BY_NAME}, factory)


ENV_KEYS = {
    "growth": (),
    "support": ("LUCIMA_SUPPORT_SOCKET",),
    "ark": ("WIKI_CACHE_DIR", "GAMEDATA_DIR"),
    "document": ("WIKI_CACHE_DIR", "GAMEDATA_DIR", "SPEEDCHECK_BLOCKING"),
    "media": ("SEARXNG_ENDPOINT", "MEDIA_DOWNLOAD_PROXY", "PIXIV_PHPSESSID", "PIXIV_PREMIUM_SEARCH",
              "SAUCENAO_API_KEY", "CHROME_BIN", "FIND_SOURCE_PROXY", "FIND_SOURCE_LENS",
              "FIND_SOURCE_LENS_PROXY", "FIND_SOURCE_LENS_COOKIE", "FIND_SOURCE_SAUCENAO_PROXY",
              "FIND_SOURCE_IQDB_PROXY", "FIND_SOURCE_ASCII2D_PROXY", "FIND_SOURCE_TRACEMOE_PROXY",
              "FIND_SOURCE_X_PROFILE_PROXY", "FIND_SOURCE_X_POST_PROXY"),
    "web": ("SEARXNG_ENDPOINT", "WEB_FETCH_BROWSER", "WEB_FETCH_BROWSER_TIMEOUT",
            "WEB_FETCH_X_PROXY", "REDEEM_CODE_PROXY", "FIND_SOURCE_X_POST_PROXY",
            "FIND_SOURCE_X_PROFILE_PROXY", "FIND_SOURCE_LENS_PROXY"),
}


def domain_client(domain, timeout, *, root=None):
    from mcp import Client, StdioServerParameters

    keys = ("TZ", "LANG", "SSL_CERT_FILE", "SSL_CERT_DIR", *ENV_KEYS[domain])
    env = {k: os.environ[k] for k in keys if k in os.environ}
    if domain in ("ark", "document") and not env.get("GAMEDATA_DIR"):
        # Match the Host's fallback catalogue without exposing its user storage root
        # or enabling optional builders that require explicit GAMEDATA_DIR.
        from lib.gamedata_source import default_dir
        env["QQBOT_MCP_GAME_DATA"] = os.path.abspath(default_dir())
    if root:
        env["QQBOT_MCP_RESOURCES"] = root
    params = StdioServerParameters(command=sys.executable, cwd=ROOT, env=env,
                                    args=["-m", "services.server", domain])
    return Client(params, read_timeout_seconds=timeout, cache=None, input_required_max_rounds=0)


def install(driver, registry):
    from functools import partial
    from services.domains import contracts

    if (os.getenv("QQBOT_INSTANCE") == "hsr"
            or os.getenv("QQBOT_MCP", "on").strip().lower() in {"off", "0", "no", "false"}):
        return
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    providers = []
    for domain, settings in config.items():
        if os.getenv("QQBOT_MCP_" + domain.upper(), "on").strip().lower() in {"off", "0", "no", "false"}:
            continue
        if domain == "info":
            providers.append(InfoProvider(registry, settings))
        else:
            definitions = contracts(domain)
            if not any(name in registry for name in definitions):
                continue
            providers.append(StdioProvider(registry, settings, domain, definitions,
                                           partial(domain_client, domain)))

    async def start():
        for provider in providers:
            provider.reserve()
        await asyncio.gather(*(p.prepare() for p in providers if not config[p.name].get("lazy", False)))

    async def stop():
        await asyncio.gather(*(p.stop() for p in providers))

    if providers:
        driver.on_startup(start)
        driver.on_shutdown(stop)
    return providers
