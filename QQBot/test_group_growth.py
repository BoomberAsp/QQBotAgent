"""Regression coverage for growth accounting, portrait eligibility and public walls."""
import io
import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
        db.execute("INSERT INTO growth_media_offers (id,scope,actor,item,slot,prompt,expires) VALUES (?,?,?,?,?,?,?)",
                   ("offer", scope, actor, "art", 0, "雨夜", 4102444800))
    token, _, _ = growth_media._quota_offer(store, scope, actor)
    assert growth_media._charge(store, scope, actor, token) == 1
    assert growth_media._charge(store, scope, actor, token) == 1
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


@pytest.mark.asyncio
async def test_group_image_buttons_follow_shop_preview_and_quota_state(group, monkeypatch):
    from lib.button_spec import validate as validate_buttons

    store, scope, view, actor = group
    monkeypatch.setattr(growth_media.media_gen, "is_image_available", lambda: True)
    monkeypatch.setattr(growth_media, "_expand", AsyncMock(return_value="雨夜书店"))
    sender = SimpleNamespace(send_group_keyboard=AsyncMock(return_value="sent"),
                             send_group_text=AsyncMock(return_value="sent"))

    def buttons():
        _, rows, plain = sender.send_group_keyboard.await_args.args
        assert not validate_buttons(rows)
        return {button.label: button for row in rows for button in row}, plain

    await growth_media.dispatch(view, sender, store, "/群商店", "")
    controls, plain = buttons()
    assert controls["兑换配额"].data == "/兑换生图"
    assert controls["生图指引"].data == "/生图"
    assert controls["藏品生图"].data == "/立绘生成 " and not controls["藏品生图"].enter
    assert "/兑换生图" in plain and "/立绘生成" in plain

    await growth_media.dispatch(view, sender, store, "/生图", "")
    controls, plain = buttons()
    assert controls["填写描述"].data == "/生图 " and not controls["填写描述"].enter
    assert "预览免费" in plain
    with store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM growth_media_offers").fetchone()[0] == 0

    await growth_media.dispatch(view, sender, store, "/生图", "雨夜书店")
    controls, plain = buttons()
    confirm = controls["确认生图"].data.split()[-1]
    assert controls["调整尺寸"].data == f"/生图尺寸 {confirm} " and not controls["调整尺寸"].enter
    assert "配额不足" in plain and controls["兑换配额"].data == "/兑换生图"
    assert not controls["修改描述"].enter
    await growth_media.dispatch(replace(view, message_id="confirm-without-quota"), sender, store, "/确认生图", confirm)
    controls, plain = buttons()
    assert "暂时无法生图" in plain and "兑换配额" in controls
    with store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM growth_media").fetchone()[0] == 0

    store.configure(scope, features={"image": True, "wallet": False})
    await growth_media.dispatch(view, sender, store, "/群商店", "")
    controls, plain = buttons()
    assert "兑换配额" not in controls and "尚未开启群币" in plain

    store.configure(scope, features={"image": False, "wallet": True})
    sender.send_group_keyboard.reset_mock()
    await growth_media.dispatch(view, sender, store, "/群商店", "")
    sender.send_group_keyboard.assert_not_awaited()
    assert "关闭生图" in sender.send_group_text.await_args.args[0]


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
        db.execute("INSERT INTO growth_media_offers (id,scope,actor,item,slot,prompt,expires) VALUES (?,?,?,?,?,?,?)",
                   ("portrait", scope, actor, collection.item_key(card), 0, "雨夜街头", 4102444800))
    growth.draw(store, scope, actor, "pull", snapshot, 1)
    token, _, _ = growth_media._quota_offer(store, scope, actor)
    growth_media._charge(store, scope, actor, token)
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
    monkeypatch.setattr(growth_profiles, "schedule", lambda *args: None)
    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="sent"),
                             send_group_reply_image=AsyncMock(return_value="sent"))
    await growth_media._deliver(store, sender, job)
    assert "/立绘结果 portrait" in sender.send_group_text.await_args.args[0]
    await growth_media._deliver(store, sender, ready)
    assert "/保存立绘 portrait" in sender.send_group_text.await_args.args[0]

    async def save(args):
        await growth_media.dispatch(view, sender, store, "/保存立绘", args)
        return sender.send_group_text.await_args.args[0]

    key = collection.item_key(card)
    collection.set_variant(actor, key, 1, source=source, name="旧作")
    selection = await save("portrait")
    assert "1 号槽 · 旧作" in selection and "/保存立绘 portrait 3" in selection
    with pytest.raises(ValueError, match="没有找到本人的生图作业"):
        await growth_media.dispatch(replace(view, user_id="another"), sender, store, "/保存立绘", "portrait")

    revision = collection.variants(actor, key)["slots"]["1"]["art"][:16]
    assert f"/保存立绘 portrait 1 替换 {revision}" in await save("portrait 1")
    later = tmp_path / "later.png"
    Image.new("RGB", (320, 480), "green").save(later)
    collection.set_variant(actor, key, 1, source=later, name="后来保存的作品", allow_replace=True)
    slot = collection.variants(actor, key)["slots"]["1"]
    fresh_revision = slot["art"][:16]
    assert f"/保存立绘 portrait 1 替换 {fresh_revision}" in await save(f"portrait 1 替换 {revision}")
    assert collection.variants(actor, key)["slots"]["1"] == slot
    assert "已保存" in await save(f"portrait 1 替换 {fresh_revision}")
    assert collection.image_for(store, actor, key, card, 1).is_file()
    assert "art" in growth.profile(store, scope, actor)["badges"]


