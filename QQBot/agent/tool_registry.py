"""
Tool Registry — Registration, schema generation, and execution of agent tools.

Tools are functions that the agent can call. Each tool has:
- A unique name
- A Python callable (sync or async)
- A description (for the LLM)
- A JSON Schema parameters definition
"""

import inspect
from typing import List

from lib.errors import ToolError, classify_exception, log_exception
from .tool_catalog import ToolCatalog


class ToolRegistry(ToolCatalog):
    """Compatible Agent entry point for local and approved remote tools."""

    # ── Execution ─────────────────────────────────────────────────

    async def execute(self, name: str, arguments: dict) -> str:
        """Execute a tool by name with the given arguments.

        Args:
            name: Tool name.
            arguments: Keyword arguments dict (parsed from LLM JSON).

        Returns:
            Tool result as a string.
        """
        tool = self._tools.get(name)
        if not tool:
            return f"[Error] Tool '{name}' is not registered. Available: {', '.join(self.list_tools())}"

        if not self.available(name):
            return f"[Error] 工具 '{name}' 暂时不可用。"
        func = tool["function"]

        # Pre-bind arguments so signature mismatches surface as actionable,
        # schema-level errors. Parameter names are already public in the
        # tool's JSON schema, so this text is safe for the model to see.
        signature = tool.get("signature")
        if signature is not None:
            try:
                signature.bind(**arguments)
            except TypeError as e:
                return f"[Error] Invalid arguments for tool '{name}': {e}"

        try:
            provider = self._routes.get(name)
            if provider is not None:
                return await provider.call(name, arguments)
            if inspect.iscoroutinefunction(func):
                result = await func(**arguments)
            else:
                result = func(**arguments)
            return str(result) if result is not None else "(tool executed successfully, no output)"
        except Exception as e:
            # Never feed raw exception text back to the model: it can carry
            # server paths, internal URLs, or env details, and the model will
            # copy it into user-visible replies. The full traceback is logged
            # under a diagnostic code; only the safe text is returned.
            code = log_exception(f"tool '{name}' execution failed", e)
            if isinstance(e, ToolError):
                msg = e.safe_message
                return msg if msg.startswith("[Error]") else f"[Error] {msg}"
            if classify_exception(e) == "unavailable":
                return (
                    f"[Error] 工具 '{name}' 暂时不可用（超时或网络错误，诊断编号 {code}）。"
                    f"请稍后重试或改用其他方式。"
                )
            return (
                f"[Error] 工具 '{name}' 执行失败（诊断编号 {code}）。"
                f"请勿原样重试同一调用；改用其他方式或向用户说明情况。"
            )

    # ── Bulk registration ─────────────────────────────────────────

    def register_from_config(self, tools_config: List[dict]):
        """Register multiple tools from a configuration list.

        Each entry: {'name': str, 'function': callable, 'description': str, 'parameters': dict}
        """
        for tool in tools_config:
            self.register(
                name=tool["name"],
                func=tool["function"],
                description=tool["description"],
                parameters=tool["parameters"],
            )

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: str) -> bool:
        return name in self._tools
