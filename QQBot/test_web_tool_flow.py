import asyncio
import json
import socket
import time
from types import SimpleNamespace

from agent.agent import Agent
from agent.context import _current_user_role
from agent.delegation import run_delegated_task
from agent.group_runtime import GroupRun, allowed_group_tools, current_group_run, group_web_reference, member_tag
from agent.group_state import GroupStore
from agent.permissions import PermissionManager, UserRole
from agent.tool_registry import ToolRegistry
from tools import builtin_tools


def call(name, number, **arguments):
    return {"id": f"call_{number}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}


class ScriptedClient:
    def __init__(self, *scripts):
        self.scripts = iter(scripts)
        self.requests = []

    async def chat_completion_with_tools(self, messages, tools, **_):
        self.requests.append((list(messages), tools))
        script = next(self.scripts)
        return {"content": script} if isinstance(script, str) else {"tool_calls": script}


def make_agent(tmp_path, client, handlers, max_rounds=20):
    registry = ToolRegistry()
    for name, handler in handlers.items():
        registry.register(name, handler, name, {"type": "object", "properties": {}})
    agent = Agent(client, registry, str(tmp_path), model_router=SimpleNamespace(flash_client=client),
                  max_tool_iterations=max_rounds)
    agent._audit_dir = str(tmp_path / "audit")
    return agent


def audit(tmp_path, category):
    return [json.loads(line) for path in (tmp_path / "audit").glob(f"{category}_*.jsonl")
            for line in path.read_text(encoding="utf-8").splitlines()]


def test_light_web_batches_obey_actual_limits_and_get_a_final_answer(tmp_path):
    calls = [call("search_web", 1, query="Token Plan Plus"),
             call("search_web", 2, query="  token  plan plus  "),
             call("search_web", 3, query="阿里云百炼官方文档"),
             call("search_web", 4, query="third search"),
             call("web_fetch", 5, url="https://docs.example.test/plan"),
             call("web_fetch", 6, url="https://docs.example.test/plan#models"),
             call("web_fetch", 7, url="https://docs.example.test/models"),
             call("web_fetch", 8, url="https://docs.example.test/third")]
    client = ScriptedClient(calls, "根据已有资料作答")
    agent = make_agent(tmp_path, client, {
        "search_web": lambda query: f"搜索 '{query}' 未找到相关结果。",
        "web_fetch": lambda url: "(非文本内容: application/octet-stream, 大小: 8 字节)",
    })
    assert asyncio.run(agent.run("百炼支持哪些模型？", "account", persist=False)) == "根据已有资料作答"
    assert client.requests[-1][1] == []
    assert [m["tool_call_id"] for m in client.requests[-1][0] if m["role"] == "tool"] == [
        item["id"] for item in calls
    ]
    entries = audit(tmp_path, "tool_calls")
    assert [entry["outcome"] for entry in entries] == [
        "no_results", "duplicate", "no_results", "budget_exhausted",
        "no_page_text", "duplicate", "no_page_text", "budget_exhausted",
    ]
    assert sum(entry["executed"] for entry in entries) == 4
    summary, = audit(tmp_path, "tool_runs")
    assert summary["executed_calls"] == 4 and summary["stop_reason"] == "web_budget"
    assert {entry["request_id"] for entry in entries} == {summary["request_id"]}


def test_last_round_keeps_tool_result_for_summary(tmp_path):
    client = ScriptedClient([call("get_time", 1)], "现在是 18:00")
    agent = make_agent(tmp_path, client, {"get_time": lambda: "18:00"}, max_rounds=1)
    assert asyncio.run(agent.run("现在几点？", "account", persist=False)) == "现在是 18:00"
    messages, tools = client.requests[-1]
    assert not tools
    assert any(m["role"] == "tool" and m["content"] == "18:00" for m in messages)


def test_group_reference_prefetch_is_available_to_every_role_and_scoped(tmp_path):
    store = GroupStore(tmp_path / "group")
    view = SimpleNamespace(platform="qq_official", self_id="bot", user_id="speaker",
                           is_group=True, group_id="group", reply_message_id="",
                           reply_to_bot=False, reply_context="")
    store.group("scope")
    actor = member_tag(view)
    link = "https://blog.example.test/article"
    store.commit("scope", 0, "previous", actor, "找一下这篇文章", "找到了：" + link)
    question = "概括一下这篇文章"
    reference = group_web_reference(question, view, store, "scope", 0, time.time())
    assert reference == link
    assert group_web_reference(question, view, store, "other scope", 0, time.time()) is None
    assert group_web_reference(question, view, store, "scope", 1, time.time()) is None
    assert group_web_reference(question, view, store, "scope", 0, time.time() + 301) is None
    permission = PermissionManager()
    fetched = []

    async def fetch(url):
        fetched.append(url)
        return "文章正文"

    assert "web_fetch" not in permission.get_allowed_tools(UserRole.REGULAR)
    for role in UserRole:
        allowed = allowed_group_tools(permission.get_allowed_tools(role))
        group = GroupRun("assistant", "", [], "", set(allowed), lambda: True)
        client = ScriptedClient("回答")
        agent = make_agent(tmp_path, client, {"web_fetch": fetch})
        token = current_group_run.set(group)
        try:
            assert asyncio.run(agent.run(question, "group", allowed_tools=allowed,
                                         group_web_reference=reference, persist=False)) == "回答"
        finally:
            current_group_run.reset(token)
        messages, schemas = client.requests[0]
        assert {schema["function"]["name"] for schema in schemas} == {"web_fetch"}
        assert any("文章正文" in (m.get("content") or "") for m in messages)
    assert fetched == [link] * len(UserRole)
    assert all(entry["arguments"] == {} for entry in audit(tmp_path, "tool_calls"))


def test_group_search_can_pass_a_result_url_to_fetch(tmp_path):
    link = "https://blog.example.test/article"
    client = ScriptedClient([call("search_web", 1, query="博客原文")],
                            [call("web_fetch", 2, url=link)], "正文摘要")
    agent = make_agent(tmp_path, client, {
        "search_web": lambda query: f"博客原文 | URL: {link}",
        "web_fetch": lambda url: "原文段落" if url == link else "错误链接",
    })
    allowed = allowed_group_tools(PermissionManager().get_allowed_tools(UserRole.REGULAR))
    group = GroupRun("assistant", "", [], "", allowed, lambda: True)
    token = current_group_run.set(group)
    try:
        assert asyncio.run(agent.run("找博客原文并概括", "group", allowed_tools=allowed)) == "正文摘要"
    finally:
        current_group_run.reset(token)
    assert [e["tool"] for e in audit(tmp_path, "tool_calls")] == ["search_web", "web_fetch"]
    assert any(m["role"] == "tool" and m["content"] == "原文段落" for m in client.requests[-1][0])


def test_regular_group_member_can_fetch_via_delegation(tmp_path):
    permission = PermissionManager()
    allowed = allowed_group_tools(permission.get_allowed_tools(UserRole.REGULAR))
    group = GroupRun("assistant", "", [], "", allowed, lambda: True)
    link = "https://blog.example.test/article"
    client = ScriptedClient([call("web_fetch", 1, url=link)], "正文摘要")
    agent = make_agent(tmp_path, client, {"web_fetch": lambda url: "原文段落"})

    async def classify(_):
        return "simple"

    router = SimpleNamespace(flash_client=client, classify_complexity=classify)
    group_token = current_group_run.set(group)
    role_token = _current_user_role.set(UserRole.REGULAR.value)
    try:
        result = asyncio.run(run_delegated_task("抓取网页并概括", agent=agent, model_router=router,
                                               perm_manager=permission, user_id="group-user"))
    finally:
        _current_user_role.reset(role_token)
        current_group_run.reset(group_token)
    assert result == "正文摘要"
    entry, = audit(tmp_path, "tool_calls")
    assert entry["tool"] == "web_fetch" and entry["executed"]


def test_redirect_validated_before_second_request(monkeypatch):
    def dns(host, port, **_):
        address = "93.184.216.34" if host == "public.example.test" else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, port))]

    requested = []

    async def hop(target, address, timeout):
        requested.append((str(target), address))
        location = "/article" if target.path == "/start" else "https://blocked.example.test/"
        return SimpleNamespace(status_code=302, headers={"location": location})

    monkeypatch.setattr(builtin_tools.socket, "getaddrinfo", dns)
    monkeypatch.setattr(builtin_tools, "_fetch_web_hop", hop)
    result = asyncio.run(builtin_tools.web_fetch("https://public.example.test/start"))
    assert result.startswith("[SSRF]")
    assert requested == [("https://public.example.test/start", "93.184.216.34"),
                         ("https://public.example.test/article", "93.184.216.34")]
