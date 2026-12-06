"""Collectible recruitment uses versioned, verified art and the configured banner weights."""
import hashlib
import json
import random
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image

from .group_growth import PRICES


@dataclass(frozen=True)
class Snapshot:
    pool: str
    up: str
    version: str
    chance: float
    items: tuple
    weights: tuple

    def draw(self, count):
        return random.choices(self.items, weights=self.weights, k=count)


@lru_cache(maxsize=4096)
def _archive_verified(source, size, mtime_ns, root):
    if size > 32 * 1024 * 1024:
        return ""
    try:
        with Image.open(source) as image:
            image.verify()
        raw = source.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        target = root / f"{digest}.png"
        if not target.exists():
            with NamedTemporaryFile(dir=root, delete=False) as output:
                temp = Path(output.name)
                try:
                    output.write(raw)
                    output.close()
                    temp.replace(target)
                finally:
                    temp.unlink(missing_ok=True)
        return digest
    except (OSError, ValueError, Image.DecompressionBombError):
        return ""


def _asset(root, folder, ident):
    if not ident or Path(ident).name != ident or "/" in ident or "\\" in ident:
        return ""
    source = Path(folder) / f"{ident}.png"
    try:
        stat = source.stat()
    except OSError:
        return ""
    return _archive_verified(source, stat.st_size, stat.st_mtime_ns, root)


def snapshot(store, pool, up=""):
    from plugins.pullingMonitor import _load_gacha_data, _up_entry
    from tools.wiki_scraper import BOND_ICON_DIR, PORTRAIT_DIR

    if pool not in PRICES:
        raise ValueError("请选择有效卡池")
    data = _load_gacha_data()
    pools = data["pools"]
    banner = data["banners"].get(pool)
    if not banner:
        raise ValueError("卡池暂不可用")
    up_pools = {
        "几率up招募": ("three_color_five_star", "special_three_color_five_star"),
        "神秘招募": ("special_five_star",),
    }
    selected = _up_entry(up, pools, up_pools.get(pool, ()))
    if banner.get("up_required") and not selected:
        raise ValueError("请选择该卡池中唯一可识别的 UP 角色")
    up = selected["name"] if selected else ""
    bond = (selected or {}).get("bond") if (selected or {}).get("bond_star", 5) == 5 else ""
    bond_id = (selected or {}).get("bond_id")
    root = store.root / "growth_art"
    root.mkdir(parents=True, exist_ok=True)
    chosen, weights = [], []
    for category in banner["categories"]:
        name, weight = category["pool"], category["prob"]
        if weight <= 0:
            continue
        definition = pools.get(name, {})
        entries = definition.get("items", ())
        kind = "bond" if definition.get("type") == "bond" else "character"
        rarity = 6 if name == "special_five_star" else definition.get("star")
        if name in {"up_character", "up_character_special"}:
            entries = [selected] if selected else ()
            rarity = 6 if name == "up_character_special" else 5
        elif name == "up_bond":
            entries = [{"id": bond_id, "name": bond}] if bond else ()
            rarity, kind = 5, "bond"
        elif name == "non_up_bonds_five_star":
            entries = [entry for entry in pools.get("bonds_five_star_all", {}).get("items", ())
                       if entry.get("id") != bond_id and entry.get("name") != bond]
            rarity, kind = 5, "bond"
        rarity = category.get("star") or rarity
        bucket = {}
        for entry in entries:
            ident = str(entry.get("id") or "")
            digest = _asset(root, BOND_ICON_DIR if kind == "bond" else PORTRAIT_DIR, ident)
            if rarity and digest:
                bucket[ident] = dict(id=ident, name=entry["name"], kind=kind, rarity=rarity, art=digest)
        if not bucket:
            raise ValueError(f"卡池暂不可用：{name} 缺少合格素材")
        chosen.extend(bucket.values())
        weights.extend([weight / len(bucket)] * len(bucket))
    if not chosen:
        raise ValueError("卡池当前没有可抽取条目")
    version = hashlib.sha256(json.dumps([pool, up, chosen, weights], ensure_ascii=False,
                                       sort_keys=True).encode()).hexdigest()
    chance = sum(weight for entry, weight in zip(chosen, weights) if entry["rarity"] >= 5) / sum(weights)
    return Snapshot(pool, up, version, chance, tuple(chosen), tuple(weights))

