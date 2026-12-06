"""Renders the public badge wall and group ranking images."""
import hashlib
import io
import math
import os
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageDraw, ImageOps

from . import group_growth as growth

BASE = "#11182A"
PANEL = "#1C2840"
RIM = "#485775"
INK = "#F5F6FA"
MUTED = "#B6C5DC"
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


def badge(draw, x, y, key):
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


def profile_image(root, profile, pictures):
    canvas = Image.new("RGB", (1440, 1080), BASE)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle((36, 34, 1404, 1046), radius=38, fill=BASE, outline=RIM, width=2)
    d.rounded_rectangle((64, 62, 1376, 228), radius=26, fill=PANEL)
    name = profile["name"] or "群成员"
    paste_avatar(canvas, root, profile["avatar"], name, (92, 91), 108)
    caption(d, (225, 101), name, 54, 800)
    caption(d, (226, 174), "群主页", 29, 760, color=MUTED)
    caption(d, (1342, 116), f"{profile['balance']} 群币", 38, 320, color="#FFE3A0", anchor="ra")
    caption(d, (67, 270), "纪念徽章", 35, 420)
    caption(d, (944, 270), "立绘展区", 35, 400)
    for i in range(9):
        x, y = 64 + (i % 3) * 276, 328 + (i // 3) * 226
        d.rounded_rectangle((x, y, x + 252, y + 202), radius=20, fill=PANEL, outline=RIM, width=2)
        key = profile["badges_layout"][i] if i < len(profile["badges_layout"]) else None
        if key in profile["badges"]:
            badge(d, x + 126, y + 67, key)
            date = datetime.fromtimestamp(profile["badges"][key], growth.LOCAL_TIME).strftime("%Y.%m.%d")
            caption(d, (x + 126, y + 140), growth.BADGES[key][0], 32, 224, anchor="mm")
            caption(d, (x + 126, y + 178), date, 27, 224, color=MUTED, anchor="mm")
    frame = ((944, 341, 320, 480), (1281, 341, 96, 144), (1281, 504, 96, 144))
    for (x, y, w, h), pic in zip(frame, pictures):
        d.rounded_rectangle((x - 3, y - 3, x + w + 3, y + h + 3), radius=6, fill=PANEL, outline=RIM, width=2)
        if pic is not None:
            path, placement, focus = pic
            try:
                with Image.open(path) as source:
                    src = source.convert("RGB")
                    fit = (w, h)
                    image = (ImageOps.fit(src, fit, centering=tuple(focus)) if placement == "裁切" else
                             ImageOps.pad(src, fit, color=PANEL))
                    canvas.paste(image, (x, y))
            except (OSError, ValueError):
                pass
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

