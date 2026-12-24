"""Task-local link for Host tools with authorized pre/post processing."""
from contextvars import ContextVar

current_call = ContextVar("mcp_core_call", default=None)
generation_valid = ContextVar("mcp_generation_valid", default=None)
