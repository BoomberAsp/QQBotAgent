"""Dimensions shared by the group image preview, reservation and provider call."""

import re


DEFAULT_SIZE = "1024*1536"
RATIO_SIZES = {
    "1:1": "1024*1024",
    "2:3": DEFAULT_SIZE,
    "3:2": "1536*1024",
    "3:4": "1152*1536",
    "4:3": "1536*1152",
    "9:16": "864*1536",
    "16:9": "1536*864",
}
_OPTION = re.compile(r"(?<![^\s，,。；;])(?:尺寸|比例)[ \t]*[=＝:：][ \t]*([^\s，,。；;]*)(?:[，,。；;])?")


def normalize_size(raw):
    value = raw.strip().lower().replace("：", ":")
    if value in {"自动", "auto"}:
        return ""
    if value in RATIO_SIZES:
        return RATIO_SIZES[value]
    match = re.fullmatch(r"([0-9]{3,4})\s*[*x×]\s*([0-9]{3,4})", value)
    if not match:
        raise ValueError("尺寸可填 1:1、2:3、3:2、3:4、4:3、9:16、16:9、自动，或宽x高（如 1536x1024）")
    width, height = map(int, match.groups())
    # Common output range for both Qwen Image 3.0 and Wan 2.7 image editing.
    if (min(width, height) < 256 or max(width, height) > 5000
            or not 768**2 <= width * height <= 2048**2 or max(width, height) > 8 * min(width, height)):
        raise ValueError("尺寸超出生图范围。宽高各需在 256 到 5000 像素之间，总像素需在 768² 到 2048² 之间，长边最多为短边的 8 倍")
    return f"{width}*{height}"


def extract_size(text, *, default=DEFAULT_SIZE):
    """Separate the explicit option from the free-form description before expansion."""
    options = list(_OPTION.finditer(text))
    if not options:
        return text.strip(), default
    if len(options) != 1:
        raise ValueError("每次预览可指定一个生图尺寸")
    option = options[0]
    description = (text[:option.start()].rstrip() + " " + text[option.end():].lstrip()).strip()
    return description, normalize_size(option[1])


def display_size(size):
    return size.replace("*", " × ") if size else "自动（由模型决定）"
