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


@pytest.mark.parametrize("question", [
    "最新版pc端在哪下载呢？", "璐茜玛安卓安装包在哪里", "请问Lucima下载链接", "Lucima Windows版下载",
])
def test_public_download_is_not_a_latest_claim(catalog, question):
    data = json.loads(ask(question, platform="windows"))
    assert data["source"] == "distribution" and data["latest_installable"] is None
    assert "github.com/StardustChocolate/lucima-tools/releases" in data["answer"]
    assert "可能没有最新包" in data["answer"] and "检查更新" in data["answer"]
    assert "/latest" not in data["answer"] and "1.3.4" not in data["answer"]


@pytest.mark.parametrize("question", [
    "那你还说最新版是1.3.4", "璐茜玛最新版本是多少？", "1.4.0是最新版吗", "为什么GitHub没有1.4.0",
])
def test_latest_not_inferred_from_either_index(catalog, question):
    data = json.loads(ask(question))
    assert data["source"] == "distribution" and data["latest_installable"] is None
    assert all(s in data["answer"] for s in ("GitHub Releases", "源码", "渠道", "检查更新"))
    assert catalog["latest"] not in data["answer"]


@pytest.mark.parametrize("question,fields", [
    ("可是我的版本是1.3.4.77的呀", {}),
    ("1.3.4.77.", dict(version="1.3.4", edition="official", build_id="9f8f40a")),
    ("秘密商店卡在停止中", dict(version="V1.3.4.77")),
    ("最新PC版在哪下载", dict(version="1.3.4.77")),
    ("比较两个版本", dict(version="1.4.0", compare_version="1.3.4.77")),
])
def test_third_party_test_build_is_not_a_release(catalog, question, fields):
    data = json.loads(ask(question, **fields))
    assert data["source"] == "version_check" and "route" not in data
    assert all(s in data["answer"] for s in ("1.3.4.77", "第三方", "不由我们维护", "测试版"))
    assert "1.4.0" not in data["answer"]


@pytest.mark.parametrize("build", ["1.3.4.01", "1.3.4.78", "1.3.4.777", "1.3.4.xx"])
def test_confirmed_test_series_does_not_imply_maintainer(catalog, build):
    data = json.loads(ask(f"璐茜玛 {build} 有装备推荐吗"))
    assert data["source"] == "version_check"
    assert build in data["answer"] and "系列测试版" in data["answer"]
    assert "第三方" not in data["answer"]


@pytest.mark.parametrize("build", ["1.4.0.77", "1.4.0.xx", "1.5.0.1"])
def test_other_four_part_versions_require_confirmation(catalog, build):
    data = json.loads(ask(f"璐茜玛 {build} 是最新版吗", version="1.4.0"))
    assert data["source"] == "version_check" and "route" not in data
    assert build in data["answer"] and "可能是测试版" in data["answer"] and "未核实" in data["answer"]
    assert "第三方" not in data["answer"]


def test_version_scope_and_shortcut_boundaries(catalog):
    from services.lucima_distribution import group_release_reply, distribution_question
    for question in ("微信最新版在哪下载", "最新版PC端在哪下载", "我的版本是1.3.4.77"):
        assert group_release_reply(question, lambda: "") is None
    for question in ("微信最新版在哪下载", "系统版本1.3.4.77", "璐茜玛最新版本支持装备推荐吗",
                     "Lucima最新版下载失败", "Lucima增强版在哪里下载", "Lucima 1.3.4.77 帮我签到",
                     "查一下Lucima GitHub Releases 最新版本", "璐茜玛更新日志有什么变化"):
        assert group_release_reply(question, lambda: "璐茜玛") is None
    assert not distribution_question("GitHub Releases 最新版本是多少")
    data = json.loads(ask("最新版怎么没有装备推荐入口", version="1.3.4", edition="official"))
    assert data["id"] == "gear-edition"
    assert "latest" not in data["route"] and data["route"]["highest_indexed_source"] == catalog["latest"]
    assert "源码" in data["scope"]
    assert "源码覆盖范围" in json.loads(ask("秘密商店停止中", version="1.5.0"))["answer"]


def test_ignore_unrelated_numbers_in_mixed_reports(catalog):
    from services.lucima_distribution import four_part
    assert four_part("系统版本 1.3.4.77，工具版本 1.4.0.13") == "1.4.0.13"
    assert four_part("安卓 15 上璐茜玛 v1.3.4.77 登录失败") == "1.3.4.77"
    assert four_part("游戏版本1.3.4.77，IP 地址 1.2.3.4") == ""
    assert four_part("网关 192.168.0.1，连接 127.0.0.1:8080 超时") == ""
    assert four_part("IP 1.2.3.4 或 https://1.3.4.77/") == ""
    assert four_part("1.3.4.77.1") == ""
    assert four_part("1.3.4.78 对比 1.3.4.77") == "1.3.4.77"
    assert "第三方" in ask("安卓 15，璐茜玛 1.3.4.77 找不到装备推荐", version="1.3.4")
    assert json.loads(ask("游戏版本1.3.4.77，装备推荐在哪", version="1.3.4"))["id"] == "gear-edition"


def test_distribution_does_not_bypass_private_data_filter(catalog):
    assert ask("璐茜玛最新版在哪下载 token=not-public").startswith("[Error]")
    assert ask("璐茜玛1.3.4.77，密码=not-public").startswith("[Error]")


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
