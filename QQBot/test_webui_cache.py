"""Check cache metrics from daily JSONL through the authenticated panel route."""
import asyncio
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from webui import auth, data_reader, main


def test_windowed_cache_metrics(tmp_path, monkeypatch):
    monkeypatch.setattr(data_reader, "TOKEN_DIR", tmp_path)
    today = date.today()
    base = dict(purpose="agent_loop", model="flash", input_tokens=100,
                chat_type="group", cached_input_tokens=50, cache_version="v1",
                timestamp=f"{today}T14:00:00", cache_stage="first",
                prompt_hash="prompt", tools_hash="tools", window_hash="window")
    rows = [base, dict(base, input_tokens=900, cached_input_tokens=800, cache_stage="tool"),
            dict(base, chat_type="private", cache_version="v2"),
            dict(base, purpose="triage"), dict(base, input_tokens=None),
            dict(base, input_tokens="bad"), dict(base, timestamp=f"{today}T12:00:00",
                                                  prompt_hash="other")]
    old = dict(purpose="agent_loop", model="pro", chat_type="private",
               input_tokens=200, cached_input_tokens=0)
    (tmp_path / f"usage_{today}.jsonl").write_text(
        "\n".join(map(json.dumps, rows + [old])) + '\n{"partial":')
    (tmp_path / f"usage_{today - timedelta(days=7)}.jsonl").write_text(json.dumps(old))
    all_data = data_reader.tokens_cache()
    assert set(all_data["versions"]) == {"v1", "v2", "未标记"}
    assert sum(r["requests"] for r in all_data["rows"] if not r["model"]) == 5
    assert next(r for r in all_data["rows"] if r["stage"] == "unknown")["requests"] == 1
    assert next(r for r in all_data["rows"] if r["stage"] == "first" and r["scene"] == "group")["prompts"] == 2
    assert data_reader.tokens_cache(version="absent")["rows"] == []
    assert data_reader.tokens_cache(30, version="未标记")["rows"][0]["requests"] == 2

    monkeypatch.setattr(auth, "require_setup", lambda: False)
    monkeypatch.setattr(auth, "is_authenticated", lambda request: True)

    async def request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://panel") as client:
            page = await client.get("/tokens")
            assert 'id="tbl-cache"' in page.text and 'id="cache-version"' in page.text
            result = await client.get("/api/tokens/cache", params={
                "days": 7, "version": "v1", "since": f"{today}T13:00"})
            result.raise_for_status()
            return result.json()

    total, first, tool = asyncio.run(request())["rows"]
    assert (first["stage"], tool["stage"]) == ("first", "tool")
    assert total["scene"] == "group" and total["requests"] == 2
    assert total["hit_rate"] == .85 and total["uncached_input_tokens"] == 150
    assert total["mean"] == total["median"] == 75 and total["p90"] == 100
    assert total["prompts"] == total["tool_sets"] == total["windows"] == 1
