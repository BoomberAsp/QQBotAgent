"""
Card Renderer — Render Ark Re:Code character detail cards as PNG.

Uses PIL to lay out a character detail entry (portrait/icon/skill icons + text)
for direct image display in QQ chat via ``/角色详情`` and the ``character_detail``
tool.

Layout (1080px wide, height adaptive, three stacked bands):

    ┌───────────────────────────────────────────────┐
    │  [portrait]   [icon] 名称 ★★★★                 │
    │               属性 · 职业 · 星座  ID            │
    │               身高/体重/生日/胸围                │
    │               简介 ...                          │
    ├───────────────────────────────────────────────┤
    │  面板 · 天赋 · 潜能                              │
    ├───────────────────────────────────────────────┤
    │  [s1] 技能1  [s2] 技能2  [s3] 技能3             │
    └───────────────────────────────────────────────┘

Missing images degrade to element-coloured placeholder tiles, so rendering
never blocks on network state.
"""

import hashlib
from io import BytesIO
import json
import os
import re
import threading
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont, PngImagePlugin
from lib.paths import wiki_cache_dir


# ── Paths ────────────────────────────────────────────────────────

_FONT_DIR = os.path.join(os.path.dirname(__file__), "..", "config", "font")
_FONT_MAIN = os.path.join(_FONT_DIR, "NotoSansSC-SemiBold.ttf")

# 缓存目录可被 WIKI_CACHE_DIR 覆盖（生产指向数据盘，避免占系统盘）
_CACHE_DIR = wiki_cache_dir()
_PORTRAIT_DIR = os.path.join(_CACHE_DIR, "portraits")
_ICON_DIR = os.path.join(_CACHE_DIR, "icons")
_SKILL_DIR = os.path.join(_CACHE_DIR, "skill_icons")
_CARD_DIR = os.path.join(_CACHE_DIR, "cards")
_BOND_ICON_DIR = os.path.join(_CACHE_DIR, "bond_icons")
_BOND_CARD_DIR = os.path.join(_CACHE_DIR, "bond_cards")

# Per-directory sidecar mapping card filename → content hash of the entry it
# was rendered from. Lets renderers skip re-drawing cards whose data is
# unchanged (the wiki_scraper stamps each entry with a ``_card_hash``).
_CARD_HASH_FILE = os.path.join(_CARD_DIR, "_hashes.json")
_BOND_CARD_HASH_FILE = os.path.join(_BOND_CARD_DIR, "_hashes.json")


# ── Palette ──────────────────────────────────────────────────────

ELEMENT_COLOR = {
    "火": (232, 80, 58),
    "水": (58, 140, 232),
    "木": (76, 175, 80),
    "光": (232, 181, 58),
    "暗": (122, 92, 232),
}
_DEFAULT_ELEMENT_COLOR = (110, 116, 132)

# Bond class accent colors (bonds have Class, not Element).
CLASS_COLOR = {
    "Warrior": (232, 80, 58),
    "Caster": (122, 92, 232),
    "Defender": (58, 140, 232),
    "Medic": (76, 175, 80),
    "Sniper": (232, 181, 58),
    "Vanguard": (110, 116, 132),
}

_BG = (27, 30, 39)              # card background
_PANEL = (36, 40, 52)           # raised panel
_PANEL_2 = (31, 34, 44)         # inner panel
_LINE = (52, 58, 72)            # divider
_TEXT = (242, 244, 248)         # primary text
_TEXT_DIM = (180, 186, 200)     # body text
_TEXT_FAINT = (128, 136, 152)   # meta text
_STAR = (255, 213, 74)          # gold star
_BURST = (255, 158, 74)         # burst orange

# ── Layout ───────────────────────────────────────────────────────

W = 1080
PAD = 40
GAP = 26
PORTRAIT_W = 400
PORTRAIT_H = int(PORTRAIT_W * 1503 / 1733)  # wiki portrait is near-square
ICON_SIZE = 64
SKILL_ICON = 48
BOND_ICON_SIZE = 96


_fonts: dict = {}


def _font(size: int) -> ImageFont.FreeTypeFont:
    if size not in _fonts:
        _fonts[size] = ImageFont.truetype(_FONT_MAIN, size)
    return _fonts[size]


def _tw(draw: ImageDraw.ImageDraw, text: str, size: int) -> float:
    return draw.textlength(text, font=_font(size))


def _lh(size: int) -> int:
    ascent, descent = _font(size).getmetrics()
    return ascent + descent


def _wrap(draw: ImageDraw.ImageDraw, text: str, size: int, max_width: float) -> list:
    """Greedy pixel-width line wrap, newline-aware."""
    if not text:
        return []
    font = _font(size)
    lines = []
    for raw in str(text).split("\n"):
        cur = ""
        for ch in raw:
            if draw.textlength(cur + ch, font=font) <= max_width:
                cur += ch
            else:
                if cur:
                    lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)
    return lines


# ── Image helpers ────────────────────────────────────────────────

def _load_scaled(path: str, w: int, h: int | None = None,
                 keep_aspect: bool = True, *, source: bytes | None = None) -> Image.Image | None:
    """Load an image and resize it to *w* × *h* (or auto-height if *h* is None).

    When *keep_aspect* is True and both dimensions are given, the image is
    scaled to **fit within** the box while preserving the original aspect
    ratio (the resulting image may be smaller than *w* or *h* in one axis).
    Set *keep_aspect* to False to force an exact stretch (used for icons
    that are later masked to circles).
    """
    try:
        with Image.open(BytesIO(source) if source is not None else path) as original:
            im = original.convert("RGBA")
        if h is None:
            h = int(im.height * w / im.width)
        elif keep_aspect:
            scale = min(w / im.width, h / im.height)
            w = int(im.width * scale)
            h = int(im.height * scale)
        return im.resize((w, h), Image.LANCZOS)
    except Exception:
        return None


