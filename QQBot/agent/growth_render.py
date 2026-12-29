"""Render public badge walls, personal collections and group rankings."""
import hashlib
import io
import math
import os
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from . import group_growth as growth

BASE = "#11182A"
PANEL = "#1C2840"
RIM = "#485775"
INK = "#F5F6FA"
MUTED = "#B6C5DC"
PROFILE_RENDER_STYLE = 4
PROFILE_ART = Path(__file__).resolve().parents[1] / "config" / "profile_art"
PROFILE_NAME_CARDS = {"default": PROFILE_ART / "namecards" / "default.webp"}
METALS = {
    "checkin": ("#C5EFF4", "#488897", "#284A5A"),
    "earned": ("#FFE3A0", "#C58634", "#704422"),
    "rare": ("#E6CEFF", "#8462C1", "#453377"),
    "art": ("#BDEED3", "#3E9E81", "#245B63"),
}


def font(size):
    from tools.card_renderer import _font
    return _font(size)


def caption(draw, at, text, size, width, *, color=INK, anchor=None):
    face = font(size)
    if draw.textlength(text, font=face) > width:
        while text and draw.textlength(text + "…", font=face) > width:
            text = text[:-1]
        text += "…"
    draw.text(at, text, font=face, fill=color, anchor=anchor)