@pytest.mark.asyncio
async def test_profile_navigation_uses_viewer_and_falls_back_to_commands(group, monkeypatch):
    store, scope, view, actor = group
    growth.reward(store, view, "checkin", when=WHEN)
    monkeypatch.setattr(growth_profiles, "schedule", lambda *args: None)
    path, _ = growth_profiles._profile_paths(actor, scope, actor)
    path.parent.mkdir(parents=True)
    Image.new("RGB", (20, 20)).save(path)
    _, meta = growth_profiles._profile_paths(actor, scope, actor)
    meta.write_text(json.dumps({"version": 0, "style": growth_profiles.render.PROFILE_RENDER_STYLE}), encoding="utf-8")
    sender = SimpleNamespace(send_group_keyboard=AsyncMock(return_value="sent"),
                             send_group_reply_image=AsyncMock(return_value="sent"), group_reply_slots=4)

    await growth_profiles.send_profile(store, view, sender, actor)
    sender.send_group_reply_image.assert_awaited_once()
    args = sender.send_group_keyboard.await_args
    assert [button.data for button in args.args[1][0]] == ["/收藏", "/主页编辑"]
    assert "/收藏" not in args.args[0] and "/收藏" in args.kwargs["fallback_markdown"]

    visitor = replace(view, user_id="another")
    await growth_profiles.send_profile(store, visitor, sender, actor)
    assert [button.data for button in sender.send_group_keyboard.await_args.args[1][0]] == ["/主页"]

    text = AsyncMock(return_value="sent")
    await growth_profiles.send_profile(store, view, SimpleNamespace(send_group_text=text, group_reply_slots=1), actor)
    assert all(value in text.await_args.args[0] for value in ("群币 10", "/收藏", "/主页编辑"))


@pytest.mark.asyncio
async def test_profile_rebuilds_legacy_cache_and_displays_one_frame(group, monkeypatch, tmp_path):
    store, scope, view, actor = group
    growth.reward(store, view, "checkin", when=WHEN)
    pictures = {}
    for name, color in (("secondary", "#6ba8de"), ("tertiary", "#ed9514")):
        image = tmp_path / f"{name}.png"
        Image.new("RGB", (120, 180), color).save(image)
        pictures[name] = image
    monkeypatch.setattr(collection, "inventory", lambda *_: {name: {"name": name} for name in pictures})
    loaded = []

    def image_for(_store, _owner, key, _card, _slot):
        loaded.append(key)
        return pictures[key]

    monkeypatch.setattr(collection, "image_for", image_for)
    layout = [None, {"key": "secondary", "slot": 0, "fit": "完整"},
              {"key": "tertiary", "slot": 0, "fit": "完整"}]
    with store.db() as db:
        db.execute("UPDATE growth_members SET art_layout=? WHERE scope=? AND actor=?",
                   (json.dumps(layout), scope, actor))
    path, meta = growth_profiles._profile_paths(actor, scope, actor)
    path.parent.mkdir(parents=True)
    Image.new("RGB", (20, 20)).save(path)
    version = growth.profile(store, scope, actor)["profile_version"]
    meta.write_text(json.dumps({"version": version}), encoding="utf-8")
    sender = SimpleNamespace(send_group_reply_image=AsyncMock(return_value="sent"),
                             send_group_text=AsyncMock(return_value="sent"))

    await growth_profiles.send_profile(store, view, sender, actor)
    sender.send_group_reply_image.assert_awaited_once()
    assert growth.profile(store, scope, actor)["art_layout"] == layout
    assert json.loads(meta.read_text(encoding="utf-8"))["style"] == growth_profiles.render.PROFILE_RENDER_STYLE
    with Image.open(path) as snapshot:
        assert snapshot.size == (1440, 1080)
        assert snapshot.getpixel((1100, 604)) == (107, 168, 222)
        assert loaded == ["secondary"]
        outer_frame_pixel = snapshot.getpixel((938, 604))

    with pytest.raises(ValueError, match="1 号画框"):
        growth_profiles._edit_layout(store, view, "立绘 2 tertiary")
    _, _, token = growth_profiles._edit_layout(store, view, "立绘 1 清空")
    growth_profiles.publish(store, view, token)
    task = growth_profiles.schedule(store, scope, actor)
    if task:
        await task
    assert growth.profile(store, scope, actor)["art_layout"] == [None]
    with Image.open(path) as snapshot:
        assert snapshot.getpixel((938, 604)) == outer_frame_pixel
        assert snapshot.getpixel((1100, 604)) == (35, 42, 43)


