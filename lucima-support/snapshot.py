"""Compile one filtered Git snapshot and independent reverse deltas. No checkout required."""
import argparse
import difflib
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
RELEASES = json.loads((HERE / "releases.json").read_text(encoding="utf-8"))
BRIDGE = ("QQBot/agent/lucima_tools.py", "QQBot/plugins/lucima.py")
SECRET = re.compile(r"(?i)(?:sk-[\w-]{12,}|bearer\s+[a-z0-9_.=-]{10,}|(?:password|token|api_key|secret|private_key|cookie|authorization)\s*['\x22]?\s*[:=]|-----BEGIN .*KEY|https?://\S+:\S+@)")


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args])


def allowed(path, project):
    if project == "bridge":
        return path in BRIDGE or bool(re.fullmatch(r"QQBot/lucima_bridge/[\w-]+\.py", path))
    return bool(re.fullmatch(
        r"backend/[\w-]+\.py|frontend/(?:[\w-]+/)?[\w-]+\.(?:js|html)|README\.md|CHANGELOG\.md|"
        r"ios/client/(?:main\.m|Background\.[hm]|Bridge\.m|Timing\.h|ios_entry\.py)|"
        r"android/app/src/main/java/com/openrubi/lucimatools/(?:MainActivity|AutomationService|AssetSync|AppBootstrap)\.kt",
        path))


def export(root, project, revision="HEAD", cache=None):
    rev = git(root, "rev-parse", "--verify", revision + "^{commit}").decode().strip()
    files = {}
    cache = {} if cache is None else cache
    for entry in git(root, "ls-tree", "-rz", rev).split(b"\0"):
        if not entry:
            continue
        desc, name = entry.split(b"\t", 1)
        path = name.decode(errors="replace")
        if not desc.startswith((b"100644 blob ", b"100755 blob ")) or not allowed(path, project):
            continue
        oid = desc.split()[2]
        if oid not in cache:
            raw = git(root, "cat-file", "blob", oid)
            if len(raw) > 2_000_000 or b"\0" in raw:
                continue
            cache[oid] = [
                "" if len(line) > 500 or SECRET.search(line) else line
                for line in raw.decode(errors="replace").splitlines()
            ]
        files[project + "/" + path] = cache[oid]
    if not files:
        raise ValueError("Empty " + project + " snapshot")
    return rev, files


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


def version(files):
    return re.search(r'(?m)^APP_VERSION\s*=\s*["\x27](\d+\.\d+\.\d+)["\x27]',
                     "\n".join(files["lucima/backend/version.py"])).group(1)


def changes(base, target):
    delta = {}
    for name in sorted(base.keys() | target.keys()):
        if name not in target:
            delta[name] = None
        elif name not in base:
            delta[name] = {"create": target[name]}
        elif base[name] != target[name]:
            matcher = difflib.SequenceMatcher(None, base[name], target[name])
            delta[name] = {"edit": [[i, j, target[name][r:s]]
                                    for op, i, j, r, s in matcher.get_opcodes() if op != "equal"]}
    return delta


def restore(base, delta):
    out = base.copy()
    for name, value in delta.items():
        if value is None:
            del out[name]
        elif "create" in value:
            out[name] = value["create"]
        else:
            lines = out[name].copy()
            for i, j, replacement in reversed(value["edit"]):
                lines[i:j] = replacement
            out[name] = lines
    return out


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(data)
    temp = Path(handle.name)
    temp.chmod(0o444)
    temp.replace(path)


def describe(files, commit, edition):
    html = "\n".join(files["lucima/frontend/index.html"])
    return dict(edition=edition, version=version(files), commit=commit, sha256=digest(files),
                gear="装备推荐" in html and "lucima/backend/equipment_fit.py" in files,
                ios="lucima/ios/client/main.m" in files)


def build(bot, lucima, output, reuse=None):
    # Only the Lucima tree is patched. A historic client must never inherit QQ handlers.
    cache = {}
    rev, base = export(lucima, "lucima", cache=cache)
    bridge_rev, bridge = export(bot, "bridge")
    current = describe(base, rev, "enhanced")
    doc = {"versions": {"lucima": rev, "bridge": bridge_rev}, "files": {**base, **bridge}}
    output.parent.mkdir(parents=True, exist_ok=True)
    manifest = {"schema": 1, "base": current, "bridge": bridge_rev, "official": {},
                "latest": max(RELEASES, key=lambda v: tuple(map(int, v.split("."))))}
    previous = {}
    if reuse:
        previous = json.loads((reuse / "manifest.json").read_bytes())
        if previous["base"]["sha256"] != current["sha256"]:
            raise ValueError("Delta catalog belongs to another filtered base")
    for ver, commit in RELEASES.items():
        filename = f"official-{ver}.json.gz"
        if reuse:
            packet = json.loads(gzip.decompress((reuse / filename).read_bytes()))
            if (packet["base"] != current["sha256"] or packet["target"] != commit
                    or packet["sha256"] != previous["official"][ver]["sha256"]):
                raise ValueError("Wrong delta " + ver)
            files = restore(base, packet["changes"])
            if any(not k.startswith("lucima/") or not allowed(k[7:], "lucima") for k in files):
                raise ValueError("Unexpected file")
        else:
            _, files = export(lucima, "lucima", commit, cache)
            packet = dict(base=current["sha256"], target=commit, sha256=digest(files),
                          changes=changes(base, files))
        if (version(files) != ver or digest(files) != packet["sha256"]
                or restore(base, packet["changes"]) != files):
            raise ValueError("Round trip failed for " + ver)
        manifest["official"][ver] = describe(files, commit, "official")
        if ver == manifest["latest"]:
            notes = files["lucima/CHANGELOG.md"]
        blob = gzip.compress(encode(packet), compresslevel=6, mtime=0)
        write(output.parent / filename, blob)
        print(ver, len(files), "files", len(blob), "bytes", flush=True)
    # Anchor reviewed features at a real line of the pinned changelog.
    features = json.loads((HERE / "features.json").read_text(encoding="utf-8"))
    for item in features:
        heading = "## [" + item["version"] + "]"
        section = ""
        for n, line in enumerate(notes, 1):
            if line.startswith("## "):
                section = line
            if section.startswith(heading) and item["anchor"] in line:
                item["line"] = n
                break
        else:
            raise ValueError("Unverified feature: " + item["id"])
    manifest["features"] = features
    manifest["generation"] = digest(manifest)
    write(output, encode(doc))
    write(output.parent / "manifest.json", encode(manifest))
    print("Baseline", rev, current["version"], "bridge", bridge_rev, len(doc["files"]), "files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--lucima", type=Path, required=True)
    parser.add_argument("--bot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reuse", type=Path, help="Verified delta catalog built against identical base content")
    args = parser.parse_args()
    build(args.bot, args.lucima, args.output, args.reuse)
