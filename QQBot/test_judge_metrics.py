"""Isolated judge telemetry and authenticated group dashboard tests."""
import json
import time
from datetime import timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from agent import growth_judge as judge, growth_policy, judge_metrics as metrics, judge_model as model
from agent.group_service import GroupService
from agent.group_state import GroupStore, key


@pytest.fixture
def group(tmp_path):
    store = GroupStore(tmp_path / "groups")
    scope = key("qq_official", "b", "group", "g")
    store.group(scope)
    epoch = store.configure(scope, features={"judge": True})["config"]["judge_epoch"]
    return store, scope, epoch


@pytest.mark.asyncio
async def test_screen_retry_and_failed_review_are_counted_without_content(group, monkeypatch):
    store, scope, epoch = group
    req = httpx.Request("POST", model.URL)
    post = AsyncMock(side_effect=[
        httpx.ReadTimeout("secret-body"),
        httpx.Response(200, request=req, json={
            "model": model.MODEL, "answers": {"m1": {"noul": .2}, "m2": {"noul": .9}},
            "usage": {"prompt_tokens": 50, "completion_tokens": 9, "debug": "secret-body"}}),
        httpx.Response(400, request=req, json={
            "error": {"code": "DataInspectionFailed", "message": "secret-body"}})])
    monkeypatch.setattr(model.httpx.AsyncClient, "post", post)
    monkeypatch.setattr(model.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(model, "api_key", lambda: "secret-key")
    batch = metrics.Batch("length", 2)
    result = await model.evaluate([("", "secret-chat"), ("secret-chat", "secret-reply")],
                                  lambda: True, batch=batch)
    assert result == [0, None]
    batch.completed = 1
    metrics.save(store, scope, epoch, batch)
    ops = metrics.snapshot(store, scope, "近7天")["operations"]
    assert ops["calls"] == 3 and ops["retries"] == 1 and ops["failed_calls"] == 2
    assert ops["screened"] == 2 and ops["reviews"] == 1 and ops["skipped"] == 1
    assert ops["usage"]["total"] == {"tokens": 59, "reported": 1}
    assert ops["recent"][0]["issues"] == ["初筛 · 请求超时", "复判 · HTTP 400 · DataInspectionFailed"]
    assert "secret" not in json.dumps(ops)
    with store.db() as db:
        assert "secret" not in db.execute("SELECT metrics FROM growth_judge_batches").fetchone()[0]


@pytest.mark.asyncio
async def test_missing_key_and_incomplete_usage(group, monkeypatch):
    store, scope, epoch = group
    batch = metrics.Batch("timer", 1)
    monkeypatch.setattr(model, "api_key", lambda: "")
    assert await model.evaluate([("", "text")], lambda: True, batch=batch) == [None]
    metrics.save(store, scope, epoch, batch)
    ops = metrics.snapshot(store, scope, "今日")["operations"]
    assert ops["issues"] == [("缺少百炼凭据", 1)] and ops["calls"] == 0
    assert ops["median_ms"] is None and ops["failed_batches"] == 1
    another = metrics.Batch("timer", 1, completed=1)
    another.observe("screen", 0, .123, {"input_tokens": 0, "output_tokens": "n/a"}, "")
    metrics.save(store, scope, epoch, another)
    ops = metrics.snapshot(store, scope, "今日")["operations"]
    assert ops["median_ms"] == ops["p95_ms"] == 123
    assert ops["usage"]["incoming"] == {"tokens": 0, "reported": 1}
    assert ops["usage"]["total"] == {"tokens": None, "reported": 0}


def test_monitor_respects_scope_epoch_expiry_and_membership(group):
    store, scope, epoch = group
    today = growth_policy.day_at()
    earlier = str(today - timedelta(days=6))
    entries = [(actor, earlier, 3 if i < 3 else 0) for i in range(30) for actor in ("one", "two")]
    judge.record(store, scope, epoch, entries + [("three", str(today), 0),
                                               ("four", str(today - timedelta(days=7)), 1)])
    with store.db() as db:
        db.execute("UPDATE growth_members SET judge_listed=0 WHERE actor='one'")
        db.execute("INSERT INTO growth_judge_batches(scope,finished,metrics) VALUES (?,?,?)",
                   (scope, time.time() - 32 * 86400, "{}"))
    data = metrics.snapshot(store, scope, "近7天")
    scores = data["scores"]
    assert scores["enough_samples"] == 2
    assert scores["people"] == 3 and scores["positive"] == scores["qualified"] == 2
    assert scores["listed"] == 1 and scores["positive_raw"]["median"] == 1.8
    assert scores["bins"] == [1, 0, 0, 0, 2, 0]
    assert data["operations"]["batches"] == 0 and len(data["days"]) == 2
    other = key("qq_official", "other-bot", "group", "g")
    store.group(other)
    batch = metrics.Batch("segments", 12)
    metrics.save(store, scope, epoch, batch)
    assert metrics.snapshot(store, other, "今日")["operations"]["batches"] == 0
    assert metrics.snapshot(store, scope, "上周")["operations"]["batches"] == 0
    metrics.save(store, scope, epoch + 1, batch)
    store.configure(scope, features={"judge": False})
    metrics.save(store, scope, epoch, batch)
    with store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM growth_judge_batches").fetchone()[0] == 1


def test_monitor_requires_admin_and_returns_only_aggregates(group, monkeypatch):
    from fastapi.testclient import TestClient
    from webui import group_admin, main

    store, scope, epoch = group
    judge.record(store, scope, epoch, [("secret-member", str(growth_policy.day_at()), 2)])
    groups = GroupService(store, personas=object())
    monkeypatch.setattr(group_admin, "service", lambda: groups)
    monkeypatch.setattr(main.auth, "require_setup", lambda: False)
    monkeypatch.setattr(main.auth, "is_authenticated", lambda req: req.headers.get("x-test-admin") == "yes")
    monkeypatch.setattr(main.audit, "log_action", lambda *args, **kwargs: None)
    client = TestClient(main.app)
    admin = {"X-Test-Admin": "yes"}
    path = f"/api/groups/{groups.gid(scope)}/judge"
    assert client.get("/api/groups/judge-options").status_code == 401
    options = client.get("/api/groups/judge-options", headers=admin).json()
    assert options == [{"gid": groups.gid(scope), "label": "g · qq_official · b", "enabled": True}]
    assert client.get(path).status_code == 401
    assert client.get("/judge-monitor", follow_redirects=False).status_code != 200
    assert "judge-monitor-link" in client.get("/groups", headers=admin).text
    assert "judge-monitor.js" in client.get("/judge-monitor", headers=admin).text
    assert client.get(path + "?period=invalid", headers=admin).status_code == 400
    assert client.get("/api/groups/unknown/judge", headers=admin).status_code == 404
    result = client.get(path, headers=admin)
    assert "no-store" in result.headers["Cache-Control"]
    assert result.json()["period"] == "近7天" and result.json()["scores"]["positive"] == 1
    assert "secret-member" not in result.text
