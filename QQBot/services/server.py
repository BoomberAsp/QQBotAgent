"""One fixed domain per stdio subprocess. Reserve stdout for MCP frames."""
import asyncio
import importlib
import json
import sys

from jsonschema import Draft202012Validator
from mcp import MCPError, stdio_server, types
from mcp.server.lowlevel import Server

from .domains import contracts
from .info.server import result


async def main(domain):
    definitions = contracts(domain)
    handlers = importlib.import_module(f"services.{domain}")
    checks = {name: Draft202012Validator({**item["parameters"], "additionalProperties": False})
              for name, item in definitions.items()}

    async def list_tools(context, params):
        tools = [types.Tool(name=name, description=item["description"], input_schema=item["parameters"])
                 for name, item in definitions.items()]
        return types.ListToolsResult(tools=tools, ttl_ms=300_000, cache_scope="private")

    async def call_tool(context, params):
        if params.name not in checks:
            raise MCPError(-32602, "Unknown tool")
        args = params.arguments if params.arguments is not None else {}
        if not checks[params.name].is_valid(args):
            return result("[Error] 参数校验失败。", error=True)
        try:
            data = await handlers.execute(params.name, dict(args))
            body = json.dumps(data, ensure_ascii=False, allow_nan=False)
            if len(body.encode()) > 512 * 1024:
                return result("[Error] 结果过大，请缩小查询范围。", error=True)
            return result(body)
        except Exception:
            return result("[Error] 查询处理失败。", error=True)

    server = Server("qqbot-" + domain, version="1.0.0", on_list_tools=list_tools, on_call_tool=call_tool)
    async with stdio_server() as (reader, writer):
        sys.stdout = sys.stderr
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