def test_profile_renders_all_current_achievement_images(tmp_path):
    from agent import growth_render as render

    keys = list(growth.BADGES)
    asset_dir = render.PROFILE_ART / "badges"
    assert {path.stem for path in asset_dir.glob("*.png")} == set(keys)
    info = {"name": "展览示例", "avatar": "", "balance": 0,
            "badges_layout": keys, "badges": {key: WHEN for key in keys}}
    with render.profile_image(tmp_path, info, None) as wall:
        for index, key in enumerate(keys):
            with Image.open(asset_dir / f"{key}.png") as asset:
                assert asset.mode == "RGBA"
                assert asset.size == (512, 512)
                assert asset.getpixel((0, 0))[3] == 0
                assert asset.getpixel((256, 256))[3] >= 240
                with asset.resize((128, 128), Image.Resampling.LANCZOS) as badge:
                    *foreground, alpha = badge.getpixel((64, 64))
                background = (38, 59, 70)  # The badge board beneath the artwork.
                expected = tuple((fg * alpha + bg * (255 - alpha) + 127) // 255
                                 for fg, bg in zip(foreground, background))
            position = (209 + index % 3 * 256, 421 + index // 3 * 209)
            assert wall.getpixel(position) == expected


@pytest.mark.asyncio
async def test_rank_switch_buttons_follow_the_snapshot(group, monkeypatch):
    store, _, view, actor = group
    monkeypatch.setattr(growth_profiles, "scores", lambda *_: [(actor, {"name": "小林"}, 16, "16")])
    order = []

    async def image(_out):
        order.append("snapshot")
        return "sent"

    async def keyboard(*_args, **_kwargs):
        order.append("ranking")
        return "sent"

    sender = SimpleNamespace(send_group_reply_image=AsyncMock(side_effect=image),
                             send_group_keyboard=AsyncMock(side_effect=keyboard), group_reply_slots=5)
    ranks = ("余额", "累计", "好感", "收藏")
    for current in ranks:
        order.clear()
        await growth_profiles.rank(store, view, sender, current)
        assert order == ["snapshot", "ranking"]
        sent = sender.send_group_keyboard.await_args
        assert "你的本群排名为第 1 位" in sent.args[0]
        expected = [f"/群榜 {name}" for name in ranks if name != current]
        assert [button.data for button in sent.args[1][0]] == expected
        assert all(command in sent.kwargs["fallback_markdown"] for command in expected)


@pytest.mark.asyncio
async def test_rank_keeps_navigation_for_empty_results_and_one_reply_slot(group, monkeypatch):
    store, _, view, _ = group
    monkeypatch.setattr(growth_profiles, "scores", lambda *_: [("other", {"name": "群友"}, 29, "29")])
    sender = SimpleNamespace(send_group_reply_image=AsyncMock(return_value="sent"),
                             send_group_text=AsyncMock(return_value="sent"), group_reply_slots=1)
    await growth_profiles.rank(store, view, sender, "好感")
    text = sender.send_group_text.await_args.args[0]
    assert "群友" in text and "你暂未上榜" in text
    assert all(f"/群榜 {category}" in text for category in ("余额", "累计", "收藏"))
    sender.send_group_reply_image.assert_not_awaited()

    monkeypatch.setattr(growth_profiles, "scores", lambda *_: [])
    await growth_profiles.rank(store, view, sender, "收藏")
    assert "本页暂无上榜记录" in sender.send_group_text.await_args.args[0]
    assert "/群榜 好感" in sender.send_group_text.await_args.args[0]


@pytest.mark.asyncio
async def test_collection_buttons_keep_kind_and_rarity_on_page_turn(group, monkeypatch):
    from agent.growth_commands import collection_command

    store, _, view, actor = group

    def inventory(_store, owner):
        assert owner == actor
        return {f"card{number}": dict(kind="character", rarity=5, name=f"角色{number:02}", count=1)
                for number in range(25)}

    monkeypatch.setattr(collection, "inventory", inventory)
    sender = SimpleNamespace(send_group_keyboard=AsyncMock(return_value="sent"))
    await collection_command(store, view, sender, "/收藏", "角色 1 5")
    filters, links = sender.send_group_keyboard.await_args.args[1]
    assert [button.data for button in filters] == ["/收藏 列表 1 5", "/收藏 羁绊 1 5"]
    assert [(button.label, button.data) for button in links] == [("下一页", "/收藏 角色 2 5"), ("返回主页", "/主页")]

    await collection_command(store, view, sender, "/收藏", "角色 2 5")
    title, (_, links), _ = sender.send_group_keyboard.await_args.args
    assert "2/2" in title and "角色24" in title and "card24" not in title
    assert [(button.label, button.data) for button in links] == [("上一页", "/收藏 角色 1 5"), ("返回主页", "/主页")]


@pytest.mark.asyncio
async def test_collection_snapshot_uses_local_portraits_and_sorted_text_bonds(group, monkeypatch, tmp_path):
    from agent import growth_render
    from agent.growth_commands import collection_command

    store, scope, view, _ = group
    wiki = tmp_path / "wiki"
    (wiki / "icons").mkdir(parents=True)
    monkeypatch.setenv("WIKI_CACHE_DIR", str(wiki))
    monkeypatch.setenv("GAMEDATA_DIR", str(tmp_path / "unused"))
    catalogue = {element: {"id": f"T{n}", "name_cn": f"{element}角色", "element_en": element}
                 for n, element in enumerate(("Nature", "Flame", "Water", "Dark", "Light"))}
    (wiki / "character_details.json").write_text(json.dumps({"data": catalogue}), encoding="utf-8")
    Image.new("RGB", (120, 120), "#32ea75").save(wiki / "icons" / "T4.png")
    digest = "d" * 64
    art_dir = store.root / "growth_art"
    art_dir.mkdir(exist_ok=True)
    Image.new("RGB", (90, 150), "#22bdff").save(art_dir / f"{digest}.png")
    entries = {f"internal-{n}": dict(id=f"T{n}", name=f"{element}角色", kind="character", rarity=5,
                                    count=2, art=digest if n == 2 else "")
               for n, element in enumerate("木火水暗光")}
    entries["internal-rare"] = dict(id="no-local-record", name="高星角色", kind="character", rarity=6, count=1, art="")
    entries["internal-bond"] = dict(id="no-bond-image", name="测试羁绊", kind="bond", rarity=5, count=3, art=digest)
    monkeypatch.setattr(collection, "inventory", lambda *_: entries)
    labels = []
    caption = growth_render.caption

    def track(draw, at, name, *args, **kwargs):
        labels.append(name)
        return caption(draw, at, name, *args, **kwargs)

    monkeypatch.setattr(growth_render, "caption", track)
    sender = SimpleNamespace(send_group_reply_image=AsyncMock(return_value="sent"),
                             send_group_text=AsyncMock(return_value="sent"))
    await collection_command(store, view, sender, "/收藏", "")
    img = sender.send_group_reply_image.await_args.args[0]
    with Image.open(io.BytesIO(img.data)) as snapshot:
        assert snapshot.format == "PNG"
        # The first two five-star rows contain the supplied icon and the archived fallback.
        assert snapshot.getpixel((60, 430)) == (50, 234, 117)
        assert snapshot.getpixel((60, 574)) == (34, 189, 255)
    assert [label for label in labels if label.endswith("角色") and len(label) <= 4] == [
        "高星角色", "光角色", "暗角色", "水角色", "火角色", "木角色",
    ]
    assert "羁绊" in labels and "测试羁绊" in labels and "5 星 · ×3" in labels
    assert all("internal-" not in label for label in labels)
    assert "/主页" in sender.send_group_text.await_args.args[0]

    sender.send_group_reply_image.reset_mock()
    sender.send_group_reply_image.return_value = "failed"
    await collection_command(store, view, sender, "/收藏", "羁绊")
    text = sender.send_group_text.await_args.args[0]
    assert "测试羁绊" in text and "internal-" not in text
    store.configure(scope, features={"image": False})
    sender.send_group_reply_image.reset_mock()
    await collection_command(store, view, sender, "/收藏", "")
    assert "光角色" in sender.send_group_text.await_args.args[0]
    sender.send_group_reply_image.assert_not_awaited()

    store.configure(scope, features={"image": True})
    await collection_command(store, view, sender, "/收藏", "测试羁绊")
    sender.send_group_reply_image.assert_not_awaited()
    assert "internal-" not in sender.send_group_text.await_args.args[0]


def test_collection_disambiguates_by_name_without_showing_ids(group, monkeypatch):
    store, _, _, actor = group
    cards = {"legacy-a": dict(name="同名", kind="character", rarity=5),
             "legacy-b": dict(name="同名", kind="bond", rarity=5)}
    monkeypatch.setattr(collection, "inventory", lambda *_: cards)
    with pytest.raises(ValueError, match="同名#1.*同名#2") as error:
        collection.owned(store, actor, "同名")
    assert "legacy-" not in str(error.value)
    assert collection.owned(store, actor, "同名#2") == ("legacy-b", cards["legacy-b"])
    assert collection.owned(store, actor, "legacy-a") == ("legacy-a", cards["legacy-a"])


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


@pytest.mark.asyncio
async def test_official_group_document_quote_requires_the_selected_message(monkeypatch):
    from unittest.mock import AsyncMock

    from adapters import qq_official

    download = AsyncMock(return_value=("/test/uploads/notes.md", None))
    monkeypatch.setattr(qq_official, "_download_and_save_file", download)
    payload = {
        "id": "reply", "group_openid": "group", "group_id": "group", "content": "读取原文件",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "author": {"id": "reader", "member_openid": "reader", "bot": False, "member_role": "member"},
        "message_type": 103,
        "message_scene": {"source": "group", "ext": ["ref_msg_idx=selected"]},
        "msg_elements": [
            {"msg_idx": "other", "content": "", "attachments": [
                {"content_type": "file", "filename": "other.md", "url": "https://example.invalid/other.md"},
            ]},
            {"msg_idx": "selected", "content": "", "attachments": [
                {"content_type": "file", "filename": "notes.md", "url": "https://example.invalid/notes.md"},
            ]},
        ],
    }
    bot = SimpleNamespace(self_id="bot")
    model = qq_official._MentionGroupEventWithCards
    reply = qq_official.build_view(bot, model.model_validate(payload))
    attachments = await reply.load_attachments()
    assert [(att.name, att.quoted) for att in attachments] == [("notes.md", True)]
    download.assert_awaited_once_with("https://example.invalid/notes.md", "notes.md", bot=None)

    download.reset_mock()
    payload["message_scene"]["ext"] = ["ref_msg_idx=missing"]
    reply = qq_official.build_view(bot, model.model_validate(payload))
    assert not await reply.load_attachments()
    download.assert_not_awaited()


@pytest.mark.asyncio
async def test_checkin_receipt_survives_send_failure_and_scope_isolation(group, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent import growth_commands, growth_receipts, group_runtime

    store, scope, view, actor = group
    monkeypatch.setattr(growth_profiles, "schedule", lambda *_: None)
    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="failed"))
    await growth_commands.dispatch(view, sender, store, "/群签到", "")
    first = growth_receipts.query(store, scope, actor, "群签到")[0]
    assert first["操作"] == "群签到"
    assert growth_receipts.query(store, scope, actor, "签到")[0] == first
    assert first["业务状态"] == "已完成"
    assert first["业务摘要"] == {"本次获得群币": 10, "本次好感经验": 5}
    assert first["回执投递"] == "发送失败或被丢弃"
    ref = first["回执引用"]
    assert not growth_receipts.query(store, scope, identity_for(replace(view, user_id="another")), ref=ref)
    assert not growth_receipts.query(store, scope_for(replace(view, group_id="another")), actor, ref=ref)

    monkeypatch.setattr(group_runtime, "get_store", lambda: store)
    run = SimpleNamespace(growth_view=view, autonomous=False, valid=lambda: True)
    absent_context = growth_receipts.lookup_tool("签到")
    assert "原群" in absent_context
    context = group_runtime.current_group_run.set(run)
    try:
        assert json.loads(growth_receipts.lookup_tool("签到", ref))[0] == {
            **first, "业务摘要": {"本次获得群币": 10}}
        with store.db() as db:
            growth.update_visibility(db, scope, actor, {"wallet": False, "exp": True})
        assert json.loads(growth_receipts.lookup_tool("签到", ref))[0] == {
            **first, "业务摘要": {"本次好感经验": 5}}
        assert growth_receipts.query(store, scope, actor, "签到", ref)[0] == first
        assert growth.profile(store, scope, actor)["balance"] == 10
        run.autonomous = True
        assert "原群" in growth_receipts.lookup_tool("签到", ref)
    finally:
        group_runtime.current_group_run.reset(context)

    sender.send_group_text.return_value = "sent"
    await growth_commands.dispatch(replace(view, message_id="repeat"), sender, store, "/群签到", "")
    assert growth_receipts.query(store, scope, actor, "签到")[0]["业务状态"] == "今日已领取"


