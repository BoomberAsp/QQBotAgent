"""Short-lived, single-use snapshots for a private stdio worker on this machine."""
import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

MAX_BYTES = 20 * 1024 * 1024


def snapshot(path, workspace):
    path = Path(path).resolve(strict=True)
    if not path.is_relative_to(Path(workspace).resolve(strict=True)):
        raise ValueError("outside workspace")
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("invalid file")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("file too large")
    return path.name, data


@contextmanager
def grant(root, name, files):
    """The Host owns cleanup, including after cancellation or worker exit."""
    ticket = secrets.token_hex(24)
    with TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp)
        if not 1 <= len(files) <= 2:
            raise ValueError("invalid snapshot count")
        for i, (filename, data) in enumerate(files):
            if (not filename or Path(filename).name != filename or filename in (".", "..")
                    or len(data) > MAX_BYTES):
                raise ValueError("invalid snapshot")
            target = folder / str(i) / filename
            target.parent.mkdir()
            target.write_bytes(data)
            target.chmod(0o400)
        ref = Path(root) / ticket
        ref.write_text(json.dumps([name, time.monotonic() + 30, folder.name]))
        try:
            yield ticket
        finally:
            ref.unlink(missing_ok=True)


def consume(name, ticket):
    if not re.fullmatch("[0-9a-f]{48}", ticket):
        raise ValueError("invalid reference")
    root = Path(os.environ["QQBOT_MCP_RESOURCES"])
    path = root / ticket
    with path.open() as stream:
        path.unlink()  # only one consumer can succeed
        tool, until, directory = json.load(stream)
    if tool != name or time.monotonic() >= until:
        raise ValueError("expired or mismatched reference")
    return sorted((root / directory).glob("*/*"))
