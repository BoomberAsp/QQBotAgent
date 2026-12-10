"""Regression coverage for the verified Ark community rating snapshot."""

import asyncio
import json
from types import SimpleNamespace

from lib.game_intent import classify_group_followup, game_intent, game_reply_rule
from tools import character_rating


def test_verified_snapshot_and_project_aliases():
    data = json.loads(asyncio.run(character_rating.lookup_character_rating(
        ["大哥", "水琴", "暗扇", "咲", "H196", "不存在的测试角色"], scope="arena_offense",
    )))
    assert (data["coverage"], data["updated_on"], data["field"]) == (66, "2026-11-07", "综合强度")
    assert data["rating_scope"] == "overall" and not data["scope_matches"]
    assert [(item.get("role_id"), item.get("tier"), item["status"]) for item in data["items"]] == [
        ("H165", "T0", "rated"), ("H156", "T0", "rated"), ("H171", "T0.5", "rated"),
        ("H613", "T0.5", "rated"), ("H196", "T0", "rated"), (None, None, "unknown"),
    ]
    assert data["items"][0]["source_row"] == 2


def test_ambiguous_alias_and_unreleased_shortlist(monkeypatch):
    rows = {
        "H182": {"id": "H182", "name_cn": "望月", "search_terms": ["重名别称"], "release_status": "unreleased"},
        "H165": {"id": "H165", "name_cn": "彼岸花茱莉亚", "search_terms": ["重名别称"], "release_status": "released"},
        "H999": {"id": "H999", "name_cn": "测试未收录角色", "search_terms": ["测试未收录角色"],
                 "release_status": "released"},
    }
    monkeypatch.setattr(character_rating, "WikiCatalog", lambda: SimpleNamespace(entries_with_aliases=lambda: rows))
    data = json.loads(asyncio.run(character_rating.lookup_character_rating(["重名别称", "ｈ１８２", "H999"])))
    assert data["items"][0]["status"] == "ambiguous"
    assert [item["role_id"] for item in data["items"][0]["candidates"]] == ["H165", "H182"]
    assert data["items"][1]["release_status"] == "unreleased"
    assert data["items"][2]["status"] == "unrated" and data["items"][2]["tier"] is None
    shortlist = json.loads(asyncio.run(character_rating.lookup_character_rating(limit=1)))
    assert shortlist["scope_matches"]
    assert [item["role_id"] for item in shortlist["items"]] == ["H165"]
    assert asyncio.run(character_rating.lookup_character_rating([])).startswith("[Error]")


def test_ark_recommendation_and_short_followups_use_gameplay():
    for text in ("克制咲的角色", "有什么角色不吃操作的轮椅吗", "竞技场", "我所有角色都有，推荐不用操作的"):
        assert game_intent(text, game="ark_re") == "gameplay"
    assert game_intent("咲剧情里克制自己吗", game="ark_re") == "story"
    assert game_intent("进攻", game="ark_re") == ""
    assert classify_group_followup("进攻", entity_terms=lambda: [], related_context=lambda: "竞技场") == (
        "gameplay", "进攻",
    )
    assert classify_group_followup("进攻", entity_terms=lambda: [], related_context=lambda: "") == (
        "undecided", "进攻",
    )
    assert "lookup_character_rating" in game_reply_rule("gameplay", rating_available=True)
    assert "lookup_character_rating" not in game_reply_rule("gameplay")
    assert "lookup_character_rating" not in game_reply_rule("story", rating_available=True)
