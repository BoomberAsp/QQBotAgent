"""Offline coverage of admin-only image history and actual provider payloads."""
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
import time

import httpx
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from agent import group_growth, growth_media as media, growth_reference
from agent.group_service import GroupService
from agent.group_state import GroupStore, key
from webui import auth
from webui.main import app

URL = "/api/image-logs"


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setenv("GROUP_DATA_ROOT", str(tmp_path / "groups"))
    monkeypatch.setenv("USER_DATA_ROOT", str(tmp_path / "users"))
    monkeypatch.setattr(auth, "require_setup", lambda: False)
    monkeypatch.setattr(auth, "is_authenticated", lambda request: True)
    monkeypatch.setattr(media.media_gen, "_load_section", lambda name: {
        "api_base": "https://provider.invalid/api", "api_key": "secret-key", "model": "wan2.7-image-pro"})
    store = GroupStore(tmp_path / "groups")
    scope = key("onebot", "bot", "group", "100")
    actor = "test-member"
    store.configure(scope, features={"image": True, "wallet": True}, memo="测试群")
    with store.db() as db:
        group_growth.observe_member(db, scope, actor, "小林")
        media._add_quota(db, scope, actor)
    return store, scope, actor, TestClient(app)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,code", [("qq", 200), ("web", 400)])
async def test_image_job_and_delivery(history, monkeypatch, channel, code):
    store, scope, actor, client = history
    with BytesIO() as data:
        Image.new("RGB", (1000, 1200), "blue").save(data, "PNG")
        ref = growth_reference.save_input(store, data.getvalue(), quoted=channel == "qq")
    path = growth_reference.path_for(store, ref)
    token, _ = media._create_offer(store, scope, actor, "雨夜的书店", brief="画书店", reference=ref)
    assert client.get(URL).json()["items"] == []
    offer = media._offer_for(store, scope, actor, token)
    job, _ = media._reserve(store, scope, actor, offer, actor, channel=channel)
    assert client.get(URL, params={"state": "running"}).json()["items"][0]["id"] == token
    provider = AsyncMock()
    provider.__aenter__.return_value.post.return_value = httpx.Response(code, json={
        "output": {"choices": [{"message": {"content": [{"image": "https://example.invalid/secret"}]}}]}})
    monkeypatch.setattr(media.media_gen.httpx, "AsyncClient", lambda: provider)
    monkeypatch.setattr(media.media_gen, "_record_usage", lambda *a: None)

    async def download(url, out, **kwargs):
        Image.new("RGB", (400, 600), "orange").save(out)
        return True

    monkeypatch.setattr(media.media_gen, "_atomic_download", download)
    await media._generate(store, job, "", offer["prompt"], path, temporary_reference=path)
    assert not path.exists()
    if channel == "qq":
        sender = SimpleNamespace(send_group_text=AsyncMock(return_value="sent"),
                                 send_group_reply_image=AsyncMock(return_value="failed"))
        await media._deliver(store, sender, job)
    response = client.get(URL, params={"q": "小林", "group": GroupService.gid(scope)})
    assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
    assert "secret" not in response.text and str(store.root.parent) not in response.text
    item, = response.json()["items"]
    payload = provider.__aenter__.return_value.post.await_args.kwargs["json"]
    assert item["prompt"] == payload["input"]["messages"][0]["content"][-1]["text"]
    assert item["negative"] is None and item["model"] == payload["model"]
    assert item["brief"] == "画书店" and item["expanded"] == "雨夜的书店"
    assert item["channel"] == channel and item["http_status"] == code
    assert item["reference"] and item["kind"] == ("quote" if channel == "qq" else "upload")
    prefix = URL + "/" + token
    thumb = client.get(prefix + "/reference")
    assert "no-store" in thumb.headers["Cache-Control"]
    assert Image.open(BytesIO(thumb.content)).size == (800, 960)
    result = client.get(prefix + "/result")
    if channel == "qq":
        assert item["state"] == "ready" and item["image_delivery"] == "failed"
        assert item["reply_delivery"] == "sent" and item["result"]
        assert Image.open(BytesIO(result.content)).size == (400, 600)
        decoy = store.root / "not-a-preview.png"
        Image.new("RGB", (300, 300), "red").save(decoy)
        with store.db() as db:
            db.execute("UPDATE growth_media SET path=? WHERE id=?", (str(decoy), token))
        assert client.get(prefix + "/result").status_code == 404
    else:
        assert item["state"] == "failed" and item["failure"] == "http_status"
        assert not item["result"] and result.status_code == 404
    with store.db() as db:
        old = time.time() - media.PREVIEW_TTL - 100
        db.execute("UPDATE growth_media SET created=?", (old,))
        db.execute("UPDATE growth_image_log SET created=?", (old,))
    assert client.get(prefix + "/reference").status_code == 404
    assert "画书店" not in client.get(URL).text
    media._recover(store)
    if channel == "qq":
        assert decoy.is_file()
    with store.db() as db:
        assert not db.execute("SELECT 1 FROM growth_image_log").fetchone()


def test_history_navigation_filters_legacy_and_auth(history, monkeypatch):
    store, scope, actor, client = history
    assert 'href="/image-logs"' in client.get("/groups").text
    assert '/static/image_logs.js' in client.get("/image-logs").text
    other = key("onebot", "bot", "group", "200")
    store.group(other)
    with store.db() as db:
        for i in range(14):
            db.execute("INSERT INTO growth_media(id,scope,actor,owner,created,state) VALUES(?,?,?,?,?,?)",
                       (str(i).zfill(14), scope if i else other, actor, actor, time.time(), "failed"))
        # Simulate the previous release before any bot or panel schema migration.
        db.execute("ALTER TABLE growth_image_log RENAME TO log_not_installed")
        db.execute("ALTER TABLE growth_media_offers RENAME COLUMN brief TO old_column")
        db.execute("INSERT INTO growth_media_offers(id,scope,actor,prompt) VALUES(?,?,?,?)",
                   ("00000000000001", scope, actor, "历史预览提示词"))
    gid = GroupService.gid(scope)
    assert client.get(URL, params={"group": "bad"}).status_code == 404
    assert client.get(URL, params={"group": gid}).json()["more"]
    last = client.get(URL, params={"group": gid, "page": 2}).json()["items"]
    assert len(last) == 1 and not last[0]["reference"] and last[0]["channel"] is None
    assert not client.get(URL, params={"q": "00000000000000", "group": gid}).json()["items"]
    assert client.get(URL + "/invalid/result").status_code == 404
    legacy, = client.get(URL, params={"q": "00000000000001"}).json()["items"]
    assert legacy["expanded"] == "历史预览提示词" and legacy["prompt"] is None
    with store.db() as db:
        assert not db.execute("PRAGMA table_info(growth_image_log)").fetchone()
    monkeypatch.setattr(auth, "is_authenticated", lambda request: False)
    assert client.get("/image-logs", follow_redirects=False).status_code == 302
    for path in (URL, URL + "/00000000000000/reference", URL + "/00000000000000/result"):
        assert client.get(path).status_code == 401
