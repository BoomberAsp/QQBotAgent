"""Task-local link for Host tools with authorized pre/post processing."""
from contextvars import ContextVar

current_call = ContextVar("mcp_core_call", default=None)