@pytest.mark.asyncio
async def test_draw_receipt_separates_preview_and_committed_order(group, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent import growth_commands, growth_receipts

    store, scope, view, actor = group
    store.configure(scope, features={"wallet": True, "gacha": True, "image": False})
    growth.reward(store, view, "checkin", when=WHEN)
    card = dict(id="private_card", name="角色", kind="character", rarity=5, art="a" * 64)
    banner = growth_gacha.Snapshot("常规招募", "", "test", 1., (card,), (1.,))
    monkeypatch.setattr(growth_gacha, "snapshot", lambda *_: banner)
    monkeypatch.setattr(growth_profiles, "schedule", lambda *_: None)
    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="sent"))
    await growth_commands.recruit(view, sender, store, "常规招募", "", 1, confirm=True)
    preview = growth_receipts.query(store, scope, actor, "抽卡")[0]
    assert preview["业务状态"] == "等待本人确认"
    assert preview["业务摘要"]["已扣群币"] == 0
    assert preview["回执投递"] == "QQ 接口已确认发送"
    token = sender.send_group_text.call_args.args[0].split("/确认抽卡 ")[-1].strip()
    assert token and token not in json.dumps(preview, ensure_ascii=False)
    stale = growth_receipts.get_handle(store, scope, actor, "draw", "offer:" + token)

    sender.send_group_text.return_value = "failed"
    await growth_commands.recruit(replace(view, message_id="confirm"), sender, store, "", "", 0, token=token)
    growth_receipts.delivered(store, stale, "sent")
    result = growth_receipts.query(store, scope, actor, "抽卡", preview["回执引用"])[0]
    assert result["业务状态"] == "已完成"
    assert result["业务摘要"]["已扣群币"] == 1
    assert result["回执投递"] == "发送失败或被丢弃"
    assert growth.profile(store, scope, actor)["balance"] == 9
    assert len(growth.history(store, scope, actor)) == 1

    sender.send_group_text.return_value = "sent"
    await growth_commands.recruit(replace(view, message_id="retry"), sender, store, "", "", 0, token=token)
    assert growth_receipts.query(store, scope, actor, "抽卡")[0]["回执投递"] == "QQ 接口已确认发送"
    assert len(growth.history(store, scope, actor)) == 1


