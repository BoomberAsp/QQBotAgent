"""Offline profile editor coverage across QQ identity, HTTP and review."""

import io
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from public_profile import create_app
from agent import group_growth as growth, growth_collection as collection, growth_gacha
from agent import growth_profiles as profiles, growth_receipts as receipts, profile_editor as editor
from agent.group_state import GroupStore, identity_for, scope_for
from agent.inbound import InboundMessage


ORIGIN = "http://127.0.0.1:8094"
WRITE = {"Origin": ORIGIN}


def png(color):
    with Image.new("RGBA", (80, 120), color) as image, io.BytesIO() as storage:
        image.save(storage, format="PNG")
        return storage.getvalue()


@pytest.fixture
def group(tmp_path, monkeypatch):
    monkeypatch.setenv("USER_DATA_ROOT", str(tmp_path / "users"))
    monkeypatch.setenv("PROFILE_EDITOR_URL", ORIGIN)
    store = GroupStore(tmp_path / "groups")
    view = InboundMessage("actor", is_group=True, group_id="test-group", self_id="bot", platform="qq_official",
                          mentioned=True, explicit_mention=True, sender_name="小林", message_id="seed")
    scope = scope_for(view)
    store.configure(scope, features={"wallet": True, "gacha": True})
    owner = store.identity(view)["canonical"]
    growth.reward(store, view, "checkin")
    card = dict(id="sample", name="样例角色", kind="character", rarity=5, art="a" * 64)
    growth.draw(store, scope, identity_for(view), "seed", growth_gacha.Snapshot("常规招募", "", "v", 1, (card,), (1,)), 1)
    original = store.root / "growth_art" / f"{card['art']}.png"
    original.parent.mkdir()
    original.write_bytes(png("blue"))
    return store, view, owner, collection.item_key(card), card


def open_pair(client, store, view):
    link = editor.issue_link(store, view, ORIGIN).partition("request=")[2]
    response = client.post("/api/pair", json={"request": link}, headers=WRITE)
    assert response.status_code == 200
    return link, response.json()["code"]


@pytest.mark.asyncio
async def test_group_dispatch_issues_link_and_confirms_browser(group):
    from agent.group_commands import dispatch

    store, view, *_ = group
    sender = SimpleNamespace(send_group_text=AsyncMock(return_value="sent"))
    assert await dispatch(replace(view, text="/主页编辑"), sender, "regular", store)
    body = sender.send_group_text.await_args.args[0]
    link = next(line.partition("request=")[2] for line in body.splitlines() if line.startswith(ORIGIN))
    with TestClient(create_app(origin=ORIGIN, store=store), base_url=ORIGIN) as client:
        code = client.post("/api/pair", headers=WRITE, json={"request": link}).json()["code"]
        assert await dispatch(replace(view, text=f"/主页授权 {code}"), sender, "regular", store)
        assert "网页已授权" in sender.send_group_text.await_args.args[0]
        assert client.get("/api/session").json() == {"state": "ready"}


def test_link_requires_original_group_member_and_bound_browser(group):
    store, view, *_ = group
    app = create_app(origin=ORIGIN, store=store)
    with TestClient(app, base_url=ORIGIN) as browser, TestClient(app, base_url=ORIGIN) as stranger:
        link, code = open_pair(browser, store, view)
        assert browser.get("/api/editor").status_code == 401
        assert stranger.post("/api/pair", json={"request": link}).status_code == 403
        copied = stranger.post("/api/pair", json={"request": link}, headers=WRITE).json()["code"]
        with pytest.raises(ValueError, match="不属于"):
            editor.confirm_pair(store, replace(view, user_id="other"), code)
        with pytest.raises(ValueError, match="不属于"):
            editor.confirm_pair(store, replace(view, group_id="another-group"), code)
        editor.confirm_pair(store, view, code)
        assert browser.get("/api/session").json() == {"state": "ready"}
        assert browser.get("/api/editor").json()["name"] == "小林"
        assert stranger.get("/api/editor").status_code == 401
        with pytest.raises(ValueError, match="已用"):
            editor.confirm_pair(store, view, copied)
        store.unlink(identity_for(view))
        assert browser.get("/api/editor").status_code == 401