def _placeholder(w: int, h: int, color: tuple, label: str = "") -> Image.Image:
    im = Image.new("RGBA", (w, h), color + (255,))
    if label:
        d = ImageDraw.Draw(im)
        size = max(16, min(h // 2, 40))
        f = _font(size)
        bbox = d.textbbox((0, 0), label, font=f)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        d.text(((w - tw) / 2 - bbox[0], (h - th) / 2 - bbox[1]),
               label, font=f, fill=(255, 255, 255, 210))
    return im


def _circle(im: Image.Image, size: int) -> Image.Image:
    im = im.resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out


def _rounded(im: Image.Image, radius: int) -> Image.Image:
    im = im.convert("RGBA")
    w, h = im.size
    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out


# ── Entry field access ───────────────────────────────────────────

def _element_color(entry: dict) -> tuple:
    return ELEMENT_COLOR.get(entry.get("element", ""), _DEFAULT_ELEMENT_COLOR)


def _portrait_path(entry: dict) -> str:
    return os.path.join(_PORTRAIT_DIR, f"{entry.get('id', '')}.png")


def _icon_path(entry: dict) -> str:
    return os.path.join(_ICON_DIR, f"{entry.get('id', '')}.png")


def _skill_icon_path(entry: dict, idx: int) -> str:
    return os.path.join(_SKILL_DIR, f"{entry.get('id', '')}_{idx + 1}.png")


def _file_digest(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


def _character_images_state(entry: dict) -> str:
    """Same-name replacements matter, including same-size synced files."""
    if not entry.get("id"):
        return ""
    portrait = _file_digest(_portrait_path(entry))
    icon = _file_digest(_icon_path(entry))
    skills = [_file_digest(_skill_icon_path(entry, i)) for i in range(3)]
    flags = "".join("1" if d else "0" for d in skills)
    digest = hashlib.sha256("|".join([portrait, icon, *skills]).encode()).hexdigest()
    return f"p={int(bool(portrait))}|s={flags}|i={int(bool(icon))}|sha256={digest}"


def _skill_meta(sk: dict) -> str:
    parts = []
    if sk.get("type"):
        parts.append(str(sk["type"]))
    if sk.get("soul"):
        parts.append(f"星尘 {sk['soul']}")
    if sk.get("cd"):
        parts.append(f"冷却 {sk['cd']}")
    return " · ".join(parts)


# Potential (潜能) stat codes → Chinese. The wiki stores potential as a stat
# keyword plus numeric growth params (never free text), so this is fully
# deterministic — no LLM involved.
_POT_STAT_CN = {
    "ATK": "攻击力", "DEF": "防御力", "HP": "生命值",
    "SPD": "速度", "Speed": "速度",
    "Effect Hit Rate": "效果命中", "Effect Resistance": "效果抵抗",
    "Crit": "暴击率", "Crit Rate": "暴击率", "Crit DMG": "暴击伤害",
}

# Potential-break tiers shown by the wiki (icons B / A / S / SS / SSS). Each
# tier's bonus = Base + Add × k with k = 2..6 (verified against the wiki's
# rendered table, e.g. Shani DEF Base 0 / Add 1.8 → +3.6% … +10.8%).
_POT_TIER_LABELS = ("B", "A", "S", "SS", "SSS")


def potential_tier_lines(entry: dict) -> list:
    """Build the per-tier potential detail lines, or [] when data is absent.

    Returns e.g. ``["团队 防御力 +3.6% / +5.4% / …", "自身 生命值 +6% / …"]``
    (tier order B→A→S→SS→SSS). Old caches that predate the growth params yield
    ``[]`` so callers fall back to the legacy single-line team/self display.
    """
    def fmt(stat_code, rate, base_s, add_s):
        try:
            base = float(str(base_s)) if str(base_s).strip() else 0.0
            add = float(str(add_s)) if str(add_s).strip() else 0.0
        except (TypeError, ValueError):
            return None
        if add == 0 and base == 0:
            return None
        code = (stat_code or "").strip()
        stat = _POT_STAT_CN.get(code, code or "?")
        vals = " / ".join(f"+{(base + add * (i + 2)):g}{rate}"
                          for i in range(len(_POT_TIER_LABELS)))
        return f"{stat} {vals}"

    out = []
    t = fmt(entry.get("team_pot_en"), entry.get("team_pot_rate"),
            entry.get("team_pot_base"), entry.get("team_pot_add"))
    s = fmt(entry.get("self_pot_en"), entry.get("self_pot_rate"),
            entry.get("self_pot_base"), entry.get("self_pot_add"))
    if t:
        out.append("团队 " + t)
    if s:
        out.append("自身 " + s)
    return out


# ── Card path / freshness ────────────────────────────────────────

# Bump this when the card layout / rendering code changes to invalidate all
# cached PNGs. The version is appended to the content hash so that cards are
# re-rendered even when only the renderer (not the data) has changed.
_RENDERER_VERSION = "3"

_hash_lock = threading.Lock()


def _entry_hash(entry: dict) -> str:
    """Return the content hash stamped on an entry (or compute one).

    The wiki_scraper stamps each cache entry with ``_card_hash``; when it's
    absent (e.g. an old cache built before this feature) we fall back to
    hashing the whole entry, which yields a stable value for dedup.
    """
    h = entry.get("_card_hash")
    if h:
        return str(h)
    payload = {k: v for k, v in entry.items() if k != "_card_hash"}
    s = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _load_hashes(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_hashes(path: str, data: dict):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def character_card_path(entry: dict) -> str:
    name = entry.get("name_cn") or entry.get("title", "character")
    return os.path.join(_CARD_DIR, f"{name}.png")


def bond_card_path(entry: dict) -> str:
    name = entry.get("name_cn") or entry.get("title", "bond")
    return os.path.join(_BOND_CARD_DIR, f"{name}.png")


def _render_if_stale(entry: dict, hash_file: str, path_fn, render_fn,
                     images_state_fn=None, *, verify_output=False, force=False) -> str:
    """Render a card only if its PNG is missing or stale; return its path.

    ``images_state_fn`` (optional) returns a string encoding which expected
    images exist on disk. It is folded into the freshness hash so a card drawn
    as a placeholder (image missing) is re-drawn once the image lands, even
    though the entry content itself is unchanged.
    """
    path = path_fn(entry)
    key = os.path.basename(path)
    h = _entry_hash(entry) + ":" + _RENDERER_VERSION
    if images_state_fn is not None:
        try:
            h += ":" + images_state_fn(entry)
        except Exception:
            pass

    # A card copied over the existing PNG (e.g. via SFTP) leaves the local
    # sidecar untouched. Check both the render inputs and the file on disk.
    if not force and os.path.isfile(path):
        with _hash_lock:
            cached = _load_hashes(hash_file).get(key)
        if verify_output:
            digest = _file_digest(path)
            if digest and cached == h + ":png=" + digest:
                return path
        elif cached == h:
            return path

    if verify_output:
        tmp = f"{path}.{uuid4().hex}.tmp.png"
        try:
            render_fn(entry, tmp)
            digest = _file_digest(tmp)
            if not digest:
                raise OSError(f"Cannot read rendered character card: {tmp}")
            h += ":png=" + digest
            with _hash_lock:
                os.replace(tmp, path)
                hashes = _load_hashes(hash_file)
                hashes[key] = h
                _save_hashes(hash_file, hashes)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    else:
        path = render_fn(entry, path)
        with _hash_lock:
            hashes = _load_hashes(hash_file)
            hashes[key] = h
            _save_hashes(hash_file, hashes)
    return path


def render_character_card_if_stale(entry: dict, out_path: str | None = None, *, force=False) -> str:
    """Render when the inputs or the cached character PNG change."""
    path_fn = (lambda _: out_path) if out_path is not None else character_card_path
    return _render_if_stale(entry, _CARD_HASH_FILE, path_fn, render_character_card,
                            _character_images_state, verify_output=True, force=force)


def render_bond_card_if_stale(entry: dict, out_path: str | None = None) -> str:
    """Render a bond card if missing/stale, else return the cached path."""
    if out_path is not None:
        return _render_if_stale(entry, _BOND_CARD_HASH_FILE,
                                lambda e: out_path, render_bond_card,
                                _bond_images_state)
    return _render_if_stale(entry, _BOND_CARD_HASH_FILE,
                            bond_card_path, render_bond_card,
                            _bond_images_state)


# ── Main render ──────────────────────────────────────────────────

def render_character_card(entry: dict, out_path: str | None = None) -> str:
    """Render a character detail entry to PNG. Returns the output path."""
    color = _element_color(entry)

    # --- prepare images ------------------------------------------
    info = PngImagePlugin.PngInfo()
    portrait_path = _portrait_path(entry)
    try:
        with open(portrait_path, "rb") as f:
            portrait_bytes = f.read()
    except OSError:
        portrait_bytes = b""
    portrait = _load_scaled(portrait_path, PORTRAIT_W, source=portrait_bytes) if portrait_bytes else None
    if portrait is not None and portrait.getbbox():
        info.add_text("ark_role_id", str(entry.get("id") or ""))
        info.add_text("ark_portrait_sha256", hashlib.sha256(portrait_bytes).hexdigest())
    else:
        portrait = _placeholder(PORTRAIT_W, PORTRAIT_H, color, entry.get("name_cn", "")[:2])

    icon = _load_scaled(_icon_path(entry), ICON_SIZE, ICON_SIZE)
    if icon is None:
        icon = _placeholder(ICON_SIZE, ICON_SIZE, color, entry.get("name_cn", "")[:1])
    icon = _circle(icon, ICON_SIZE)

    skills = entry.get("skills") or []
    skill_icons = []
    for i in range(3):
        si = _load_scaled(_skill_icon_path(entry, i), SKILL_ICON, SKILL_ICON)
        if si is None:
            si = _placeholder(SKILL_ICON, SKILL_ICON, color, str(i + 1))
        skill_icons.append(_rounded(si, 10))

    # --- geometry & text pre-layout ------------------------------
    probe = ImageDraw.Draw(Image.new("RGBA", (W, 10)))
    right_x = PAD + PORTRAIT_W + GAP
    right_w = W - right_x - PAD

    name_text = entry.get("name_cn") or entry.get("title", "")
    stars = "★" * int(entry.get("stars", 0) or 0)

    meta_bits = [x for x in (entry.get("element"), entry.get("class_cn")) if x]
    if entry.get("constellation"):
        meta_bits.append(entry["constellation"])
    if entry.get("id"):
        meta_bits.append(f"ID {entry['id']}")
    meta_line = " · ".join(meta_bits)

    personal = []
    for label, key in (("身高", "height"), ("体重", "weight"),
                       ("生日", "birthday"), ("胸围", "breast"), ("上线", "release")):
        if entry.get(key):
            personal.append(f"{label} {entry[key]}")
    personal_line = " | ".join(personal)
    personal_lines = _wrap(probe, personal_line, 20, right_w) if personal_line else []

    desc_lines = _wrap(probe, entry.get("desc", ""), 22, right_w)

    stats = entry.get("stats") or {}
    stats_max = entry.get("stats_max") or {}
    stat_order = [("ATK", "攻击"), ("DEF", "防御"), ("HP", "生命"), ("SPD", "速度")]

    # discs: keep true talent level (level 3 is universally empty on seeds)
    discs_raw = entry.get("discs") or []
    discs = [(i + 1, d) for i, d in enumerate(discs_raw) if d]

    # Disc grid: the Lv3 talent ("强化技能: …") carries long mechanic text, so
    # each cell is wrapped and every row grows to fit its tallest cell. The
    # column width must stay inside the panel's inner content width (W-4*PAD);
    # the old (W-2*PAD)//3 was wider than the panel interior and overflowed.
    disc_col_w = (W - 4 * PAD) // 3
    disc_cells = [_wrap(probe, f"Lv{lv} {d}", 20, disc_col_w - 12) or [""]
                  for lv, d in discs]
    disc_row_hs = [
        max(len(c) for c in disc_cells[r:r + 3]) * _lh(20) + 8
        for r in range(0, len(disc_cells), 3)
    ]
    discs_h = sum(disc_row_hs)

    team_pot = entry.get("team_pot", "")
    self_pot = entry.get("self_pot", "")

    # Potential detail: per-tier (B→SSS) values computed from growth params —
    # deterministic, no LLM. Old caches lacking the params fall back to the
    # legacy single-line team/self display.
    pot_wrapped = []
    for line in potential_tier_lines(entry):
        pot_wrapped.extend(_wrap(probe, line, 19, W - 4 * PAD - 10))
    if pot_wrapped:
        pot_block_h = (_lh(19) + 6) + len(pot_wrapped) * (_lh(19) + 2)
    elif team_pot or self_pot:
        pot_block_h = _lh(20)
    else:
        pot_block_h = 0

    # skill columns — body is a list of (size, text, color) wrapped lines
    col_gap = GAP
    col_w = (W - 2 * PAD - 2 * col_gap) // 3
    col_text_w = col_w - 40
    skill_cols = []
    for i, sk in enumerate(skills[:3]):
        # Name sits beside the skill icon; wrap it and cap at two lines so a
        # long translated name can never push past the column edge.
        name_w = col_w - SKILL_ICON - 12 - 40
        name_lines = _wrap(probe, f"[{i + 1}] {sk.get('name') or sk.get('name_en', '')}",
                           22, name_w) or [""]
        if len(name_lines) > 2:
            cut = name_lines[1]
            while cut and probe.textlength(cut + "…", font=_font(22)) > name_w:
                cut = cut[:-1]
            name_lines = [name_lines[0], cut + "…"]
        body = []
        for ln in _wrap(probe, sk.get("des", ""), 20, col_text_w):
            body.append((20, ln, _TEXT_DIM))
        if sk.get("des2"):
            # Official pre-awakening text, with Wiki fallback for old exports.
            for ln in _wrap(probe, f"强化前: {sk['des2']}", 18, col_text_w):
                body.append((18, ln, _TEXT_FAINT))
        if sk.get("multi"):
            for raw in str(sk["multi"]).splitlines():
                if raw.strip():
                    for ln in _wrap(probe, f"倍率 {raw}", 18, col_text_w):
                        body.append((18, ln, _TEXT_DIM))
        if sk.get("burst"):
            for ln in _wrap(probe, f"Burst: {sk['burst']}", 18, col_text_w):
                body.append((18, ln, _BURST))
        skill_cols.append({
            "name_lines": name_lines,
            "meta": _skill_meta(sk),
            "body": body,
        })

    # --- heights --------------------------------------------------
    # Top band
    header_h = ICON_SIZE
    header_h += _lh(20) + 4                       # meta line
    if personal_lines:
        header_h += len(personal_lines) * _lh(20) + 4
    header_h += max(1, len(desc_lines)) * _lh(22)
    top_h = max(portrait.height, header_h)

    # Middle band (stats + discs + potential)
    band2_inner = 0
    band2_inner += _lh(24) + 14                   # title
    band2_inner += _lh(18) + _lh(26) + 4          # stats label + Lv.60 value
    if stats_max:
        band2_inner += _lh(18) + 4               # growth-ratio row
    band2_inner += 12
    band2_inner += discs_h                            # discs grid (wrapped)
    band2_inner += 6
    band2_inner += pot_block_h                        # potential tiers / legacy
    band2_h = band2_inner + 2 * PAD

    # Skill band — the name lines sit beside the icon; the meta row must clear
    # whichever is taller (the icon, or a wrapped two-line name).
    name_lines_max = max((len(c["name_lines"]) for c in skill_cols), default=1)
    skill_top_h = max(SKILL_ICON + 8, name_lines_max * _lh(22) - 2 + 6)
    skill_meta_h = _lh(18) if any(c["meta"] for c in skill_cols) else 0
    skill_body_h = max(
        (sum(_lh(s) for s, _, _ in c["body"]) for c in skill_cols), default=0
    )
    skill_inner = skill_top_h + skill_meta_h + 4 + skill_body_h
    skill_h = skill_inner + 2 * 20  # 20px vertical padding inside panel

    total_h = PAD + top_h + GAP + band2_h + GAP + skill_h + PAD

    # --- draw -----------------------------------------------------
    canvas = Image.new("RGBA", (W, total_h), _BG + (255,))
    draw = ImageDraw.Draw(canvas)

    # Top band
    y = PAD
    canvas.paste(portrait, (PAD, y), portrait)
    rx, ry = right_x, y
    canvas.paste(icon, (rx, ry), icon)
    name_x = rx + ICON_SIZE + 14
    draw.text((name_x, ry + 2), name_text, font=_font(40), fill=_TEXT)
    if stars:
        nw = _tw(draw, name_text, 40)
        draw.text((name_x + nw + 10, ry + 10), stars, font=_font(28), fill=_STAR)
    ry += ICON_SIZE + 4

    draw.text((rx, ry), meta_line, font=_font(20), fill=_TEXT_FAINT)
    ry += _lh(20) + 4

    for ln in personal_lines:
        draw.text((rx, ry), ln, font=_font(20), fill=_TEXT_DIM)
        ry += _lh(20)
    if personal_lines:
        ry += 4

    for ln in desc_lines:
        draw.text((rx, ry), ln, font=_font(22), fill=_TEXT_DIM)
        ry += _lh(22)

    y += top_h + GAP

    # Middle band
    draw.rounded_rectangle((PAD, y, PAD + (W - 2 * PAD), y + band2_h),
                           radius=16, fill=_PANEL + (255,))
    px, py = PAD + PAD, y + PAD
    draw.text((px, py), "面板(Lv.60) · 天赋 · 潜能", font=_font(24), fill=_TEXT)
    py += _lh(24) + 14

    stat_x = px
    stat_col_w = (W - 2 * PAD) // 4
    if stats_max:
        # Row 1: Lv.60 max values (large, coloured)
        for key, label in stat_order:
            draw.text((stat_x, py), label, font=_font(18), fill=_TEXT_FAINT)
            draw.text((stat_x, py + _lh(18)), str(stats_max.get(key, "")),
                      font=_font(26), fill=color)
            stat_x += stat_col_w
        py += _lh(18) + _lh(26) + 4
        # Row 2: growth ratios (small, dim)
        stat_x = px
        for key, label in stat_order:
            draw.text((stat_x, py), f"成长 {stats.get(key, '')}",
                      font=_font(18), fill=_TEXT_FAINT)
            stat_x += stat_col_w
        py += _lh(18) + 4
    else:
        for key, label in stat_order:
            draw.text((stat_x, py), label, font=_font(18), fill=_TEXT_FAINT)
            draw.text((stat_x, py + _lh(18)), str(stats.get(key, "")),
                      font=_font(26), fill=color)
            stat_x += stat_col_w
        py += _lh(18) + _lh(26) + 16

    for row_idx, row_h in enumerate(disc_row_hs):
        for c_i, cell in enumerate(disc_cells[row_idx * 3: row_idx * 3 + 3]):
            cy = py
            for ln in cell:
                draw.text((px + c_i * disc_col_w, cy), ln,
                          font=_font(20), fill=_TEXT_DIM)
                cy += _lh(20)
        py += row_h
    py += 6

    if pot_wrapped:
        draw.text((px, py), "潜能 (" + " / ".join(_POT_TIER_LABELS) + ")",
                  font=_font(19), fill=_TEXT_FAINT)
        py += _lh(19) + 6
        for ln in pot_wrapped:
            draw.text((px + 10, py), ln, font=_font(19), fill=_TEXT_DIM)
            py += _lh(19) + 2
    elif team_pot or self_pot:
        pot_parts = []
        if team_pot:
            pot_parts.append(f"团队 {team_pot}")
        if self_pot:
            pot_parts.append(f"自身 {self_pot}")
        draw.text((px, py), " / ".join(pot_parts), font=_font(20), fill=_TEXT_DIM)

    y += band2_h + GAP

    # Skill band
    for i, col in enumerate(skill_cols):
        cx = PAD + i * (col_w + col_gap)
        draw.rounded_rectangle((cx, y, cx + col_w, y + skill_h),
                               radius=16, fill=_PANEL_2 + (255,))
        ix, iy = cx + 20, y + 20
        canvas.paste(skill_icons[i], (ix, iy), skill_icons[i])
        ny = iy - 2
        for ln in col["name_lines"]:
            draw.text((ix + SKILL_ICON + 12, ny), ln, font=_font(22), fill=_TEXT)
            ny += _lh(22)
        iy = max(iy + SKILL_ICON + 8, ny + 6)
        if col["meta"]:
            draw.text((ix, iy), col["meta"], font=_font(18), fill=_TEXT_FAINT)
            iy += _lh(18)
        iy += 4
        for size, ln, fill in col["body"]:
            draw.text((ix, iy), ln, font=_font(size), fill=fill)
            iy += _lh(size)

    # footer
    draw.text((PAD, total_h - PAD + 8), "数据来源：游戏解包 + Ark Re:Code Wiki",
              font=_font(16), fill=_TEXT_FAINT)

    if out_path is None:
        out_path = character_card_path(entry)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    canvas.convert("RGB").save(out_path, "PNG", pnginfo=info)
    return out_path


# ── Bond card ─────────────────────────────────────────────────────

def _bond_rarity_cn(stars: int) -> str:
    return {5: "传说", 4: "史诗", 3: "稀有"}.get(int(stars), "")


def _bond_class_color(entry: dict) -> tuple:
    return CLASS_COLOR.get(entry.get("class_en", ""), _DEFAULT_ELEMENT_COLOR)


def _bond_icon_path(entry: dict) -> str:
    return os.path.join(_BOND_ICON_DIR, f"{entry.get('id', '')}.png")


def _bond_images_state(entry: dict) -> str:
    """Encode whether the bond head icon exists on disk (see
    ``_character_images_state``)."""
    if not entry.get("id"):
        return ""
    return "i=" + ("1" if os.path.exists(_bond_icon_path(entry)) else "0")


def render_bond_card(entry: dict, out_path: str | None = None) -> str:
    """Render a bond detail entry to PNG. Returns the output path.

    Layout (1080px wide, dark theme, adaptive height):

        ┌───────────────────────────────────────────────┐
        │  [icon]  名称 ★★★★  · 传说羁绊                  │
        │          描述 ...                              │
        ├───────────────────────────────────────────────┤
        │  类别 重装 · 星级 ★★★★★ · 攻击 9/117 · 生命 76/988│
        ├───────────────────────────────────────────────┤
        │  羁绊技能 <effect>                             │
        │  备注 <notes>                                  │
        ├───────────────────────────────────────────────┤
        │  获取方式 / 出售价格 / 经验值 / 上线时间          │
        └───────────────────────────────────────────────┘
    """
    color = _bond_class_color(entry)

    icon = _load_scaled(_bond_icon_path(entry), BOND_ICON_SIZE, BOND_ICON_SIZE)
    if icon is None:
        icon = _placeholder(BOND_ICON_SIZE, BOND_ICON_SIZE, color, entry.get("name_cn", "")[:1])
    icon = _rounded(icon, 18)

    probe = ImageDraw.Draw(Image.new("RGBA", (W, 10)))
    name_text = entry.get("name_cn") or entry.get("title", "")
    stars = int(entry.get("stars", 0) or 0)
    star_text = "★" * stars
    rarity = _bond_rarity_cn(stars)

    text_x = PAD + BOND_ICON_SIZE + 24
    text_w = W - text_x - PAD
    desc_lines = _wrap(probe, entry.get("desc", ""), 22, text_w)

    panel_inner_w = W - 2 * PAD - 2 * 28
    effect_lines = _wrap(probe, entry.get("effect", ""), 22, panel_inner_w)
    notes_lines = _wrap(probe, entry.get("notes", ""), 20, panel_inner_w)

    label_w = 130
    value_w = panel_inner_w - label_w
    obtain_lines = _wrap(probe, entry.get("obtain", ""), 20, value_w)

    # --- heights --------------------------------------------------
    header_text_h = _lh(40) + 4 + _lh(20) + 8 + max(1, len(desc_lines)) * _lh(22)
    top_h = max(BOND_ICON_SIZE, header_text_h)

    stat_h = _lh(24) + 14 + _lh(18) + _lh(26) + 8 + 2 * 28

    skill_inner = _lh(24) + 14 + max(1, len(effect_lines)) * _lh(22)
    if notes_lines:
        skill_inner += _lh(20) + 8 + len(notes_lines) * _lh(20)
    skill_h = skill_inner + 2 * 28

    bottom_rows = [("获取方式", obtain_lines)]
    if entry.get("unsellable"):
        bottom_rows.append(("出售价格", ["不可出售"]))
    else:
        sell = f"金币 +{entry.get('sell_gold', '')} · 记忆碎片 +{entry.get('sell_fragment', '')}"
        bottom_rows.append(("出售价格", [sell]))
        bottom_rows.append(("经验值", [str(entry.get('xp_value', ''))]))
    if entry.get("release"):
        bottom_rows.append(("上线时间", [entry["release"]]))

    bottom_inner = sum(max(1, len(lns)) * _lh(20) for _, lns in bottom_rows)
    bottom_inner += (len(bottom_rows) - 1) * 10
    bottom_h = bottom_inner + 2 * 28

    total_h = PAD + top_h + GAP + stat_h + GAP + skill_h + GAP + bottom_h + PAD

    # --- draw -----------------------------------------------------
    canvas = Image.new("RGBA", (W, total_h), _BG + (255,))
    draw = ImageDraw.Draw(canvas)

    # Header band
    y = PAD
    canvas.paste(icon, (PAD, y), icon)
    ry = y
    draw.text((text_x, ry), name_text, font=_font(40), fill=_TEXT)
    if star_text:
        nw = _tw(draw, name_text, 40)
        draw.text((text_x + nw + 10, ry + 10), star_text, font=_font(28), fill=_STAR)
    ry += _lh(40) + 4
    if rarity:
        draw.text((text_x, ry), f"{rarity}羁绊", font=_font(20), fill=color)
    ry += _lh(20) + 8
    for ln in desc_lines:
        draw.text((text_x, ry), ln, font=_font(22), fill=_TEXT_DIM)
        ry += _lh(22)

    y += top_h + GAP

    # Stats panel
    draw.rounded_rectangle((PAD, y, PAD + (W - 2 * PAD), y + stat_h),
                           radius=16, fill=_PANEL + (255,))
    px, py = PAD + 28, y + 28
    draw.text((px, py), "基础属性", font=_font(24), fill=_TEXT)
    py += _lh(24) + 14

    stats = [
        ("类别", entry.get("class_cn", ""), color),
        ("星级", star_text, _STAR),
        ("攻击", f"{entry.get('atk_base', '')} / {entry.get('atk_max', '')}", color),
        ("生命", f"{entry.get('hp_base', '')} / {entry.get('hp_max', '')}", color),
    ]
    stat_col_w = (W - 2 * PAD - 2 * 28) // 4
    sx = px
    for label, value, vcolor in stats:
        draw.text((sx, py), label, font=_font(18), fill=_TEXT_FAINT)
        draw.text((sx, py + _lh(18)), value, font=_font(26), fill=vcolor)
        sx += stat_col_w

    y += stat_h + GAP

    # Skill panel
    draw.rounded_rectangle((PAD, y, PAD + (W - 2 * PAD), y + skill_h),
                           radius=16, fill=_PANEL + (255,))
    px, py = PAD + 28, y + 28
    draw.text((px, py), "羁绊技能", font=_font(24), fill=_TEXT)
    py += _lh(24) + 14
    for ln in effect_lines:
        draw.text((px, py), ln, font=_font(22), fill=_TEXT_DIM)
        py += _lh(22)
    if notes_lines:
        py += _lh(20) + 8
        draw.text((px, py), "备注", font=_font(20), fill=_TEXT_FAINT)
        py += _lh(20)
        for ln in notes_lines:
            draw.text((px, py), ln, font=_font(20), fill=_TEXT_DIM)
            py += _lh(20)

    y += skill_h + GAP

    # Bottom panel
    draw.rounded_rectangle((PAD, y, PAD + (W - 2 * PAD), y + bottom_h),
                           radius=16, fill=_PANEL_2 + (255,))
    px, py = PAD + 28, y + 28
    for ri, (label, lns) in enumerate(bottom_rows):
        if not lns:
            continue
        if ri:
            py += 10
        draw.text((px, py), label, font=_font(20), fill=_TEXT_FAINT)
        vx = px + label_w
        for ln in lns:
            draw.text((vx, py), ln, font=_font(20), fill=_TEXT_DIM)
            py += _lh(20)

    draw.text((PAD, total_h - PAD + 8), "数据来源：游戏解包 + Ark Re:Code Wiki",
              font=_font(16), fill=_TEXT_FAINT)

    if out_path is None:
        out_path = bond_card_path(entry)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    canvas.convert("RGB").save(out_path, "PNG")
    return out_path


# ── Help card ─────────────────────────────────────────────────────

# Accent colours cycled across HELP.md sections (mirror the emoji colours used
# in the text help). Extra entries serve as fallback for longer docs.
_HELP_SECTION_COLORS = [
    (76, 175, 80),    # green
    (58, 140, 232),   # blue
    (122, 92, 232),   # purple
    (232, 181, 58),   # gold
    (58, 180, 200),   # cyan
    (255, 158, 74),   # burst orange
    (110, 116, 132),  # gray
    (232, 80, 58),    # red
]

_HELP_CARD_PATH = os.path.join(_CACHE_DIR, "help_card.png")


def _parse_help_md(md_path: str) -> list:
    """Parse HELP.md into ``[(section_name, [(cmd, desc), ...]), ...]``.

    ``## `` lines start a section; ``- `` lines are command rows, formatted as
    ``- `cmd` — desc`` (backticks stripped, split on the first em-dash).
    """
    sections = []
    current = None
    try:
        with open(md_path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []

    for line in lines:
        line = line.strip()
        if line.startswith("## "):
            current = (line[3:].strip(), [])
            sections.append(current)
        elif line.startswith("- ") and current is not None:
            body = line[2:].strip().replace("`", "")
            if "—" in body:
                cmd, _, desc = body.partition("—")
                # 卡片是纯图：去掉 ** 记号，否则会原样画出星号
                current[1].append((cmd.strip().replace("**", ""),
                                   desc.strip().replace("**", "")))
            else:
                current[1].append((body.replace("**", ""), ""))
    return sections


def render_help_card(md_path: str, out_path: str | None = None) -> str | None:
    """Render HELP.md as a dark-theme help/command cheat-sheet card.

    The card is derived from the markdown (``## `` sections + ``- `` rows), so
    it stays in sync with the doc ``/帮助`` sends as text. Long descriptions
    are wrapped to the canvas: the previous one-line-per-command layout drew
    straight past 1080px and silently clipped everything after it.
    """
    sections = _parse_help_md(md_path)
    if not sections:
        return None

    probe = ImageDraw.Draw(Image.new("RGBA", (W, 10)))
    title = "帮助 · 命令速查"
    subtitle = "以下命令直接由系统处理 · 发送 /功能 查看完整功能一览"

    title_h = _lh(52)
    sub_h = _lh(22)
    pill_h = _lh(24) + 20
    line_h = _lh(24)
    row_gap = 8
    indent = 24                       # 续行缩进（相对命令起始列）

    def _layout_rows(commands):
        """Each row → [(x, line_offset, text)], wrapped to the canvas width."""
        rows = []
        for cmd, desc in commands:
            if not desc:
                # 没有「—」的说明行：整段按画布宽度折行（首行顶格）
                wrapped = _wrap(probe, cmd, 24, W - PAD - indent * 2) or [""]
                rows.append(
                    [(PAD + 10, 0, wrapped[0])]
                    + [(PAD + 10 + indent, k, ln)
                       for k, ln in enumerate(wrapped[1:], 1)])
                continue

            cmd_w = _tw(probe, cmd, 24)
            desc_x = PAD + 10 + cmd_w + 18
            avail = W - PAD - desc_x
            if _tw(probe, desc, 24) <= avail:
                rows.append([(PAD + 10, 0, cmd), (desc_x, 0, desc)])
                continue

            cells = [(PAD + 10, 0, cmd)]
            if avail < 260:            # 命令本身太长：说明另起一行
                desc_x = PAD + 10 + indent
                avail = W - PAD - desc_x
                offset = 1
            else:
                offset = 0
            for k, ln in enumerate(_wrap(probe, desc, 24, avail)):
                cells.append((desc_x, offset + k, ln))
            rows.append(cells)
        return rows

    layout = [(name, _layout_rows(commands)) for name, commands in sections]

    total_h = PAD + title_h + sub_h + GAP
    for _name, rows in layout:
        total_h += pill_h + GAP // 2
        for cells in rows:
            total_h += line_h * (max(o for _x, o, _t in cells) + 1) + row_gap
        total_h += GAP
    total_h += PAD

    canvas = Image.new("RGBA", (W, total_h), _BG + (255,))
    draw = ImageDraw.Draw(canvas)

    y = PAD
    draw.text((PAD, y), title, font=_font(52), fill=_TEXT)
    y += title_h
    draw.text((PAD, y), subtitle, font=_font(22), fill=_TEXT_FAINT)
    y += sub_h + GAP

    for idx, (name, rows) in enumerate(layout):
        color = _HELP_SECTION_COLORS[idx % len(_HELP_SECTION_COLORS)]

        # section pill header
        pill_w = _tw(draw, name, 24) + 44
        draw.rounded_rectangle((PAD, y, PAD + pill_w, y + pill_h),
                               radius=pill_h // 2, fill=color + (255,))
        draw.text((PAD + 22, y + (pill_h - _lh(24)) // 2),
                  name, font=_font(24), fill=(255, 255, 255, 255))
        y += pill_h + GAP // 2

        for cells in rows:
            for x, offset, txt in cells:
                primary = (offset == 0 and x == PAD + 10)
                draw.text((x, y + offset * line_h), txt,
                          font=_font(24), fill=_TEXT if primary else _TEXT_DIM)
            y += line_h * (max(o for _x, o, _t in cells) + 1) + row_gap

        y += GAP

    if out_path is None:
        out_path = _HELP_CARD_PATH
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    canvas.convert("RGB").save(out_path, "PNG")
    return out_path


# ── Feature card ──────────────────────────────────────────────────

_FEATURE_CARD_PATH = os.path.join(_CACHE_DIR, "feature_card.png")


def _feature_tag_color(tag: str) -> tuple:
    """Colour a permission/trigger badge by its access level."""
    if "仅管理员" in tag:
        return (232, 80, 58)    # red — admin only
    if "管理员" in tag:
        return (122, 92, 232)   # purple — vip/admin
    if "所有人" in tag:
        return (76, 175, 80)    # green — everyone
    return (110, 116, 132)      # gray — trigger method etc.


def _parse_features_md(md_path: str) -> list:
    """Parse FEATURES.md feature sections into ``[(section, [(name, desc, tag)])]``.

    Stops at the ``## 直接命令一览`` section (commands are covered by HELP.md's
    card). Markdown table header/separator rows and ``### `` sub-sections are
    skipped; backticks are stripped.
    """
    sections = []
    current = None
    try:
        with open(md_path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []

    for line in lines:
        s = line.strip()
        if s.startswith("## "):
            name = s[3:].strip()
            if name == "直接命令一览":
                break
            current = (name, [])
            sections.append(current)
        elif s.startswith("### "):
            current = None
        elif s.startswith("|") and current is not None:
            cells = [c.strip().replace("`", "") for c in s.strip("|").split("|")]
            if not cells or all(c.replace("-", "").strip() == "" for c in cells):
                continue  # separator row (|---|)
            if cells[0] in ("功能", "命令", "级别", "类别"):
                continue  # header row
            name = cells[0].replace("**", "")
            desc = (cells[1] if len(cells) > 1 else "").replace("**", "")
            tag = (cells[2] if len(cells) > 2 else "").replace("**", "")
            if name:
                current[1].append((name, desc, tag))
    return sections


def render_feature_card(md_path: str, out_path: str | None = None) -> str | None:
    """Render FEATURES.md's feature overview as a dark-theme card.

    Each ``## `` section becomes a coloured pill header; each table row becomes
    a feature name + wrapped description + an optional right-aligned permission
    badge. Returns the PNG path, or ``None`` if nothing parseable was found.
    """
    sections = _parse_features_md(md_path)
    if not sections:
        return None

    probe = ImageDraw.Draw(Image.new("RGBA", (W, 10)))

    title = "功能一览"
    subtitle = "按大类分组 · 发送 /帮助 查看命令速查"

    title_h = _lh(52)
    sub_h = _lh(22)
    pill_h = _lh(24) + 20
    name_col = 200
    row_font = 24
    tag_font = 20
    row_gap = 8
    line_h = _lh(row_font)

    name_x = PAD + 10
    desc_x = name_x + name_col
    right_edge = W - PAD

    # measure + prepare wrapped rows
    render = []
    total_h = PAD + title_h + sub_h + GAP
    for idx, (sname, feats) in enumerate(sections):
        color = _HELP_SECTION_COLORS[idx % len(_HELP_SECTION_COLORS)]
        items = []
        total_h += pill_h + GAP // 2
        for name, desc, tag in feats:
            tag_w = _tw(probe, tag, tag_font) + 24 if tag else 0
            tag_color = _feature_tag_color(tag) if tag else _DEFAULT_ELEMENT_COLOR
            desc_max = right_edge - desc_x - (tag_w + 12 if tag_w else 0)
            desc_lines = _wrap(probe, desc, row_font, max(desc_max, 40)) or [""]
            items.append((name, desc_lines, tag, tag_color, tag_w))
            total_h += len(desc_lines) * line_h + row_gap
        render.append((color, sname, items))
        total_h += GAP
    total_h += PAD

    canvas = Image.new("RGBA", (W, total_h), _BG + (255,))
    draw = ImageDraw.Draw(canvas)

    y = PAD
    draw.text((PAD, y), title, font=_font(52), fill=_TEXT)
    y += title_h
    draw.text((PAD, y), subtitle, font=_font(22), fill=_TEXT_FAINT)
    y += sub_h + GAP

    for color, sname, items in render:
        # section pill header
        pill_w = _tw(draw, sname, 24) + 44
        draw.rounded_rectangle((PAD, y, PAD + pill_w, y + pill_h),
                               radius=pill_h // 2, fill=color + (255,))
        draw.text((PAD + 22, y + (pill_h - _lh(24)) // 2),
                  sname, font=_font(24), fill=(255, 255, 255, 255))
        y += pill_h + GAP // 2

        for name, desc_lines, tag, tag_color, tag_w in items:
            draw.text((name_x, y), name, font=_font(row_font), fill=_TEXT)
            for i, ln in enumerate(desc_lines):
                draw.text((desc_x, y + i * line_h), ln,
                          font=_font(row_font), fill=_TEXT_DIM)
            if tag:
                badge_h = _lh(tag_font) + 8
                badge_x = right_edge - tag_w
                badge_y = y + (line_h - badge_h) // 2
                draw.rounded_rectangle((badge_x, badge_y, right_edge, badge_y + badge_h),
                                       radius=badge_h // 2, fill=tag_color + (255,))
                draw.text((badge_x + 12, badge_y + (badge_h - _lh(tag_font)) // 2),
                          tag, font=_font(tag_font), fill=(255, 255, 255, 255))
            y += len(desc_lines) * line_h + row_gap

        y += GAP

    if out_path is None:
        out_path = _FEATURE_CARD_PATH
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    canvas.convert("RGB").save(out_path, "PNG")
    return out_path


# ── Changelog card ────────────────────────────────────────────────

_CHANGELOG_CARD_PATH = os.path.join(_CACHE_DIR, "changelog_card.png")

# 变更类型 → badge 颜色（与面板下拉/CHANGE_TYPES 一致）
_CHANGELOG_TYPE_COLORS = {
    "新增": (76, 175, 80),    # green
    "修复": (232, 80, 58),    # red
    "优化": (58, 140, 232),   # blue
    "调整": (232, 181, 58),   # gold
    "移除": (110, 116, 132),  # gray
}


def _changelog_head(entry: dict) -> str:
    """版本 pill 文案：【version】 date（缺失字段优雅降级）。"""
    version = str(entry.get("version") or "").strip()
    date = str(entry.get("date") or "").strip()
    if version and date:
        return f"【{version}】 {date}"
    if version:
        return f"【{version}】"
    if date:
        return f"【{date}】"
    return "【更新】"


def _changelog_entry_items(entry: dict) -> list:
    """把单条更新记录拆成 [(type, text), ...]（跳过空文本）。

    无结构化 changes 时回退到 note/text 字段（与 tools/changelog.py 的
    _format_entry_lines 保持一致的容错）。
    """
    items = []
    changes = entry.get("changes")
    if isinstance(changes, list) and changes:
        for ch in changes:
            if isinstance(ch, dict):
                ctype = str(ch.get("type") or "").strip()
                text = str(ch.get("text") or "").strip()
            else:
                ctype, text = "", str(ch).strip()
            if text:
                items.append((ctype, text))
    else:
        note = str(entry.get("note") or entry.get("text") or "").strip()
        for ln in note.splitlines():
            if ln.strip():
                items.append(("", ln.strip()))
    return items


def render_changelog_card(entries: list, out_path: str | None = None,
                          title: str = "更新记录",
                          site_url: str | None = None) -> str | None:
    """把更新记录渲染成暗色主题卡片图（复用 help/feature 卡的风格）。

    每条记录一个版本 pill + 若干带类型 badge 的变更行；badge 颜色按变更类型
    （新增/修复/优化/调整/移除）区分，变更文本按像素宽自动换行。返回 PNG 路径；
    entries 为空时返回 ``None``。``site_url`` 非空时作为副标题（公开站点短链）。
    """
    if not entries:
        return None

    probe = ImageDraw.Draw(Image.new("RGBA", (W, 10)))

    subtitle = site_url or "发送 /更新日志 查看历史更新"

    title_h = _lh(52)
    sub_h = _lh(22)
    pill_h = _lh(26) + 20
    row_font = 24
    badge_font = 20
    row_gap = 10
    line_h = _lh(row_font)

    badge_x = PAD + 10
    right_edge = W - PAD

    # measure + prepare wrapped rows
    render = []
    total_h = PAD + title_h + sub_h + GAP
    for idx, entry in enumerate(entries):
        head = _changelog_head(entry)
        color = _HELP_SECTION_COLORS[idx % len(_HELP_SECTION_COLORS)]
        total_h += pill_h + GAP // 2
        prepared = []
        for ctype, text in _changelog_entry_items(entry):
            if ctype:
                badge_w = _tw(probe, ctype, badge_font) + 24
                badge_color = _CHANGELOG_TYPE_COLORS.get(ctype, _DEFAULT_ELEMENT_COLOR)
                text_x = badge_x + badge_w + 14
            else:
                badge_w, badge_color, text_x = 0, None, badge_x
            lines = _wrap(probe, text, row_font, max(right_edge - text_x, 40)) or [""]
            prepared.append((ctype, badge_w, badge_color, text_x, lines))
            total_h += len(lines) * line_h + row_gap
        render.append((color, head, prepared))
        total_h += GAP
    total_h += PAD

    canvas = Image.new("RGBA", (W, total_h), _BG + (255,))
    draw = ImageDraw.Draw(canvas)

    y = PAD
    draw.text((PAD, y), title, font=_font(52), fill=_TEXT)
    y += title_h
    draw.text((PAD, y), subtitle, font=_font(22), fill=_TEXT_FAINT)
    y += sub_h + GAP

    for color, head, prepared in render:
        # version pill header
        pill_w = _tw(draw, head, 26) + 44
        draw.rounded_rectangle((PAD, y, PAD + pill_w, y + pill_h),
                               radius=pill_h // 2, fill=color + (255,))
        draw.text((PAD + 22, y + (pill_h - _lh(26)) // 2),
                  head, font=_font(26), fill=(255, 255, 255, 255))
        y += pill_h + GAP // 2

        for ctype, badge_w, badge_color, text_x, lines in prepared:
            if ctype and badge_color:
                badge_h = _lh(badge_font) + 8
                badge_y = y + (line_h - badge_h) // 2
                draw.rounded_rectangle(
                    (badge_x, badge_y, badge_x + badge_w, badge_y + badge_h),
                    radius=badge_h // 2, fill=badge_color + (255,))
                draw.text((badge_x + 12, badge_y + (badge_h - _lh(badge_font)) // 2),
                          ctype, font=_font(badge_font), fill=(255, 255, 255, 255))
            for i, ln in enumerate(lines):
                draw.text((text_x, y + i * line_h), ln,
                          font=_font(row_font), fill=_TEXT_DIM)
            y += len(lines) * line_h + row_gap

        y += GAP

    if out_path is None:
        out_path = _CHANGELOG_CARD_PATH
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    canvas.convert("RGB").save(out_path, "PNG")
    return out_path


# ── Bond 剧情场景纪念卡（P3）───────────────────────────────────────
#
# 一次性纪念卡：完成一个剧情场景后渲染并发送（Bond-System-Design.md §4.4）。
# 与 wiki 数据卡不同，它不做 hash 缓存（每个场景一生只完成一次，scenes_done
# 已防重复），直接落盘到 scene_cards/。暖玫瑰金主题，区别于元素色 wiki 卡。

_SCENE_CARD_DIR = os.path.join(_CACHE_DIR, "scene_cards")

_SCENE_ROSE = (236, 100, 130)       # 主玫瑰红
_SCENE_ROSE_DIM = (150, 62, 88)     # 暗玫瑰（描边/阴影）
_SCENE_GOLD = (240, 205, 130)       # 暖金（装饰/日期）
_SCENE_BG = (33, 26, 33)            # 暖调深色背景
_SCENE_PANEL = (44, 34, 43)         # 内嵌面板


def _draw_heart(draw: ImageDraw.ImageDraw, cx: float, cy: float,
                size: float, color: tuple, outline: tuple | None = None):
    """Draw a heart centred near (cx, cy) within a ``size``-wide box."""
    r = size / 4.0
    draw.ellipse((cx - 2 * r, cy - 1.4 * r, cx, cy + 0.6 * r), fill=color)
    draw.ellipse((cx, cy - 1.4 * r, cx + 2 * r, cy + 0.6 * r), fill=color)
    draw.polygon(
        [(cx - 2 * r + 1, cy - 0.1 * r), (cx + 2 * r - 1, cy - 0.1 * r),
         (cx, cy + 2.1 * r)],
        fill=color,
    )
    if outline:
        draw.ellipse((cx - 2 * r, cy - 1.4 * r, cx, cy + 0.6 * r), outline=outline, width=2)
        draw.ellipse((cx, cy - 1.4 * r, cx + 2 * r, cy + 0.6 * r), outline=outline, width=2)


def scene_card_path(entry: dict) -> str:
    """Stable-ish output path for a scene commemorative card."""
    char_name = str(entry.get("char_name") or "char").strip()
    scene_title = str(entry.get("scene_title") or "scene").strip()
    slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", f"{char_name}_{scene_title}")[:80]
    return os.path.join(_SCENE_CARD_DIR, f"{slug or 'scene'}.png")


def render_scene_card(entry: dict, out_path: str | None = None) -> str | None:
    """Render a bond-scene commemorative card (P3, dark rose-gold theme).

    ``entry`` keys (all optional, degrade gracefully):
        char_name    角色名（大标题）
        scene_title  场景标题（如「雨夜谈心」）
        level        达成时的好感等级（数字）
        level_title  等级称号（如「朋友」）
        date         完成日期（如「2026-10-23」）
        memento      纪念文案（可多行，自动按像素宽换行）

    Returns the PNG path. Never raises on missing fields.
    """
    char_name = str(entry.get("char_name") or "TA").strip()
    scene_title = str(entry.get("scene_title") or "共同的经历").strip()
    level = entry.get("level")
    level_title = str(entry.get("level_title") or "").strip()
    date = str(entry.get("date") or "").strip()
    memento = str(entry.get("memento") or "").strip()

    probe = ImageDraw.Draw(Image.new("RGBA", (W, 10)))

    # ── font sizes ──
    title_font = 26
    name_font = 54
    sub_font = 22
    scene_font = 38
    meta_font = 22
    body_font = 26

    # ── measure wrapped blocks ──
    memo_pad = 26
    inner_w = W - 2 * PAD - 2 * memo_pad
    memento_lines = _wrap(probe, memento, body_font, inner_w) if memento else []
    scene_max = W - 2 * PAD - 40
    scene_lines = _wrap(probe, scene_title, scene_font, scene_max) or [scene_title]

    # level pill text
    try:
        lv_txt = f"Lv{int(level)}" if level not in (None, "") else ""
    except (TypeError, ValueError):
        lv_txt = str(level).strip()
    pill_txt = f"{lv_txt} · {level_title}" if lv_txt and level_title else (lv_txt or level_title)

    heart_h = 80
    title_h = _lh(title_font)
    name_h = _lh(name_font)
    sub_h = _lh(sub_font)
    scene_line_h = _lh(scene_font)
    pill_h = _lh(meta_font) + 18
    date_h = _lh(meta_font)
    memo_line_h = _lh(body_font)

    # ── total height ──
    total_h = PAD
    total_h += heart_h + 6
    total_h += title_h + 14
    total_h += name_h + 6
    total_h += sub_h + GAP
    total_h += len(scene_lines) * scene_line_h + 18
    if pill_txt:
        total_h += pill_h + 14
    if date:
        total_h += date_h + GAP
    if memento_lines:
        total_h += 2 * memo_pad + len(memento_lines) * memo_line_h + GAP
    total_h += PAD

    canvas = Image.new("RGBA", (W, total_h), _SCENE_BG + (255,))
    draw = ImageDraw.Draw(canvas)

    # outer decorative border
    draw.rounded_rectangle((10, 10, W - 11, total_h - 11), radius=26,
                           outline=_SCENE_ROSE_DIM + (255,), width=3)

    def center_text(y: float, text: str, size: int, fill: tuple) -> float:
        x = (W - _tw(draw, text, size)) / 2
        draw.text((x, y), text, font=_font(size), fill=fill + (255,))
        return y + _lh(size)

    y = PAD + 4
    # heart ornament (centred)
    _draw_heart(draw, W / 2, y + heart_h / 2 - 6, 64, _SCENE_ROSE + (255,))
    y += heart_h + 6

    y = center_text(y, "羁 绊 纪 念 卡", title_font, _SCENE_GOLD)
    y += 14
    y = center_text(y, char_name, name_font, _TEXT)
    y += 6
    y = center_text(y, "与你共同走过的一段时光", sub_font, _TEXT_FAINT)
    y += GAP

    # scene title (large, rose; wraps if long)
    for ln in scene_lines:
        x = (W - _tw(draw, ln, scene_font)) / 2
        draw.text((x, y), ln, font=_font(scene_font), fill=_SCENE_ROSE + (255,))
        y += scene_line_h
    y += 18

    # level pill
    if pill_txt:
        pill_w = _tw(draw, pill_txt, meta_font) + 44
        px = (W - pill_w) / 2
        draw.rounded_rectangle((px, y, px + pill_w, y + pill_h), radius=pill_h // 2,
                               fill=_SCENE_ROSE_DIM + (255,))
        draw.text((px + 22, y + (pill_h - _lh(meta_font)) // 2),
                  pill_txt, font=_font(meta_font), fill=_SCENE_GOLD + (255,))
        y += pill_h + 14

    # date
    if date:
        y = center_text(y, f"— {date} —", meta_font, _TEXT_FAINT)
        y += GAP

    # memento panel
    if memento_lines:
        panel_x = PAD
        panel_w = W - 2 * PAD
        panel_h = 2 * memo_pad + len(memento_lines) * memo_line_h
        draw.rounded_rectangle((panel_x, y, panel_x + panel_w, y + panel_h),
                               radius=16, fill=_SCENE_PANEL + (255,))
        ty = y + memo_pad
        for ln in memento_lines:
            draw.text((panel_x + memo_pad, ty), ln, font=_font(body_font),
                      fill=_TEXT_DIM + (255,))
            ty += memo_line_h
        y += panel_h + GAP

    if out_path is None:
        out_path = scene_card_path(entry)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    canvas.convert("RGB").save(out_path, "PNG")
    return out_path