@pytest.mark.asyncio
async def test_publish_receipt_and_quota_purchase_record_unknown_and_confirmed_delivery(group, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent import growth_commands, growth_receipts

    store, scope, view, actor = group
    monkeypatch.setattr(growth_profiles, "schedule", lambda *_: None)
    monkeypatch.setattr(growth_media.media_gen, "is_image_available", lambda: True)
    monkeypatch.setenv("GROWTH_IMAGE_PRICE", "35")
    growth.reward(store, view, "checkin", when=WHEN)
    with store.db() as db:
        growth._wallet(db, scope, actor, "test-funding", "test", 40, WHEN)
    _, _, token = growth_profiles._edit_layout(store, view, "徽章 1 初次报到")
    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="uncertain"))
    await growth_commands.dispatch(replace(view, message_id="publish"), sender, store, "/发布主页", token)
    row = growth_receipts.query(store, scope, actor, "发布主页")[0]
    assert row["业务状态"] == "已完成" and row["回执投递"] == "送达情况未确认"
    assert row["业务摘要"]["主页布局"] == "已发布"
    assert token not in json.dumps(row, ensure_ascii=False)
    assert growth.profile(store, scope, actor)["badges_layout"][0] == "checkin"

    sender.send_group_text.return_value = "sent"
    purchase = replace(view, message_id="buy")
    await growth_media.dispatch(purchase, sender, store, "/兑换生图", "")
    with store.db() as db:
        quote = db.execute("SELECT id FROM growth_quota_offers").fetchone()[0]
    await growth_media.dispatch(purchase, sender, store, "/兑换生图", "确认 " + quote)
    await growth_media.dispatch(purchase, sender, store, "/兑换生图", "确认 " + quote)
    row = growth_receipts.query(store, scope, actor, "兑换配额")[0]
    assert row["业务状态"] == "已完成"
    assert row["业务摘要"] == {"已扣群币": 35, "追加生图配额": 1}
    assert row["回执投递"] == "QQ 接口已确认发送"
    assert growth.profile(store, scope, actor)["balance"] == 15


@pytest.mark.asyncio
@pytest.mark.parametrize("final_state", ["ready", "failed"])
async def test_image_receipt_reports_final_phase_independent_of_late_queue_notice(group, monkeypatch, final_state):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent import growth_receipts

    store, scope, view, actor = group
    monkeypatch.setattr(growth_media.media_gen, "is_image_available", lambda: True)
    with store.db() as db:
        growth_media._add_quota(db, scope, actor)
        db.execute("INSERT INTO growth_media_offers (id,scope,actor,item,slot,prompt,expires) VALUES (?,?,?,?,?,?,?)",
                   ("secret-confirmation-token", scope, actor, "", 0, "private prompt", 4102444800))
    offer = growth_media._offer_for(store, scope, actor, "secret-confirmation-token")
    job, _ = growth_media._reserve(store, scope, actor, offer, actor)
    running = growth_receipts.get_handle(store, scope, actor, "image", job["id"])
    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="sent"),
                             send_group_reply_image=AsyncMock(return_value="failed"))
    pending = growth_receipts.query(store, scope, actor, "生图")[0]
    assert pending["业务状态"] == "处理中"
    await growth_media._deliver(store, sender, job)
    growth_media._finish(store, job["id"], final_state == "ready")
    growth_receipts.delivered(store, running, "sent")
    current = growth_receipts.query(store, scope, actor, "生图")[0]
    assert current["回执引用"] == pending["回执引用"]
    assert current["回执投递"] == "尚未确认发送"
    assert current["业务状态"] == ("已完成" if final_state == "ready" else "执行失败")
    assert "secret-confirmation-token" not in json.dumps(current, ensure_ascii=False)
    assert "private prompt" not in json.dumps(current, ensure_ascii=False)
    await growth_media._deliver(store, sender, job)
    final = growth_receipts.query(store, scope, actor, "生图")[0]
    assert final["回执投递"] == "QQ 接口已确认发送"
    if final_state == "ready":
        assert final["图片投递"] == "发送失败或被丢弃"
    else:
        assert "返还" in final["业务摘要"]["生图配额"]


