"""Host-owned, ordered contracts. A provider can only replace approved bindings."""
import asyncio
import json
import inspect
from copy import deepcopy
from typing import Protocol

from .experience_store import fingerprint


class Provider(Protocol):
    name: str
    version: str
    ready: bool

    def valid_arguments(self, name: str, arguments: dict) -> bool: ...

    async def call(self, name: str, arguments: dict) -> str: ...


class ToolCatalog:
    def __init__(self, *, require_policy=False):
        self.require_policy = require_policy
        self._tools: dict[str, dict] = {}
        self._routes: dict[str, Provider] = {}

    def register(self, name, func, description, parameters):
        if name in self._tools:
            raise ValueError(f"Duplicate tool: {name}")
        try:
            signature = inspect.signature(func)
        except (TypeError, ValueError):
            signature = None
        self._tools[name] = {
            "function": func,
            "signature": signature,
            "schema": {"type": "function", "function": {
                "name": name, "description": description, "parameters": deepcopy(parameters),
            }},
        }

        self._tools[name]["size"] = len(json.dumps(
            self._tools[name]["schema"], ensure_ascii=False, separators=(",", ":")).encode())

    def unregister(self, name):
        self._routes.pop(name, None)
        self._tools.pop(name, None)

    def bind(self, provider: Provider, names):
        """Reserve a whole route set before discovery. No implicit local retries."""
        names = tuple(names)
        if len(set(names)) != len(names) or any(
            n not in self._tools or n in self._routes for n in names
        ):
            raise ValueError("Duplicate or unknown provider binding")
        self._routes = {**self._routes, **dict.fromkeys(names, provider)}

    def unbind(self, provider: Provider):
        self._routes = {n: p for n, p in self._routes.items() if p is not provider}

    async def prepare(self, names):
        providers = {id(self._routes[n]): self._routes[n] for n in names if n in self._routes}
        await asyncio.gather(*(p.prepare() for p in providers.values() if hasattr(p, "prepare")))

    def schema_bytes(self, names):
        sizes = [self._tools[n]["size"] for n in names if n in self._tools]
        return 2 + sum(sizes) + max(0, len(sizes) - 1)

    def local_handler(self, name):
        """Host-side orchestration for tools that delegate only their core."""
        return self._tools[name]["function"]

    def provider_name(self, name):
        if name not in self._tools:
            return "unknown"
        return self._routes[name].name if name in self._routes else "local"

    def valid_arguments(self, name, arguments):
        provider = self._routes.get(name)
        return provider is None or provider.valid_arguments(name, arguments)

    def available(self, name):
        return name in self._tools and (name not in self._routes or self._routes[name].ready)

    def get_schemas(self):
        return self.get_schemas_for(self._tools.keys())

    def get_schemas_for(self, allowed_names):
        allowed = set(allowed_names)
        return [deepcopy(t["schema"]) for name, t in self._tools.items()
                if name in allowed and self.available(name)]

    def get_schema(self, name):
        tool = self._tools.get(name)
        return deepcopy(tool["schema"]) if tool else None

    def list_tools(self):
        """Inventory includes unavailable tools so operators can diagnose them."""
        return list(self._tools)

    def tool_version(self, name):
        tool = self._tools[name]
        func = tool["function"]
        try:
            source = inspect.getsource(func)
        except (OSError, TypeError):
            source = getattr(func, "__module__", "") + ":" + getattr(func, "__qualname__", name)
        # Preserve existing local experience fingerprints exactly.
        parts = [tool["schema"], source]
        provider = self._routes.get(name)
        if provider is not None:
            parts.extend([provider.name, provider.version])
        return fingerprint(parts)
