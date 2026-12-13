"""Group cache regression checks, using an isolated database and fake model."""
import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.agent import Agent
from agent.context import _delegate_depth
from agent.group_runtime import GroupRun, _group_info, _recent_messages
from agent.group_state import GroupStore
from agent.tool_registry import ToolRegistry
from lib.token_ledger import TokenLedger, cache_probe


class CacheWindowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = GroupStore(self.root)
        self.store.group("scope")

    def test_eight_turn_stride_persists_and_never_extends_retention(self):
        previous = []
        changes = []
        for n in range(1, 66):
            event = str(n)
            self.store.commit("scope", 0, event, "speaker", f"question{n}", f"answer{n}")
            history, ids = self.store.history_snapshot("scope")
            self.assertEqual(ids, tuple(map(str, range(n - len(ids) + 1, n + 1))))
            self.assertEqual(history[-1]["content"], f"answer{n}")
            if n >= 33:
                digest = json.loads(history[0]["content"].split("\n")[1])
                self.assertEqual(len(digest), 13)
                self.assertEqual(len(history), 1 + 2 * (20 + (n - 33) % 8))
                if previous and history[:-2] != previous:
                    changes.append(n)
                previous = history
            if n == 43:
                self.store.commit("scope", 0, event, "speaker", "duplicate", "ignored")
                self.store = GroupStore(self.root)
                self.assertEqual(self.store.history("scope"), history)
                self.assertFalse(self.store.commit("scope", 7, "stale", "other", "stale", ""))
        self.assertEqual(changes, [41, 49, 57, 65])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 40)
        self.store.reset("scope")
        self.assertEqual(self.store.history_snapshot("scope"), ([], ()))
        self.store.commit("scope", 1, "new", "member", "fresh", "hello")
        self.assertEqual(self.store.history_snapshot("scope")[1], ("new",))

    def test_upgrade_existing_store(self):
        with sqlite3.connect(self.store.path) as db:
            db.execute("ALTER TABLE groups DROP COLUMN history_phase")
        self.store = GroupStore(self.root)
        self.assertEqual(self.store.group("scope")["history_phase"], 0)

    def test_rules_and_stickers_do_not_invalidate_history(self):
        old = dict(role="user", content="old question")
        run = GroupRun("assistant", "persona", [old], "data", set(), lambda: True)
        before = run.messages(None, "one")
        run.sticker_choices = [{"id": "new-sticker"}]
        run.game_intent = "story"
        run.autonomous = True
        run.restricted_help = "/admin-only"
        after = run.messages(None, "two")
        self.assertEqual(before[:before.index(old)+1], after[:after.index(old)+1])
        self.assertEqual(after[run.prefix_length], old)
        self.assertIn("new-sticker", str(after))
        self.assertIn("/admin-only", str(after))
        self.assertIn("[[GROUP_SILENT]]", str(after))
        self.assertIn("本轮问的是原作", str(after))
        token = _delegate_depth.set(1)
        try:
            delegated = run.messages(None, "child")
            self.assertNotIn(old, delegated)
            self.assertNotIn("new-sticker", str(delegated))
            self.assertNotIn("/admin-only", str(delegated))
        finally:
            _delegate_depth.reset(token)

    def test_dedup_by_id_and_trim_complete_records(self):
        ring = [(1, "member", "same", event, None)
                for event in ("stored", "a", "a", "b", "current")]
        recent = _recent_messages(ring, {}, ("stored",), "current", 4)
        self.assertEqual([x["text"] for x in recent], ["same", "same"])
        recent.insert(0, dict(text="x" * 5000))
        packed = _group_info("member", ["note"], [{"text": "fact"}] * 2, 1, recent)
        self.assertLessEqual(len(packed), 4800)
        self.assertEqual(json.loads(packed)["user_facts"], ["fact"])
        self.assertEqual(json.loads(packed)["recent_messages"], recent[1:])

    def test_agent_usage_probe_and_cleanup(self):
        ledger = TokenLedger(str(self.root))
        usage = dict(input_tokens=100, cached_input_tokens=60, uncached_input_tokens=40)

        class Client:
            async def chat_completion_with_tools(self, messages, tools, purpose, **kwargs):
                ledger.record("fake", purpose, usage)
                if messages[-1]["role"] == "tool":
                    return {"content": "done"}
                return {"tool_calls": [{"id": "call", "type": "function",
                                        "function": {"name": "get_time", "arguments": "{}"}}]}

        registry = ToolRegistry()
        registry.register("get_time", lambda: "now", "clock", {"type": "object", "properties": {}})
        agent = Agent(Client(), registry, str(self.root))
        agent._audit_dir = str(self.root)
        with patch.dict("os.environ", QQBOT_CACHE_VERSION="build1"):
            answer = asyncio.run(agent.run("private question", "u", persist=False))
        self.assertEqual(answer, "done")
        with self.assertRaises(ValueError):
            with cache_probe([{"role": "system", "content": "secret"}], [], 0, anchor="private event"):
                ledger.record("fake", "agent_loop", usage)
                raise ValueError
        ledger.record("fake", "agent_loop", usage)
        raw = next(self.root.glob("usage_*.jsonl")).read_text()
        first, second, tagged, clean = map(json.loads, raw.splitlines())
        self.assertEqual([first["cache_stage"], second["cache_stage"]], ["first", "tool"])
        self.assertEqual(first["cache_version"], "build1")
        self.assertEqual(first["prompt_hash"], second["prompt_hash"])
        self.assertTrue(tagged["window_hash"])
        self.assertNotIn("cache_stage", clean)
        for content in ("private question", "secret", "private event"):
            self.assertNotIn(content, raw)
