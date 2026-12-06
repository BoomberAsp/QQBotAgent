"""Regression coverage for growth accounting, portrait eligibility and public walls."""
import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from PIL import Image

from agent import group_growth as growth, growth_collection as collection
from agent import growth_gacha, growth_media, growth_profiles
from agent.group_state import GroupStore, identity_for, scope_for
from agent.inbound import InboundMessage

WHEN = 1796550000


@pytest.fixture
def group(tmp_path, monkeypatch):
    monkeypatch.setattr(collection, "user_home", lambda owner: tmp_path / "users" / str(abs(hash(owner))))
    store = GroupStore(tmp_path / "groups")
    view = InboundMessage("31", is_group=True, group_id="g", self_id="bot", platform="onebot",
                          explicit_mention=True, mentioned=True, sender_name="小林", message_id="first")
    scope = scope_for(view)
    store.configure(scope, features={"wallet": True, "bond": True, "gacha": True, "image": True})
    store.identity(view)
    return store, scope, view, identity_for(view)


def test_mention_natural_follow_and_daily_caps(group):
    store, scope, view, actor = group
    store.configure(scope, mode="natural", receive_all=True)
    silent = replace(view, explicit_mention=False, mentioned=False, message_id="silent")
    quoted = replace(silent, reply_author_id="bot", reply_message_id="m", message_id="reply")
    assert growth.reward(store, silent, "interaction", when=WHEN) == {}
    assert growth.reward(store, quoted, "interaction", when=WHEN)["coins"] == 5
    assert growth.reward(store, replace(quoted, explicit_mention=True), "interaction", when=WHEN)["duplicate"]
    for number in range(2, 33):
        award = growth.reward(store, replace(view, message_id=f"msg-{number}"), "interaction", when=WHEN)
        assert award["coins"] == {5: 3, 15: 5, 30: 10}.get(number, 0)
    assert growth.reward(store, view, "checkin", when=WHEN)["coins"] == 10
    assert growth.reward(store, replace(view, message_id="check2"), "checkin", when=WHEN)["coins"] == 0
    assert growth.profile(store, scope, actor)["balance"] == 33
    assert growth.relationship(store, scope, actor, "assistant")[2] == 14
    store.configure(scope, mode="follow")
    assert not growth.reward(store, replace(quoted, message_id="reply2"), "interaction", when=WHEN)
    assert growth.reward(store, replace(view, message_id="tomorrow"), "checkin", when=WHEN + 86400)["coins"] == 10


def test_draw_replay_is_free_and_can_be_read_after_switch_off(group):
    store, scope, view, actor = group
    growth.reward(store, view, "checkin", when=WHEN)
    card = dict(id="c1", name="测试角色", kind="character", rarity=5, art="a" * 64)
    snapshot = growth_gacha.Snapshot("常规招募", "", "version", 1., (card,), (1.,))
    row = growth.draw(store, scope, actor, "one", snapshot, 1)
    assert json.loads(row["result"]) == [card]
    growth.draw(store, scope, actor, "two", snapshot, 1)
    token, cost, _ = growth.offer(store, scope, actor, snapshot, 10)
    assert cost == 10
    with pytest.raises(ValueError, match="不属于"):
        growth.confirm_offer(store, scope, "other actor", token)
    store.configure(scope, features={"wallet": True, "gacha": False})
    assert growth.draw(store, scope, actor, "one", snapshot, 1) == row
    with pytest.raises(ValueError, match="关闭抽卡"):
        growth.draw(store, scope, actor, "third", snapshot, 1)
    assert growth.profile(store, scope, actor)["balance"] == 8
    assert "rare" in growth.profile(store, scope, actor)["badges"]
    assert collection.inventory(store, actor)[collection.item_key(card)]["count"] == 2
    assert growth_profiles.scores(store, scope, "收藏", "")[0][2] == 5


def test_filters_art_before_drawing_and_blocks_empty_rarity_bucket(group, monkeypatch, tmp_path):
    from plugins import pullingMonitor
    from tools import wiki_scraper

    store, _, _, _ = group
    monkeypatch.setattr(wiki_scraper, "PORTRAIT_DIR", str(tmp_path))
    art = tmp_path / "visible.png"
    Image.new("RGB", (300, 450), "blue").save(art)
    pools = {"three_color_five_star": {"star": 5, "type": "character", "items": [
        {"id": "visible", "name": "有图"}, {"id": "missing", "name": "缺图"}]}}
    banners = {"常规招募": {"categories": [{"pool": "three_color_five_star", "prob": 100}]}}
    monkeypatch.setattr(pullingMonitor, "_load_gacha_data", lambda: {"pools": pools, "banners": banners})
    snapshot = growth_gacha.snapshot(store, "常规招募")
    assert [entry["name"] for entry in snapshot.items] == ["有图"]
    assert (store.root / "growth_art" / (snapshot.items[0]["art"] + ".png")).exists()
    art.unlink()
    with pytest.raises(ValueError, match="缺少合格素材"):
        growth_gacha.snapshot(store, "常规招募")