def test_reviewed_upload_only_applies_on_publish_and_can_be_revoked(group):
    store, view, owner, key, card = group
    scope, actor = scope_for(view), identity_for(view)
    with TestClient(create_app(origin=ORIGIN, store=store), base_url=ORIGIN) as client:
        _, code = open_pair(client, store, view)
        editor.confirm_pair(store, view, code)
        assert client.post(f"/api/uploads/{key}", headers=WRITE, content=b"not an image").status_code == 400
        assert client.post(f"/api/uploads/{key}", headers=WRITE,
                           content=b"x" * (editor.UPLOAD_LIMIT + 1)).status_code == 413
        image = png((239, 50, 32, 128))
        response = client.post(f"/api/uploads/{key}", headers=WRITE, content=image)
        assert response.status_code == 200, response.text
        upload = response.json()["id"]
        assert response.json()["state"] == "pending"
        assert client.post(f"/api/uploads/{key}", headers=WRITE, content=image).json()["id"] == upload
        state = client.get("/api/editor").json()
        layout = {"badges": ["checkin"] + [None] * 8,
                  "portrait": {"key": key, "slot": 1, "fit": "裁切", "focus": [.5, .3], "upload": upload}}
        body = {"layout_version": state["layout_version"], "prior": None, "layout": layout}
        assert client.put("/api/draft", headers=WRITE, json=body).status_code == 400
        assert collection.image_for(store, owner, key, card, 1) is None

        queue = editor.list_uploads(store, scope)
        assert queue[0]["id"] == upload
        assert editor.upload_preview(store, scope, upload).startswith(b"\x89PNG")
        assert editor.review_upload(store, scope, upload, "approve", "")["state"] == "approved"
        assert growth.profile(store, scope, actor)["art_layout"] == []
        response = client.put("/api/draft", headers=WRITE, json=body)
        assert response.status_code == 200, response.text
        token = response.json()["token"]
        assert client.get("/api/preview").status_code == 200
        assert collection.image_for(store, owner, key, card, 1) is None

        published = client.post("/api/publish", headers=WRITE, json={"token": token})
        assert published.status_code == 200, published.text
        assert client.post("/api/publish", headers=WRITE, json={"token": token}).status_code == 200
        info = growth.profile(store, scope, actor)
        assert info["badges_layout"][0] == "checkin" and info["art_layout"][0]["slot"] == 1
        assert info["layout_version"] == 1
        assert receipts.get_handle(store, scope, actor, "profile", token)
        with Image.open(collection.image_for(store, owner, key, card, 1)) as saved:
            assert saved.getpixel((10, 10)) == (239, 50, 32, 128)
        editor.review_upload(store, scope, upload, "revoke", "需要重新审核")
        assert client.get(f"/api/uploads/{upload}/image").status_code == 404
        assert client.get(f"/api/items/{key}/image/1").status_code == 404
        assert growth.profile(store, scope, actor)["profile_cache_min"] > info["profile_version"]


def test_custom_portrait_can_be_reviewed_and_published_without_collection(group):
    store, view, owner, _, _ = group
    scope, actor = scope_for(view), identity_for(view)
    with store.db() as db:
        db.execute("DELETE FROM growth_draws WHERE scope=? AND actor=?", (scope, actor))
    with TestClient(create_app(origin=ORIGIN, store=store), base_url=ORIGIN) as client:
        _, code = open_pair(client, store, view)
        editor.confirm_pair(store, view, code)
        state = client.get("/api/editor").json()
        assert state["cards"] == []
        response = client.post("/api/uploads/profile", headers=WRITE, content=png((16, 80, 147, 255)))
        assert response.status_code == 200, response.text
        upload = response.json()["id"]
        assert response.json()["state"] == "pending"
        portrait = {"upload": upload, "fit": "裁切", "focus": [.5, .5]}
        body = {"layout_version": state["layout_version"], "prior": None,
                "layout": {"badges": [None] * 9, "portrait": portrait}}
        assert client.put("/api/draft", headers=WRITE, json=body).status_code == 400
        assert growth.profile(store, scope, actor)["art_layout"] == []

        editor.review_upload(store, scope, upload, "approve", "")
        draft = client.put("/api/draft", headers=WRITE, json=body)
        assert draft.status_code == 200, draft.text
        assert client.get("/api/preview").status_code == 200
        assert client.post("/api/publish", headers=WRITE, json={"token": draft.json()["token"]}).status_code == 200
        info = growth.profile(store, scope, actor)
        assert info["art_layout"] == [portrait]
        assert collection.inventory(store, owner) == {}
        assert profiles._picture(store, owner, [portrait], scope=scope, actor=actor)[0].is_file()
        assert profiles._picture(store, owner, [portrait], scope="other", actor=actor) is None

        editor.review_upload(store, scope, upload, "revoke", "测试下架")
        assert client.get(f"/api/uploads/{upload}/image").status_code == 404
        final = growth.profile(store, scope, actor)
        assert final["art_layout"] == [None]
        assert final["layout_version"] > info["layout_version"]
        assert final["profile_cache_min"] > info["profile_version"]