def save_png(image, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temp = Path(temporary.name)
        try:
            image.save(temporary, format="PNG", optimize=True)
            temporary.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def avatar_image(root, url, name, size):
    canvas = Image.new("RGB", (size, size), "#344561")
    if url:
        cache = root / "growth_avatars" / (hashlib.sha256(url.encode()).hexdigest() + ".png")
        try:
            if not cache.is_file():
                parsed = urlsplit(url)
                host = parsed.hostname or ""
                if (parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.username
                        or not any(host == domain or host.endswith("." + domain)
                                   for domain in ("qlogo.cn", "qq.com", "gtimg.cn"))):
                    raise ValueError("unsupported avatar origin")
                with httpx.Client(timeout=3, follow_redirects=False, trust_env=False) as client:
                    with client.stream("GET", url) as response:
                        response.raise_for_status()
                        data = bytearray()
                        for chunk in response.iter_bytes():
                            data.extend(chunk)
                            if len(data) > 2 * 1024 * 1024:
                                raise ValueError("avatar exceeds limit")
                with Image.open(io.BytesIO(data)) as original:
                    if original.width * original.height > 4_000_000:
                        raise ValueError("avatar exceeds dimensions")
                    save_png(ImageOps.fit(original.convert("RGB"), (160, 160)), cache)
            with Image.open(cache) as source:
                canvas = ImageOps.fit(source.convert("RGB"), (size, size))
            return canvas
        except (ValueError, OSError, Image.DecompressionBombError, httpx.HTTPError):
            pass
    label = name[:1] or "群"
    ImageDraw.Draw(canvas).text((size / 2, size / 2), label, fill=INK, font=font(size // 2), anchor="mm")
    return canvas


def paste_avatar(image, root, url, name, xy, size):
    portrait = avatar_image(root, url, name, size)
    mask = Image.new("L", portrait.size)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    image.paste(portrait, xy, mask)


def _draw_badge_fallback(draw, x, y, key):
    light, main, shadow = METALS[key]
    ring = [(x + math.cos(i * math.pi / 4) * 53, y + math.sin(i * math.pi / 4) * 53) for i in range(8)]
    draw.polygon([(a, b + 5) for a, b in ring], fill="#101A28")
    draw.polygon(ring, fill=shadow, outline=light, width=3)
    draw.ellipse((x - 37, y - 37, x + 37, y + 37), fill=main, outline=light, width=2)
    draw.arc((x - 46, y - 46, x + 46, y + 46), 197, 313, fill=light, width=2)
    if key == "checkin":
        draw.rounded_rectangle((x-22,y-20,x+22,y+21), radius=5, outline=light, width=4)
        draw.line((x-20,y-8,x+20,y-8), fill=light, width=4)
        draw.line((x-11,y+5,x-3,y+12,x+13,y-2), fill=light, width=4)
    elif key == "earned":
        draw.ellipse((x-15,y-22,x+15,y+22), outline=light, width=4)
        draw.arc((x-28,y-14,x+28,y+14), 3, 329, fill=light, width=3)
    elif key == "rare":
        draw.polygon([(x,y-26),(x+22,y),(x,y+26),(x-22,y)], outline=light, width=4)
        draw.line((x-10,y,x+10,y), fill=light, width=4)
        draw.line((x,y-10,x,y+10), fill=light, width=4)
    else:
        draw.rounded_rectangle((x-24,y-19,x+24,y+19), radius=3, outline=light, width=4)
        draw.line((x-19,y+12,x-7,y+2,x+1,y+9,x+11,y-3,x+19,y+10), fill=light, width=3)
        draw.ellipse((x-13,y-11,x-7,y-5), fill=light)


def _profile_background(path, size, color):
    try:
        with Image.open(path) as image:
            return ImageOps.fit(image.convert("RGB"), size)
    except (OSError, ValueError):
        return Image.new("RGB", size, color)


def _wood_frame(draw, box, width):
    left, top, right, bottom = box
    x1, y1, x2, y2 = left + width, top + width, right - width, bottom - width
    draw.rectangle(box, fill="#352923", outline="#1C1718", width=2)
    draw.polygon(((left + 2, top + 2), (right - 2, top + 2), (x2, y1), (x1, y1)), fill="#79604B")
    draw.polygon(((left + 2, top + 2), (x1, y1), (x1, y2), (left + 2, bottom - 2)), fill="#665041")
    draw.polygon(((left + 2, bottom - 2), (x1, y2), (x2, y2), (right - 2, bottom - 2)), fill="#49362E")
    draw.rectangle((left + 5, top + 5, right - 5, bottom - 5), outline="#A2825D", width=1)
    draw.rectangle((x1 - 2, y1 - 2, x2 + 2, y2 + 2), outline="#251D1B", width=3)
    return x1, y1, x2, y2


def _profile_name_card(canvas, draw, root, profile):
    box = (64, 46, 1376, 222)
    selected = PROFILE_NAME_CARDS.get(profile.get("name_card"), PROFILE_NAME_CARDS["default"])
    size = (box[2] - box[0] + 1, box[3] - box[1] + 1)
    with _profile_background(selected, size, "#142836") as card, Image.new("L", size) as mask:
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=23, fill=255)
        canvas.paste(card, box[:2], mask)
    draw.rounded_rectangle(box, radius=23, outline="#967851", width=2)
    draw.ellipse((87, 72, 211, 196), fill="#14252D", outline="#AC8D63", width=2)
    name = profile["name"] or "群成员"
    paste_avatar(canvas, root, profile["avatar"], name, (94, 79), 110)
    caption(draw, (235, 81), name, 53, 810)
    for i, (key, name) in enumerate(growth.STAT_NAMES.items()):
        label = profile.get("stat_labels", {}).get(key, name + " --")
        caption(draw, (238 + 276 * i, 154), label, 25, 260, color="#E4D9C3")
    draw.rounded_rectangle((1080, 97, 1339, 171), radius=13, fill="#0F222B", outline="#715C43", width=1)
    caption(draw, (1318, 115), f"{profile.get('wallet_label', '--')} 群币", 36, 220, color="#F5D699", anchor="ra")


def _profile_badge(canvas, draw, x, y, key):
    path = PROFILE_ART / "badges" / f"{key}.png"
    try:
        with Image.open(path) as asset, asset.convert("RGBA") as rgba:
            with rgba.resize((128, 128), Image.Resampling.LANCZOS) as icon:
                canvas.paste(icon, (x - 64, y - 64), icon)
    except (OSError, ValueError, Image.DecompressionBombError):
        _draw_badge_fallback(draw, x, y, key)


def _profile_badges(canvas, draw, profile):
    box = (64, 325, 866, 1001)
    draw.rectangle(_wood_frame(draw, box, 20), fill="#263B46", outline="#B09365", width=1)
    for x in (337, 593):
        draw.line((x, 364, x, 963), fill="#3D5055")
    for y in (559, 768):
        draw.line((102, y, 828, y), fill="#3D5055")
    for i in range(9):
        x = 209 + (i % 3) * 256
        y = 421 + (i // 3) * 209
        key = profile["badges_layout"][i] if i < len(profile["badges_layout"]) else None
        if key in growth.BADGES and key in profile["badges"]:
            _profile_badge(canvas, draw, x, y, key)
            date = datetime.fromtimestamp(profile["badges"][key], growth.LOCAL_TIME).strftime("%Y.%m.%d")
            caption(draw, (x, y + 78), growth.BADGES[key][0], 30, 228, anchor="mm")
            caption(draw, (x, y + 114), date, 25, 224, color="#C2CCCE", anchor="mm")
        else:
            draw.ellipse((x - 45, y - 45, x + 45, y + 45), outline="#526069", width=2)
            draw.ellipse((x - 5, y - 5, x + 5, y + 5), fill="#849095", outline="#B0AD9E", width=1)


def _profile_portrait(canvas, draw, picture):
    draw.line(((1030, 352), (1153, 309), (1276, 352)), fill="#9A8466", width=3)
    draw.ellipse((1148, 304, 1158, 314), fill="#C8AC7D", outline="#504137")
    inset = _wood_frame(draw, (930, 346, 1376, 1001), 20)
    draw.rectangle(inset, fill="#4A4740", outline="#A79268", width=1)
    x, y, width, height = 966, 395, 374, 561
    draw.rectangle((x - 2, y - 2, x + width + 1, y + height + 1), fill="#232A2B", outline="#978465")
    if not picture:
        return
    path, placement, focus = picture
    try:
        with Image.open(path) as source, source.convert("RGBA") as art:
            size = (width, height)
            fitted = (ImageOps.fit(art, size, centering=tuple(focus)) if placement == "裁切" else
                      ImageOps.pad(art, size, color=(0, 0, 0, 0)))
            with fitted:
                canvas.paste(fitted, (x, y), fitted.getchannel("A"))
    except (OSError, ValueError, Image.DecompressionBombError):
        pass


def profile_image(root, profile, picture):
    canvas = _profile_background(PROFILE_ART / "wall.webp", (1440, 1080), "#1C303B")
    with Image.new("L", canvas.size) as shadow:
        draw = ImageDraw.Draw(shadow)
        draw.rounded_rectangle((70, 55, 1382, 236), radius=23, fill=123)
        draw.rectangle((70, 332, 877, 1015), fill=155)
        draw.rectangle((938, 354, 1387, 1015), fill=160)
        with shadow.filter(ImageFilter.GaussianBlur(13)) as blurred:
            canvas.paste("#061015", (0, 0, *canvas.size), blurred)
    draw = ImageDraw.Draw(canvas)
    _profile_name_card(canvas, draw, root, profile)
    caption(draw, (67, 257), "纪念徽章", 36, 410, color="#F6EEE1")
    shown = sum(key in profile["badges"] for key in profile["badges_layout"][:9])
    caption(draw, (862, 264), f"{shown} / 9", 29, 100, color="#DCC5A0", anchor="ra")
    caption(draw, (930, 257), "立绘展区", 36, 400, color="#F6EEE1")
    _profile_badges(canvas, draw, profile)
    _profile_portrait(canvas, draw, picture)
    return canvas


_ELEMENT_INK = {"光": "#F4D78B", "暗": "#D9B7FF", "水": "#90CEFF", "火": "#FFAA95", "木": "#A5E5C2"}


def _collection_portrait(card, icon, art, size):
    portrait = Image.new("RGB", (size, size), "#293956")
    for path, vertical_focus in ((icon, 0.5), (art, 0.16)):
        if path is None:
            continue
        try:
            with Image.open(path) as source:
                with ImageOps.fit(source.convert("RGBA"), portrait.size,
                                  centering=(0.5, vertical_focus)) as cropped:
                    portrait.paste(cropped, mask=cropped.getchannel("A"))
                return portrait
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    caption(ImageDraw.Draw(portrait), (size // 2, size // 2), card["name"][:1], 46, size, anchor="mm")
    return portrait


def collection_image(section, page, pages, characters, bonds):
    """Draw star tiers from already sorted cards, with text-only bond rows."""
    from itertools import groupby

    tiers = [(rarity, list(rows)) for rarity, rows in groupby(characters, key=lambda row: row[0]["rarity"])]
    gap, column, row_height = 16, 438, 144
    height = 146 + sum(48 + ((len(rows) + 1) // 2) * row_height + gap for _, rows in tiers)
    if bonds:
        height += 48 + ((len(bonds) + 1) // 2) * 74 + gap
    canvas = Image.new("RGB", (960, height + 12), BASE)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((34, 30, 926, 120), radius=21, fill=PANEL, outline=RIM, width=1)
    caption(draw, (58, 46), "我的仓库", 40, 480)
    caption(draw, (900, 57), f"{section}  ·  {page}/{pages} 页", 28, 315, color=MUTED, anchor="ra")
    y = 146
    for rarity, rows in tiers:
        caption(draw, (34, y), f"{rarity} 星角色", 29, 410, color="#FFE3A0")
        y += 48
        for index, (card, element, icon, art) in enumerate(rows):
            x = 34 + (index % 2) * (column + gap)
            top = y + (index // 2) * row_height
            draw.rounded_rectangle((x, top, x + column, top + 132), radius=17, fill=PANEL, outline=RIM, width=1)
            with _collection_portrait(card, icon, art, 108) as portrait:
                canvas.paste(portrait, (x + 12, top + 12))
            caption(draw, (x + 139, top + 22), card["name"], 31, 282)
            label = element or "未知属性"
            caption(draw, (x + 140, top + 80), label, 24, 180, color=_ELEMENT_INK.get(element, MUTED))
            caption(draw, (x + column - 17, top + 80), f"×{card['count']}", 25, 103, color=INK, anchor="ra")
        y += ((len(rows) + 1) // 2) * row_height + gap
    if bonds:
        caption(draw, (34, y), "羁绊", 29, 410, color=MUTED)
        y += 48
        for index, card in enumerate(bonds):
            x = 34 + (index % 2) * (column + gap)
            top = y + (index // 2) * 74
            draw.rounded_rectangle((x, top, x + column, top + 62), radius=13, fill=PANEL)
            caption(draw, (x + 16, top + 12), card["name"], 28, 283)
            caption(draw, (x + column - 17, top + 16), f"{card['rarity']} 星 · ×{card['count']}", 23, 118,
                    color=MUTED, anchor="ra")
    return canvas



def ranking_image(root, title, rows):
    canvas = Image.new("RGB", (1040, 132 + 103 * len(rows)), BASE)
    d = ImageDraw.Draw(canvas)
    caption(d, (48, 35), title, 45, 950)
    for index, (number, name, avatar, score) in enumerate(rows):
        y = 112 + 103 * index
        d.rounded_rectangle((32, y, 1008, y + 89), radius=14, fill=PANEL)
        caption(d, (58, y + 23), str(number), 29, 85, color="#FFE3A0")
        paste_avatar(canvas, root, avatar, name, (148, y + 13), 63)
        caption(d, (234, y + 21), name, 34, 400)
        caption(d, (983, y + 24), str(score), 26, 338, color=MUTED, anchor="ra")
    return canvas

