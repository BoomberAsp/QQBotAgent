"""Regression tests for the rendered and searchable character entry."""
import asyncio
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from lib import character_entry as ce
from scripts import render_skill_cards as cards
from tools import card_renderer as cr, character_detail, character_effects
from tools.wiki_scraper import WikiScraper


def test_awakening_reaches_card_text_background_and_search(tmp_path, monkeypatch):
    monkeypatch.setenv("GAMEDATA_DIR", str(tmp_path))
    monkeypatch.setenv("WIKI_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(ce, "wiki_cache_dir", lambda: str(tmp_path))
    skill = {"role": "H016", "slot": 2, "type": "Passive", "awaken_level": 3,
             "descriptions": {"zh_hans": "连斩。敌人死亡时，自身行动值提升 50%"},
             "descriptions_before_awaken": {"zh_hans": "连斩。"}}
    role = {"names": {"zh_hans": "埃帕蒂", "en": "Apathy"}, "hidden_skill_ids": ["H016S4"],
            "skills": [{"id": "H016S2", "slot": 2, "name": {"zh_hans": "风牙连斩", "en": "Combo"}},
                       {"id": "H016S4", "slot": 4, "name": {"en": "Combo"}}]}
    wiki = {"title": "Apathy", "id": "H016", "skills": [{"name_en": "Combo", "des": "Wiki",
            "des2": "旧版", "multi": "倍率", "soul": "1"}], "_card_hash": "stale"}
    def write(name, data):
        (tmp_path / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def write_skills():
        write("skills.json", {"skills": {"H016S2": skill, "H016S4": dict(skill, slot=4)}})

    write_skills()
    write("roles.json", {"roles": {"H016": role}})
    write("character_details.json", {"data": {"Apathy": wiki}})
    ce.invalidate()
    entry = ce.build_entry("埃帕蒂")
    item, = entry["skills"]
    assert (item["des"], item["des2"]) == (skill["descriptions"]["zh_hans"], "连斩。")
    assert (item["multi"], item["soul"], item["type"]) == ("倍率", "1", "Passive")
    assert entry["_card_hash"] != "stale"
    with (patch.object(character_detail, "lookup_character", return_value=wiki),
          patch.object(character_detail, "_maybe_refresh_characters"),
          patch.object(cr, "render_character_card_if_stale", return_value="card.png") as render):
        text, path = asyncio.run(character_detail.character_detail_with_card("埃帕蒂"))
        assert text.count("敌人死亡时") == 1 and path == "card.png"
        render.assert_called_once_with(entry)
    with patch.object(cr, "render_character_card_if_stale") as render:
        asyncio.run(WikiScraper._background_render_cards(None, [wiki], "character"))
        render.assert_called_once_with(entry)
    assert wiki["skills"][0]["des"] == "Wiki"
    result = json.loads(asyncio.run(character_effects.search_character_effects(
        role="H016", keywords=["敌人死亡", "行动值"], release_status="all")))
    assert result["matched"] == 1
    hit, = result["items"][0]["text_matches"]
    assert hit["id"] == "H016S2" and hit["awaken_level"] == 3
    skill["descriptions_before_awaken"]["zh_hans"] = "新版本基础连斩。"
    write_skills()
    changed = ce.build_entry("H016")
    assert changed["_card_hash"] != entry["_card_hash"]
    assert changed["skills"][0]["des2"] == "新版本基础连斩。"
    ce.invalidate()


def test_legacy_export_retains_wiki_and_skips_hidden_followups():
    refs = [{"id": f"H001S{i}", "slot": i, "name": {"en": "Combo" if i in (2, 4) else str(i)}}
            for i in range(1, 5)]
    game = {"names": {"zh_hans": "角色"}, "skills": refs}
    wiki = {"skills": [{}, {"name_en": "Combo", "des": "Wiki 主描述", "des2": "Wiki 强化前"}, {}]}
    entry = cards.build_entry("H001", game, wiki, {})
    assert len(entry["skills"]) == 3
    assert entry["skills"][1]["des"] == "Wiki 主描述"
    assert entry["skills"][1]["des2"] == "Wiki 强化前"


def test_awakening_moves_slots_without_losing_legacy_wiki_text():
    game = {"names": {"zh_hans": "角色"}, "hidden_skill_ids": [],
            "skills": [{"id": "H001S1", "slot": 1}, {"id": "H001S2", "slot": 2}]}
    wiki = {"skills": [{"des2": "旧版强化前"}, {"des": "旧版主描述", "burst": "追加回合"}]}
    data = {"skills": {"H001S1": {"descriptions": {"zh_hans": "攻击"}}}}
    assert cards.build_entry("H001", game, wiki, data)["skills"][0]["des2"] == "旧版强化前"
    data["skills"]["H001S2"] = {
        "awaken_level": 3, "descriptions": {"zh_hans": "攻击两次"},
        "descriptions_before_awaken": {"zh_hans": "攻击一次"}}
    first, second = cards.build_entry("H001", game, wiki, data)["skills"]
    assert first["des"] == "攻击" and "des2" not in first
    assert second["des2"] == "攻击一次" and second["burst"] == "追加回合"


def test_rubi_cache_checks_real_inputs_and_output(tmp_path, monkeypatch):
    for field in ("_PORTRAIT_DIR", "_ICON_DIR", "_SKILL_DIR", "_CARD_DIR"):
        directory = tmp_path / field
        directory.mkdir()
        monkeypatch.setattr(cr, field, str(directory))
    monkeypatch.setattr(cr, "_CARD_HASH_FILE", str(tmp_path / "_hashes.json"))
    entry = {"id": "H076", "title": "Rubi", "name_cn": "露比"}
    image = Path(cr._portrait_path(entry))
    card = Path(cr.render_character_card_if_stale(entry))
    placeholder = card.read_bytes()
    with Image.open(card) as saved:
        assert "ark_portrait_sha256" not in saved.info
    with patch.object(cr, "render_character_card", wraps=cr.render_character_card) as render:
        for channel in (40, 60):
            Image.new("RGBA", (80, 100), (channel, 20, 10, 255)).save(image)
            cr.render_character_card_if_stale(entry)
            with Image.open(card) as saved:
                assert saved.info["ark_role_id"] == "H076"
                assert saved.info["ark_portrait_sha256"] == hashlib.sha256(image.read_bytes()).hexdigest()
                assert saved.getpixel((cr.PAD + 50, cr.PAD + 50))[0] == channel
        assert render.call_count == 2
        cr.render_character_card_if_stale(entry)
        assert render.call_count == 2
        card.write_bytes(placeholder)
        cr.render_character_card_if_stale(entry)
        assert render.call_count == 3 and card.read_bytes() != placeholder
        cr.render_character_card_if_stale(entry, force=True)
        cr.render_character_card_if_stale(entry)
        assert render.call_count == 4
        for path in (cr._icon_path(entry), cr._skill_icon_path(entry, 2)):
            for channel in (20, 80):
                Image.new("RGB", (8, 8), (0, channel, 0)).save(path)
                cr.render_character_card_if_stale(entry)
        assert render.call_count == 8
