"""Export reviewed source files only. Never copy a checkout, config, history or logs."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile

BRIDGE = ("QQBot/agent/lucima_tools.py", "QQBot/plugins/lucima.py")
SECRET = re.compile(r"(?i)(?:sk-[\w-]{12,}|bearer\s+[a-z0-9_.=-]{10,}|(?:password|token|api_key|secret|private_key|cookie|authorization)\s*['\x22]?\s*[:=]|-----BEGIN .*KEY|https?://\S+:\S+@)")


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args])


def allowed(path, project):
    if project == "bridge":
        return path in BRIDGE or bool(re.fullmatch(r"QQBot/lucima_bridge/[\w-]+\.py", path))
    return bool(re.fullmatch(r"backend/[\w-]+\.py|frontend/(?:[\w-]+/)?[\w-]+\.(?:js|html)|README\.md", path))


def export(root, project):
    rev = git(root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    files = {}
    for entry in git(root, "ls-tree", "-rz", rev).split(b"\0"):
        if not entry:
            continue
        desc, name = entry.split(b"\t", 1)
        path = name.decode(errors="replace")
        if not desc.startswith((b"100644 blob ", b"100755 blob ")) or not allowed(path, project):
            continue
        raw = git(root, "cat-file", "blob", desc.split()[2])
        if len(raw) > 2_000_000 or b"\0" in raw:
            continue
        lines = raw.decode(errors="replace").splitlines()
        files[project + "/" + path] = [
            "" if len(line) > 500 or SECRET.search(line) else line for line in lines
        ]
    if not files:
        raise ValueError("Empty " + project + " snapshot")
    return rev, files


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--lucima", type=Path, required=True)
    parser.add_argument("--bot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    doc = {"versions": {}, "files": {}}
    for project, root in (("lucima", args.lucima), ("bridge", args.bot)):
        rev, files = export(root, project)
        doc["versions"][project] = rev
        doc["files"].update(files)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=args.output.parent, delete=False) as handle:
        handle.write(json.dumps(doc, ensure_ascii=False).encode())
    temp = Path(handle.name)
    temp.chmod(0o440)
    temp.replace(args.output)
    print(doc["versions"], len(doc["files"]), "files")


if __name__ == "__main__":
    main()