@pytest.mark.asyncio
async def test_rejected_receipt_keeps_raw_confirmation_out_of_summary(group):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent import growth_receipts
    from agent.group_reply import GroupReply

    store, scope, view, actor = group
    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="sent"))
    text = "确认码 opaque-secret or other private material"
    await growth_receipts.reject(store, view, "draw", GroupReply("未执行"), sender, ValueError(text))
    result = growth_receipts.query(store, scope, actor, "抽卡")[0]
    assert result["业务状态"] == "未执行"
    assert text not in json.dumps(result, ensure_ascii=False)



def test_growth_policy_schedules_rewards_and_requotes_dynamic_prices(group, monkeypatch):
    from datetime import timedelta

    from agent import growth_policy

    store, scope, view, actor = group
    monkeypatch.setattr(growth_media.media_gen, "is_image_available", lambda: True)
    defaults = growth_policy.defaults()
    old_quote, old_price, _ = growth_media._quota_offer(store, scope, actor)
    card = dict(id="demo", name="示例", kind="character", rarity=5, art="a" * 64)
    banner = growth_gacha.Snapshot("常规招募", "", "fixture", 1.0, (card,), (1.0,))
    old_draw, cost, _ = growth.offer(store, scope, actor, banner, 1)
    prices = {"image": old_price + 5, "draw": {**defaults["prices"]["draw"], "常规招募": 4}}
    rewards = {"checkin": 15, "first": 6, "milestones": [[2, 4]]}
    version = store.group(scope)["config_revision"]
    effective = growth_policy.set_group(store, scope, {"rewards": rewards, "prices": prices}, version, when=WHEN)
    assert effective["daily_reward_max"] == 33
    assert effective["scheduled"] == {"day": str(growth_policy.day_at(WHEN) + timedelta(days=1)), "rewards": rewards}
    assert effective["prices"] == prices
    assert growth.reward(store, view, "checkin", when=WHEN)["coins"] == 10
    with store.db() as db:
        growth._wallet(db, scope, actor, "test-funding", "test", 100, WHEN)
    with pytest.raises(growth_media.QuotaPriceChanged):
        growth_media._charge(store, scope, actor, old_quote)
    with pytest.raises(growth.DrawQuoteRequired):
        growth.draw(store, scope, actor, "old", banner, 1, expected=growth.confirm_offer(store, scope, actor, old_draw))
    assert growth.profile(store, scope, actor)["balance"] == 110
    assert cost == 1

    fresh_quote, price, _ = growth_media._quota_offer(store, scope, actor)
    assert growth_media._charge(store, scope, actor, fresh_quote) == 1
    assert growth_media._charge(store, scope, actor, fresh_quote) == 1
    fresh_draw, draw_price, _ = growth.offer(store, scope, actor, banner, 1)
    assert growth.draw(store, scope, actor, "fresh", banner, 1,
                       expected=growth.confirm_offer(store, scope, actor, fresh_draw))["cost"] == draw_price == 4
    assert growth.profile(store, scope, actor)["balance"] == 110 - price - 4

    tomorrow = WHEN + 86400
    assert growth.reward(store, replace(view, message_id="next-checkin"), "checkin", when=tomorrow)["coins"] == 15
    for i, expected in enumerate((6, 4, 0)):
        assert growth.reward(store, replace(view, message_id=f"interaction-{i}"), "interaction", when=tomorrow)["coins"] == expected
    current = growth_policy.group_snapshot(store, scope, when=tomorrow)
    assert current["daily_reward_max"] == 25 and current["scheduled"] is None


def test_growth_capacity_respects_group_and_updated_member_limits(group, monkeypatch):
    from agent import growth_policy
    from agent.group_state import Conflict

    store, scope, view, actor = group
    other = identity_for(replace(view, user_id="another"))
    monkeypatch.setattr(growth_media.media_gen, "is_image_available", lambda: True)
    global_policy = growth_policy.set_global(store, {"account_daily": 3, "concurrency": 4}, 0)
    assert global_policy["values"]["account_daily"] == 3
    with pytest.raises(Conflict):
        growth_policy.set_global(store, {"account_daily": 9, "concurrency": 4}, 0)
    with store.db() as db:
        growth_media._add_quota(db, scope, actor)
        growth_media._add_quota(db, scope, actor)
        growth_media._add_quota(db, scope, other)
        for token, owner in (("first", actor), ("again", actor), ("second", other)):
            db.execute("INSERT INTO growth_media_offers(id,scope,actor,item,slot,prompt,expires,reference) VALUES (?,?,?,?,?,?,?,?)",
                       (token, scope, owner, "", 0, "示例", 4102444800, ""))
    rev = store.group(scope)["config_revision"]
    policy = growth_policy.set_group(store, scope, {"limits": {"member_daily": 2, "group_daily": 1}}, rev)
    first = growth_media._offer_for(store, scope, actor, "first")
    assert growth_media._reserve(store, scope, actor, first, actor)[1]
    second = growth_media._offer_for(store, scope, other, "second")
    with pytest.raises(ValueError, match="本群的生图上限"):
        growth_media._reserve(store, scope, other, second, other)
    growth_policy.set_group(store, scope, {"limits": {"member_daily": 1, "group_daily": 5}}, policy["revision"])
    again = growth_media._offer_for(store, scope, actor, "again")
    with pytest.raises(ValueError, match="本群成员的生图上限"):
        growth_media._reserve(store, scope, actor, again, actor)
    assert growth_media._capacity(store, scope, actor, actor) == (1, 0)
    growth_media._finish(store, "first", False)
    assert growth_media._capacity(store, scope, actor, actor) == (2, 1)
    assert growth_media._reserve(store, scope, other, second, other)[1]