def test_admin_http_review_uses_admin_session_and_group_scope(group, monkeypatch):
    from agent.group_service import GroupService
    from webui import group_admin, main

    store, view, _, key, _ = group
    scope = scope_for(view)
    groups = GroupService(store)
    monkeypatch.setattr(group_admin, "service", lambda: groups)
    monkeypatch.setattr(main.auth, "require_setup", lambda: False)
    monkeypatch.setattr(main.auth, "is_authenticated", lambda request: request.headers.get("x-test-admin") == "yes")
    monkeypatch.setattr(main.audit, "log_action", lambda *args, **kwargs: None)
    with TestClient(create_app(origin=ORIGIN, store=store), base_url=ORIGIN) as client:
        _, code = open_pair(client, store, view)
        editor.confirm_pair(store, view, code)
        response = client.post(f"/api/uploads/{key}", headers=WRITE, content=png("red"))
        ident = response.json()["id"]
        assert client.get(f"/api/groups/{groups.gid(scope)}/profile-uploads").status_code == 404

    client = TestClient(main.app)  # The watchdog lifespan is not needed for HTTP authorization.
    base = f"/api/groups/{groups.gid(scope)}/profile-uploads"
    review = f"{base}/{ident}/review"
    admin = {"X-Test-Admin": "yes", "X-Admin-Write": "1"}
    assert client.get(base).status_code == 401
    assert client.get("/api/groups/profile-uploads").status_code == 401
    assert "主页立绘审核" in client.get("/profile-reviews", headers=admin).text
    queue = client.get("/api/groups/profile-uploads", headers=admin).json()
    assert queue["items"][0]["id"] == ident
    assert queue["items"][0]["group"]["gid"] == groups.gid(scope)
    assert client.get("/api/groups/profile-uploads", headers=admin, params={"gid": "unknown"}).status_code == 404
    assert client.post(review, json={"action": "approve"}, headers={"X-Admin-Write": "1"}).status_code == 401
    assert client.get(base, headers=admin).json()[0]["state"] == "pending"
    assert client.get(f"{base}/{ident}/preview", headers=admin).headers["content-type"] == "image/png"
    assert client.post(review, json={"action": "approve"}, headers={**admin, "Origin": ORIGIN}).status_code == 403
    assert client.post(review, json={"action": "approve"}, headers=admin).json()["state"] == "approved"
    assert not client.get("/api/groups/profile-uploads", headers=admin).json()["items"]
    all_records = client.get("/api/groups/profile-uploads", headers=admin, params={"status": "all"}).json()["items"]
    assert all_records[0]["state"] == "approved"


def test_qq_publish_wins_over_stale_web_draft_but_coin_updates_do_not(group):
    store, view, *_ = group
    scope, actor = scope_for(view), identity_for(view)
    with TestClient(create_app(origin=ORIGIN, store=store), base_url=ORIGIN) as client:
        _, code = open_pair(client, store, view)
        editor.confirm_pair(store, view, code)
        body = {"layout_version": 0, "prior": None, "layout": {"badges": [None] * 9, "portrait": None}}
        assert client.put("/api/draft", json=body, headers={"Origin": "https://webui.oneweblog.cn"}).status_code == 403
        draft = client.put("/api/draft", json=body, headers=WRITE).json()
        with store.db() as db:
            growth._wallet(db, scope, actor, "test-coins", "test", 4, 1800000000)
        assert client.post("/api/publish", json={"token": draft["token"]}, headers=WRITE).status_code == 200

        body["layout_version"] = 1
        stale = client.put("/api/draft", json=body, headers=WRITE).json()
        _, _, qq_token = profiles._edit_layout(store, view, "徽章 2 初次报到")
        with store.db() as db:
            # Exercise the shared transaction used by the QQ command without starting an event loop in this test.
            pending = db.execute("SELECT * FROM growth_edits WHERE token=?", (qq_token,)).fetchone()
            profiles.commit_layout(db, scope, actor, qq_token, pending["layout_version"],
                                   json.loads(pending["badges"]), json.loads(pending["art"]))
        assert client.post("/api/publish", json={"token": stale["token"]}, headers=WRITE).status_code == 409
        assert growth.profile(store, scope, actor)["badges_layout"][1] == "checkin"
