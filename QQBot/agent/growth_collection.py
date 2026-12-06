"""Project durable draw events into a member's private collection directory."""
import hashlib
import json
import re
from pathlib import Path

from PIL import Image

from .durable import atomic_json, locked

ART_ID = re.compile(r"[a-f0-9]{64}")


def user_home(owner):
    from .turn import _USER_DATA_ROOT

    return Path(_USER_DATA_ROOT) / hashlib.sha256(owner.encode()).hexdigest()


def item_key(item):
    marker = "R" if item["kind"] == "character" else "B"
    return marker + hashlib.sha256(item["id"].encode()).hexdigest()[:12]


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def inventory(store, owner):
    """Rebuild a recoverable projection from authoritative, committed orders."""
    folder = user_home(owner) / "collection"
    index = folder / "inventory.json"
    with locked(index):
        with store.db() as db:
            rows = db.execute("""SELECT d.result,d.created FROM growth_draws d
                JOIN identities i ON i.identity=d.actor
                WHERE i.target=? ORDER BY d.created,d.order_id""", (owner,)).fetchall()
        entries = {}
        for row in rows:
            for item in json.loads(row["result"]):
                entry = entries.setdefault(item_key(item), dict(item, count=0, first=row["created"]))
                entry["count"] += 1
                entry["last"] = row["created"]
        if _read(index) != entries:
            atomic_json(index, entries)
    return entries


def owned(store, owner, name):
    entries = inventory(store, owner)
    if name in entries:
        return name, entries[name]
    matches = [(key, card) for key, card in entries.items() if card["name"] == name]
    if len(matches) != 1:
        raise ValueError("请使用 /收藏 中显示的唯一收藏编号")
    return matches[0]


def variants(owner, key):
    return _read(user_home(owner) / "collection" / "variants.json").get(key, {})


class SlotOccupied(ValueError):
    def __init__(self, slot, revision):
        super().__init__(f"槽位 {slot} 已有立绘，确认后在命令末尾加上 替换")
        self.revision = revision


def set_variant(owner, key, slot, *, source=None, name="", cover=False, delete=False,
                allow_replace=False, expected_revision=""):
    if slot not in (1, 2, 3) and not (cover and slot == 0):
        raise ValueError("请选择 1 至 3 号立绘槽位，原画封面使用 0")
    index = user_home(owner) / "collection" / "variants.json"
    with locked(index):
        data = _read(index)
        item = data.setdefault(key, {"slots": {}, "cover": 0})
        slots = item["slots"]
        k = str(slot)
        if source is not None:
            folder = index.parent / "art" / key
            folder.mkdir(parents=True, exist_ok=True)
            raw = Path(source).read_bytes()
            if len(raw) > 24 * 1024 * 1024:
                raise ValueError("作品文件超过个人立绘上限")
            digest = hashlib.sha256(raw).hexdigest()
            target = folder / f"{digest}.png"
            existing = slots.get(k)
            if existing and existing["art"] != digest:
                revision = existing["art"][:16]
                if not allow_replace or (expected_revision and revision != expected_revision):
                    raise SlotOccupied(slot, revision)
            if not target.exists():
                from tempfile import NamedTemporaryFile
                with NamedTemporaryFile(dir=folder, delete=False) as temp:
                    path = Path(temp.name)
                    try:
                        with Image.open(source) as image:
                            if image.width * image.height > 20_000_000:
                                raise ValueError("图片尺寸超过个人立绘上限")
                            image.convert("RGB").save(temp, format="PNG")
                        temp.close()
                        path.replace(target)
                    finally:
                        path.unlink(missing_ok=True)
            slots[k] = {"art": digest, "name": name or f"作品 {slot}"}
        elif k not in slots and not (cover and slot == 0):
            raise ValueError("这个立绘槽位为空")
        elif delete:
            slots.pop(k)
            if item["cover"] == slot:
                item["cover"] = 0
        elif name:
            slots[k]["name"] = name[:40]
        if cover:
            item["cover"] = slot
        atomic_json(index, data)
        if source is not None or delete:
            folder = index.parent / "art" / key
            referenced = {entry["art"] for entry in slots.values()}
            for path in folder.glob("*.png"):
                if ART_ID.fullmatch(path.stem) and path.stem not in referenced:
                    path.unlink(missing_ok=True)
    return item


def image_for(store, owner, key, card, slot=0):
    if slot:
        variant = variants(owner, key).get("slots", {}).get(str(slot), {})
        ident = variant.get("art", "")
        root = user_home(owner) / "collection" / "art" / key
    else:
        ident, root = card["art"], store.root / "growth_art"
    if not ART_ID.fullmatch(ident):
        return None
    path = root / f"{ident}.png"
    return path if path.is_file() else None