@pytest.mark.asyncio
async def test_custom_reference_is_scoped_recoverable_and_deleted_after_generation(group, monkeypatch):
    import asyncio
    from pathlib import Path

    from agent import growth_reference, growth_receipts
    from agent.context import _current_user_workspace
    from agent.inbound import Attachment

    store, scope, view, actor = group
    monkeypatch.setattr(growth_media.media_gen, "is_image_available", lambda: True)
    monkeypatch.setattr(growth_media, "_expand", AsyncMock(side_effect=lambda text, **_: text))
    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="sent"),
                             send_group_reply_image=AsyncMock(return_value="sent"))
    provider_called = asyncio.Event()

    async def resolver(_):
        directory = Path(_current_user_workspace.get()) / "uploads"
        directory.mkdir()
        source = directory / "reference.webp"
        Image.new("RGB", (320, 480), "green").save(source)
        return [Attachment("image", str(source), quoted=True, explicit_quote=True)]

    async def provider(prompt, **kwargs):
        reference = Path(kwargs["reference_image_path"])
        with Image.open(reference) as opened:
            assert opened.size == (320, 480)
        assert kwargs["require_reference"] and "雨夜" in prompt
        scene, constraints = prompt.split("\n", maxsplit=1)
        assert scene == "雨夜，用暖色灯光"
        assert "重绘人物姿态、手势" in constraints and "沿用参考图的绘制媒介" in constraints
        assert "除非用户明确要求换画风" in constraints
        assert kwargs["size"] == "1536*864"
        Image.new("RGB", (320, 480), "red").save(kwargs["out_path"])
        provider_called.set()
        return kwargs["out_path"]

    monkeypatch.setattr(growth_media.media_gen, "generate_image", provider)
    assert growth_reference.natural_request("帮我画一张雨夜的书店")
    assert growth_reference.natural_request("把这张图改成雨夜")
    assert not growth_reference.natural_request("帮我找一张书店图片")
    assert not growth_reference.natural_request("如何使用生图")
    for text in ("我的生图完成了吗", "生图失败了怎么办", "怎么画图表", "教我画一张猫的素描",
                 "画图软件怎么用", "怎么上传表情包", "怎么查生图配额", "你能帮我画一张猫吗？"):
        assert not growth_reference.is_image_help(text)
    assert growth_reference.natural_request("可以帮我画一张猫吗？")
    for text in ("画图怎么用？", "生图完成了吗？", "生图必须从群主页进入吗？", "生图失败怎么办", "画图多少钱？"):
        assert not growth_reference.natural_request(text)
    with store.db() as db:
        growth_media._add_quota(db, scope, actor)

    request = replace(view, platform="onebot", reply_message_id="original-picture",
                      resolver=SimpleNamespace(resolve=resolver))
    await growth_media.dispatch(request, sender, store, "/生图", "尺寸=1:1 雨夜书店")
    card = sender.send_group_text.await_args.args[0]
    assert "引用原图" in card and "已兑换 1 次" in card and "1024 × 1024" in card
    assert not request.attachments_loaded
    with store.db() as db:
        offer = dict(db.execute("SELECT * FROM growth_media_offers").fetchone())
    reference = growth_reference.path_for(store, offer["reference"])
    assert reference.exists() and not provider_called.is_set()
    assert growth_media._capacity(store, scope, actor, store.resolve(actor)["canonical"])[0] == 1

    with pytest.raises(ValueError, match="不属于"):
        await growth_media.dispatch(replace(view, user_id="other"), sender, store, "/确认生图", offer["id"])
    assert offer["size"] == "1024*1024" and offer["prompt"] == "雨夜书店"
    with pytest.raises(ValueError, match="生图范围"):
        await growth_media.dispatch(view, sender, store, "/生图尺寸", offer["id"] + " 4096x4096")
    await growth_media.dispatch(view, sender, store, "/生图尺寸", offer["id"] + " 16:9")
    with store.db() as db:
        resized = dict(db.execute("SELECT * FROM growth_media_offers").fetchone())
    assert resized["reference"] == offer["reference"] and resized["prompt"] == offer["prompt"]
    with pytest.raises(ValueError, match="过期"):
        await growth_media.dispatch(view, sender, store, "/确认生图", offer["id"])
    await growth_media.dispatch(view, sender, store, "/立绘改词", resized["id"] + " 雨夜，用暖色灯光")
    with store.db() as db:
        updated = dict(db.execute("SELECT * FROM growth_media_offers").fetchone())
    assert updated["id"] != resized["id"] and updated["reference"] == offer["reference"]
    assert updated["size"] == "1536*864"
    await growth_media.dispatch(view, sender, store, "/确认生图", updated["id"])
    await asyncio.gather(*list(growth_media._tasks))
    assert provider_called.is_set()
    assert not reference.exists()
    job = growth_media._job_for(store, scope, actor, updated["id"])
    assert job["state"] == "ready" and job["size"] == "1536*864"
    assert growth_receipts.query(store, scope, actor, "生图")[0]["业务状态"] == "已完成"

    unrelated = replace(view, message_id="missing-image")
    with pytest.raises(ValueError, match="参考图"):
        await growth_media.dispatch(unrelated, sender, store, "/生图", "把这张图改成雨夜")
    request = replace(request, message_id="cancelled", attachments=[], attachments_loaded=False)
    await growth_media.dispatch(request, sender, store, "/生图", "把这张图改成雨夜")
    with store.db() as db:
        waiting = dict(db.execute("SELECT * FROM growth_media_offers WHERE id<>?", (updated["id"],)).fetchone())
    await growth_media.dispatch(view, sender, store, "/取消生图", waiting["id"])
    assert not growth_reference.path_for(store, waiting["reference"]).exists()
    assert growth_receipts.query(store, scope, actor, "生图")[0]["业务状态"] == "已取消"



