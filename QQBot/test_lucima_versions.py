import asyncio
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from services import support
from services.support_versions import resolve

SRC = Path(__file__).resolve().parents[1] / "lucima-support"


@pytest.fixture()
def catalog(tmp_path, monkeypatch):
    versions = json.loads((SRC / "releases.json").read_text())
    manifest = {
        "base": {"commit": "a" * 40, "edition": "enhanced", "version": "1.3.8", "gear": True, "ios": False},
        "latest": "1.4.0", "schema": 1,
        "official": {v: dict(commit=h, edition="official", version=v, gear=False, ios=v == "1.4.0")
                     for v, h in versions.items()},
        "features": [dict(f, line=10) for f in json.loads((SRC / "features.json").read_text())],
    }
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    manifest["generation"] = hashlib.sha256(raw).hexdigest()
    (tmp_path / "app").mkdir()
    (tmp_path / "app/manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(support, "SOCKET", tmp_path / "agent.sock")
    monkeypatch.setattr(support, "model", lambda: {"api_key": "test-only"})
    monkeypatch.setattr(support, "invoke", AsyncMock(side_effect=AssertionError("Unexpected SDK call")))
    return manifest


def ask(question, **kw):
    return asyncio.run(support.execute("lucima_diagnose", {"question": question, **kw}))


def test_no_model_for_direct_answers(catalog):
    gear = json.loads(ask("1.3.8 工具箱找不到装备推荐"))
    assert gear["route"]["match"] == "ambiguous"
    assert gear["route"]["compare"] == "enhanced"
    assert gear["id"] == "gear-edition" and "增强版" in gear["answer"]
    assert json.loads(ask("1.3.7 怎么没有自动领邮件"))["introduced_in"] == "1.3.8"
    assert json.loads(ask("秘密商店卡在停止中", version="1.3.8"))["fixed_in"] == "1.4.0"
    assert json.loads(ask("官方版1.3.8的装备背包在哪"))["introduced_in"] == "1.4.0"
    assert json.loads(ask("1.3.6 怎么没有抽卡记录"))["introduced_in"] == "1.3.7"
    assert json.loads(ask("QQ版装备需要短码吗"))["source"] == "reviewed"
    assert json.loads(ask("官方版1.4.0秘密商店免费多久一次"))["source"] == "reviewed"
    assert "1.4.0" in json.loads(ask("iOS 怎么安装", version="1.3.8"))["answer"]


@pytest.mark.parametrize("fields", [
    dict(edition="enhanced", version="1.4.0"), dict(version="1.3.9"),
    dict(version="1.4"), dict(build_id="123abcd"), dict(platform="qq", edition="official"),
    dict(edition="bot", platform="windows"), dict(build_id="2ed8a31", version="1.3.8"),
    dict(edition="official", version="1.5.0"), dict(version="1.3.8", compare_version="1.2.0"),
])
def test_unknown_and_conflict_do_not_use_server(catalog, fields):
    assert json.loads(ask("秘密商店免费冷却", **fields))["needs_info"]


def test_compare_requires_two_releases(catalog, monkeypatch):
    args = {"question": "比较1.3.7和1.3.8的邮件功能"}
    route, _ = resolve(args, catalog)
    assert (route["primary"], route["compare"]) == ("official-1.3.8", "official-1.3.7")
    assert route["explicit_compare"]
    reply = dict(status="ok", cause="自动邮件", steps=[], evidence=[{"release":route["primary"]}])
    monkeypatch.setattr(support, "invoke", AsyncMock(return_value=reply))
    assert ask(args["question"]).startswith("[Error]")
    reply["evidence"].append({"release":route["compare"]})
    assert json.loads(ask(args["question"]))["route"]["explicit_compare"]


def test_platform_and_build(catalog):
    def route(**kw):
        return resolve(dict(question="排障", **kw), catalog)[0]
    assert route(platform="qq", version="1.4.0")["primary"] == "bot"
    assert route(build_id="2ed8a31")["primary"] == "official-1.4.0"
    assert route(build_id="aaaaaaa")["primary"] == "enhanced"
    assert route(edition="enhanced")["primary"] == "enhanced"
    assert route(edition="official",version="v1.3.8")["match"] == "version"
    assert route()["match"] == "unspecified"
    assert route(platform="ios")["primary"] == "official-1.4.0"
    assert route(version="1.3.5",version_source="inferred")["match"] == "reference"


def test_old_fix_does_not_mask_current_bug(catalog, monkeypatch):
    rpc = AsyncMock(return_value={"status": "catalog_error"})
    monkeypatch.setattr(support, "invoke", rpc)
    assert "校验失败" in ask("秘密商店卡在停止中", version="1.4.0")
    assert rpc.call_args.args[0]["route"]["primary"] == "official-1.4.0"


def test_corrupt_manifest_cannot_answer_from_features(catalog):
    path = support.SOCKET.parent / "app/manifest.json"
    path.write_text(path.read_text().replace("1.4.0", "1.4.1"))
    assert ask("1.3.8 装备推荐在哪") == support.UNAVAILABLE


def test_delta_roundtrip(monkeypatch):
    monkeypatch.syspath_prepend(str(SRC))
    import snapshot
    base = {"file": ["same", "old", "tail"], "removed": ["hello"]}
    target = {"file": ["same", "new", "another", "tail"], "added": ["world"]}
    patch = snapshot.changes(base, target)
    assert snapshot.restore(base, patch) == target
    assert snapshot.restore(base, {}) == base
    assert snapshot.allowed("ios/client/Bridge.m", "lucima")
    assert not snapshot.allowed("ios/audio-probe/Runtime.m", "lucima")
    assert not snapshot.allowed("android/app/src/main/java/com/openrubi/lucimatools/TokenVault.kt", "lucima")
