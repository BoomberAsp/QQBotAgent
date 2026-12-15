"""Read-only MCP over stdio. stdout is reserved for protocol messages."""
import asyncio
import inspect
import os

from mcp import MCPError, stdio_server, types
from mcp.server.lowlevel import Server

from .contracts import BY_NAME, validators

VALIDATORS = validators()


async def list_tools(context, params):
    tools = [types.Tool(name=t.name, description=t.description, input_schema=t.parameters)
             for t in BY_NAME.values()]
    return types.ListToolsResult(tools=tools, ttl_ms=300_000, cache_scope="private")


def result(text, *, error=False):
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=error)


async def call_tool(context, params):
    name = params.name
    if name not in BY_NAME:
        raise MCPError(-32602, "Unknown tool")
    arguments = params.arguments if params.arguments is not None else {}
    if not VALIDATORS[name].is_valid(arguments):
        return result(f"[Error] Invalid arguments for tool '{name}'", error=True)
    try:
        value = BY_NAME[name].function(**arguments)
        if inspect.isawaitable(value):
            value = await value
        return result(value, error=value.startswith("[地图]"))
    except Exception:
        return result("[Error] 查询失败，请稍后重试。", error=True)


async def main():
    os.environ["QQBOT_INFO_WORKER"] = "1"
    server = Server("qqbot-info", version="1.0.0", on_list_tools=list_tools,
                    on_call_tool=call_tool)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