@pytest.mark.asyncio
@pytest.mark.parametrize("model,expected_mode", [("wan2.7-image-pro", "RGB"), ("qwen-image-3.0-pro", "RGBA")])
async def test_provider_request_carries_reference_and_selected_size(tmp_path, monkeypatch, model, expected_mode):
    import base64
    import io
    import httpx

    from lib import media_gen

    path = tmp_path / "reference.png"
    with Image.new("RGBA", (300, 400), (255, 0, 0, 0)) as reference:
        reference.putpixel((120, 100), (0, 255, 0, 255))
        reference.save(path)
    session = AsyncMock()
    post = session.__aenter__.return_value.post
    post.return_value = httpx.Response(200, json={"output": {"choices": [
        {"message": {"content": [{"image": "https://test.invalid/img.png"}]}}]}})
    monkeypatch.setattr(media_gen.httpx, "AsyncClient", lambda: session)
    monkeypatch.setattr(media_gen, "_record_usage", lambda *args: None)
    monkeypatch.setattr(media_gen, "_atomic_download", AsyncMock(return_value=True))
    out = str(tmp_path / "out.png")
    generated = await media_gen.generate_image(
        "雨夜书店", out_path=out, reference_image_path=str(path), require_reference=True,
        size="1536*864", negative_prompt="水印",
        section_override={"model": model, "api_base": "https://test.invalid/image", "api_key": "mock"},
    )
    assert generated == out
    request = post.await_args.kwargs["json"]
    assert request["parameters"]["size"] == "1536*864"
    assert ("negative_prompt" in request["parameters"]) == (expected_mode == "RGBA")
    block = request["input"]["messages"][0]["content"][0]["image"]
    prefix, _, encoded = block.partition(",")
    assert prefix == "data:image/png;base64"
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as sent:
        assert sent.mode == expected_mode and sent.size == (300, 400)
        assert sent.getpixel((120, 100))[:3] == (0, 255, 0)
        if expected_mode == "RGB":
            assert sent.getpixel((0, 0)) == (242, 242, 242)
        else:
            assert sent.getpixel((0, 0))[3] == 0


def test_group_image_size_options():
    from agent import growth_image_sizes as dims

    assert dims.extract_size("雨夜书店 尺寸=16:9") == ("雨夜书店", "1536*864")
    assert dims.extract_size("比例：1：1 竖幅人物") == ("竖幅人物", "1024*1024")
    assert dims.extract_size("尺寸=1536×1024 夜景") == ("夜景", "1536*1024")
    assert dims.extract_size("尺寸=自动 夜景") == ("夜景", "")
    assert dims.extract_size("雨夜书店") == ("雨夜书店", dims.DEFAULT_SIZE)
    with pytest.raises(ValueError, match="一个"):
        dims.extract_size("尺寸=1:1 夜景 尺寸=9:16")
    with pytest.raises(ValueError, match="尺寸"):
        dims.extract_size("夜景 尺寸=方形")



@pytest.mark.asyncio
async def test_reference_prompt_uses_vision_to_describe_visible_style(tmp_path, monkeypatch):
    from lib import model_router

    reference = tmp_path / "illustration.png"
    with Image.new("RGB", (320, 480), "blue") as image:
        image.save(reference)
    vision = SimpleNamespace(supports_vision=True, chat_completion=AsyncMock(
        return_value="背景换成雨夜店窗，窗内暖光在玻璃上形成倒影。沿用原图的干净墨线和平涂色块。"))
    flash = SimpleNamespace(supports_vision=False, chat_completion=AsyncMock(return_value="清晨橱窗。"))
    router = SimpleNamespace(_reasoning_client=vision, _multimodal_client=None, flash_client=flash, reasoning_client=vision)
    monkeypatch.setattr(model_router, "ModelRouter", lambda: router)

    expanded = await growth_media._expand("把背景换成雨夜，35mm视角", reference=reference, standalone=True)
    request = vision.chat_completion.await_args.kwargs
    user_text, part = request["message"]
    assert user_text == {"type": "text", "text": "把背景换成雨夜，35mm视角"}
    assert part["type"] == "image_url" and part["image_url"]["url"].startswith("data:image/png;base64,")
    system = request["history"][0]["content"]
    assert "观察参考图" in system and "绘制媒介、线条、上色" in system
    assert "把新场景和所需改动放在提示词开头" in system and "把保留的角色特征和画风放在场景描述之后" in system
    assert "焦段、机位和景深对应的构图" in system and "除非用户明确要求换画风" in system
    assert expanded == "背景换成雨夜店窗，窗内暖光在玻璃上形成倒影。沿用原图的干净墨线和平涂色块。"
    flash.chat_completion.assert_not_called()

    assert await growth_media._expand("清晨的书店", standalone=True) == "清晨橱窗。"
    assert flash.chat_completion.await_args.kwargs["message"] == "清晨的书店"
    assert "参考图" not in flash.chat_completion.await_args.kwargs["history"][0]["content"]

    # Configured vision can fail while the reference remains available for generation.
    vision.chat_completion.return_value = "响应超时"
    fallback = await growth_media._expand("雨夜书店", reference=reference, standalone=True)
    assert fallback.startswith("雨夜书店") and "沿用参考图画风" in fallback
    assert "墨线" not in fallback

    vision.supports_vision = False
    await growth_media._expand("雨夜书店", reference=reference, standalone=True)
    request = flash.chat_completion.await_args.kwargs
    assert request["message"] == "雨夜书店"
    assert "具体特征只采用用户已给出的信息" in request["history"][0]["content"]
