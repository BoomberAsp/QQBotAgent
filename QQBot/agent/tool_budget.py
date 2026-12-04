"""Execution limits for short web lookups, shared with delegated calls."""

import json
from collections import Counter
from contextvars import ContextVar
from urllib.parse import urlsplit
from uuid import uuid4


WEB_LIMITS = {"search_web": 2, "web_fetch": 2}
_WEB_TOTAL = 6
delegated_budget = ContextVar("delegated_tool_budget", default=None)


def tool_outcome(name, text):
    """Expose legacy string results as consistent audit and loop outcomes."""
    if text.startswith("[Permission]"):
        return "permission_denied"
    if text.startswith(("[Security", "[SSRF")):
        return "security_rejected"
    if name == "search_web" and text.startswith("搜索 '") and "未找到相关结果。" in text:
        return "no_results"
    if name == "web_fetch" and text.startswith(("(非文本内容:", "(页面内容为空)")):
        return "no_page_text"
    if text.startswith(("[Search", "[WebFetch", "[Error]", "[Git Error]", "[Code Error", "[Shell", "[PDF Error]")):
        return "timeout" if "超时" in text or "Timeout" in text else "error"
    return "ok"


def web_call_key(name, arguments):
    if name == "search_web" and isinstance(query := arguments.get("query"), str):
        return name, " ".join(query.split()).casefold()
    if name == "web_fetch" and isinstance(url := arguments.get("url"), str):
        try:
            parts = urlsplit(url.strip())
        except ValueError:
            return name, url.strip()
        return name, parts._replace(scheme=parts.scheme.lower(), netloc=parts.netloc.lower(),
                                    path=parts.path or "/", fragment="").geturl()
    return name, json.dumps(arguments, ensure_ascii=False, sort_keys=True)


class ToolBudget:
    def __init__(self, lightweight, request_id=None):
        self.request_id = request_id or uuid4().hex
        self.lightweight = lightweight
        self.counts = Counter()
        self.web_calls = set()

    @property
    def total(self):
        return self.counts.total()

    def begin(self, name, arguments):
        if not self.lightweight:
            self.counts[name] += 1
            return None
        key = web_call_key(name, arguments) if name in WEB_LIMITS else None
        if key in self.web_calls:
            return "duplicate", "[Error] 本轮已尝试同一搜索或网页。请结合已有结果作答，或使用不同的可靠来源。"
        web_started = name in WEB_LIMITS or any(self.counts[tool] for tool in WEB_LIMITS)
        if web_started and (self.total >= _WEB_TOTAL or
                            (name in WEB_LIMITS and self.counts[name] >= WEB_LIMITS[name])):
            return "budget_exhausted", "[Error] 本轮联网工具预算已用完，请根据已有资料作答。"
        self.counts[name] += 1
        if key is not None:
            self.web_calls.add(key)
        return None

    def exhausted(self, available_tools):
        if not self.lightweight or not any(self.counts[tool] for tool in WEB_LIMITS):
            return False
        available_web = WEB_LIMITS.keys() & available_tools
        return self.total >= _WEB_TOTAL or bool(available_web) and all(
            self.counts[name] >= WEB_LIMITS[name] for name in available_web
        )
