"""Source constraints for one web image request."""
import re
from urllib.parse import urlsplit

from lib.media_download import valid_domain

SITE_NAME_PATTERN = r"(?i:pixiv(?:\.net)?|[a-z0-9-]+(?:\.[a-z0-9-]+)+)"
_SITE_TOKEN = re.compile(r"(?<![\w-])site:([a-z0-9.-]+)(?![a-z0-9.:-])", re.I)
_NAMED_SOURCE = re.compile(
    rf"(?:在|去|从|到)\s*(?P<prefix>{SITE_NAME_PATTERN})"
    r"(?=\s*(?:上|里|站内|官网|找|搜|查))|"
    rf"(?<![a-z0-9_.-])(?P<suffix>{SITE_NAME_PATTERN})\s*"
    r"(?:站内|上(?=\s*[找搜查])|的(?:原图|原作))",
    re.I,
)


def normalize_site(site):
    if not isinstance(site, str):
        raise ValueError("来源必须是域名")
    site = site.strip().lower().rstrip(".")
    if site in {"pixiv", "www.pixiv.net"}:
        return "pixiv.net"
    if "." not in site or not valid_domain(site) or site.rsplit(".", 1)[-1].isdigit():
        raise ValueError("来源必须是公网网站域名")
    return site


def requested_site(text):
    explicit = _SITE_TOKEN.search(text)
    if explicit:
        try:
            return normalize_site(explicit[1])
        except ValueError:
            return ""
    for match in _NAMED_SOURCE.finditer(text):
        if re.search(r"(?:别|不要|不用|不必|不在|不去)\s*$", text[:match.start()]):
            continue
        try:
            return normalize_site(match["prefix"] or match["suffix"])
        except ValueError:
            continue
    return ""


def site_keywords(query, site):
    words = _SITE_TOKEN.sub("", query).strip()
    if site == "pixiv.net":
        words = re.sub(r"(?<![a-z0-9.])pixiv(?:\.net)?(?![a-z0-9.])", "", words, flags=re.I)
    return words.strip()


def search_terms(query, site):
    if not site:
        return query.strip()[:300]
    return ("site:" + site + " " + site_keywords(query, site))[:300].rstrip()


def public_title(value):
    return re.sub(r"(?i)(?:https?://|www\.)[^\s<>]+", "[链接]", str(value or ""))[:120]


def host(url):
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except (AttributeError, TypeError, ValueError):
        return ""


def on_site(url, site):
    name = host(url)
    return name == site or name.endswith("." + site)


def permits(site, source="", image=""):
    if not site:
        return True
    if source and not on_site(source, site):
        return False
    if not image:
        return bool(source)
    if site == "pixiv.net":
        return on_site(image, site) or on_site(image, "pximg.net")
    # Other sites may publish their images on a separate CDN.
    return bool(source) or on_site(image, site)


def is_source_page(url):
    if not on_site(url, "pixiv.net"):
        return False
    path = urlsplit(url).path
    return (host(url) == "embed.pixiv.net" or path == "/member_illust.php"
            or bool(re.search(r"/artworks/\d+(?:/|$)", path)))