def test_lookup_confirms_same_name_and_publishes_wall(group, monkeypatch):
    store, scope, view, actor = group
    growth.reward(store, view, "checkin", when=WHEN)
    other = identity_for(replace(view, user_id="32"))
    with store.db() as db:
        growth.observe_member(db, scope, other, "小林")
    assert len(growth_profiles._target_candidates(store, view, "小林")) == 2
    assert growth_profiles._target_candidates(store, replace(view, mentioned_ids=("32",)), "") == [{"actor": other}]
    monkeypatch.setattr(growth_profiles, "schedule", lambda *_: None)
    _, _, token = growth_profiles._edit_layout(store, view, "徽章 1 初次报到")
    with pytest.raises(ValueError, match="不属于"):
        growth_profiles.publish(store, replace(view, user_id="32"), token)
    growth_profiles.publish(store, view, token)
    growth_profiles._refresh(store, scope, actor)
    path, _ = growth_profiles._profile_paths(actor, scope, actor)
    with Image.open(path) as image:
        assert image.size == (1440, 1080)
    assert growth.profile(store, scope, actor)["badges_layout"][0] == "checkin"


def test_extra_quota_refunded_once_on_failure_and_disabled_group_cannot_purchase(group, monkeypatch):
    store, scope, view, actor = group
    monkeypatch.setattr(growth_media.media_gen, "is_image_available", lambda: True)
    with store.db() as db:
        growth.observe_member(db, scope, actor, view.sender_name)
        growth._wallet(db, scope, actor, "test-funding", "test", 40, WHEN)
        db.execute("INSERT INTO growth_media_offers VALUES (?,?,?,?,?,?,?)",
                   ("offer", scope, actor, "art", 0, "雨夜", 4102444800))
    assert growth_media._charge(store, scope, actor, "purchase") == 1
    assert growth_media._charge(store, scope, actor, "purchase") == 1
    assert growth.profile(store, scope, actor)["balance"] == 5
    offer = growth_media._offer_for(store, scope, actor, "offer")
    job, fresh = growth_media._reserve(store, scope, actor, offer, actor)
    assert fresh and job["state"] == "running"
    assert not growth_media._reserve(store, scope, actor, offer, actor)[1]
    growth_media._finish(store, "offer", False)
    growth_media._finish(store, "offer", False)
    with store.db() as db:
        assert db.execute("SELECT balance FROM growth_quota").fetchone()[0] == 1
    store.configure(scope, features={"wallet": True, "image": False})
    with pytest.raises(ValueError, match="关闭生图"):
        growth_media._charge(store, scope, actor, "another")


def test_three_slots_only(group, tmp_path):
    _, _, _, actor = group
    first, second = tmp_path / "1.png", tmp_path / "2.png"
    Image.new("RGB", (300, 400), "blue").save(first)
    Image.new("RGB", (300, 400), "green").save(second)
    collection.set_variant(actor, "card", 1, source=first)
    collection.set_variant(actor, "card", 1, source=first)
    with pytest.raises(ValueError, match="槽位"):
        collection.set_variant(actor, "card", 1, source=second)
    with pytest.raises(ValueError, match="槽位"):
        collection.set_variant(actor, "card", 4, source=second)
    collection.set_variant(actor, "card", 1, source=second, allow_replace=True)
    assert len(collection.variants(actor, "card")["slots"]) == 1


@pytest.mark.asyncio
async def test_img2img_success_is_recoverable_and_saves_achievement(group, monkeypatch, tmp_path):
    store, scope, view, actor = group
    monkeypatch.setattr(growth_media.media_gen, "is_image_available", lambda: True)
    monkeypatch.setenv("GROWTH_IMAGE_PRICE", "35")
    source = tmp_path / "source.png"
    Image.new("RGB", (300, 450), "blue").save(source)
    card = dict(id="c1", name="测试角色", kind="character", rarity=5, art="a" * 64)
    snapshot = growth_gacha.Snapshot("常规招募", "", "v", 1.0, (card,), (1.0,))
    with store.db() as db:
        growth.observe_member(db, scope, actor, view.sender_name)
        growth._wallet(db, scope, actor, "fund", "test", 40, WHEN)
        db.execute("INSERT INTO growth_media_offers VALUES (?,?,?,?,?,?,?)",
                   ("portrait", scope, actor, collection.item_key(card), 0, "雨夜街头", 4102444800))
    growth.draw(store, scope, actor, "pull", snapshot, 1)
    growth_media._charge(store, scope, actor, "buy")
    offer = growth_media._offer_for(store, scope, actor, "portrait")
    job, fresh = growth_media._reserve(store, scope, actor, offer, actor)
    assert fresh

    async def provider(prompt, **kwargs):
        assert "雨夜街头" in prompt and "五官比例" in prompt
        assert kwargs["reference_image_path"] == str(source)
        assert kwargs["size"] == "1024*1536"
        Image.new("RGB", (320, 480), "purple").save(kwargs["out_path"])
        return kwargs["out_path"]

    monkeypatch.setattr(growth_media.media_gen, "generate_image", provider)
    await growth_media._generate(store, job, card["name"], offer["prompt"], source)
    ready = growth_media._job_for(store, scope, actor, "portrait")
    assert ready["state"] == "ready"
    growth_media._save(store, scope, actor, actor, ready, 1, False)
    assert collection.image_for(store, actor, collection.item_key(card), card, 1).is_file()
    assert "art" in growth.profile(store, scope, actor)["badges"]


def test_official_group_decode_preserves_avatar_in_both_event_modes():
    from adapters import qq_official

    url = "https://q.qlogo.cn/test-profile"
    payload = {
        "id": "message",
        "group_openid": "group",
        "group_id": "group",
        "content": "hi",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "author": {"id": "member", "member_openid": "member", "bot": False,
                   "member_role": "member", "avatar": url, "member_nickname": "小林"},
    }
    for event_type in qq_official._CARD_EVENTS:
        event = event_type.model_validate(payload)
        view = qq_official.build_view(SimpleNamespace(self_id="bot"), event)
        assert view.sender_avatar == url
        assert view.sender_name == "小林"

