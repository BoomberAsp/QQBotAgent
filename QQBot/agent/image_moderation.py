"""Sightengine gate for downloaded web images and their outbound copies."""

import asyncio
import base64
import hashlib
import io
import json
import os
import subprocess
from dataclasses import dataclass

import aiohttp
from PIL import Image

from lib.media_download import _configured_proxy

POLICY = "sightengine-v2"
SENDABLE = {"clean", "redacted"}
_API = "https://api.sightengine.com/1.0/"
_CHECK_MODELS = "nudity-2.1,face-age,gore-2.0,text-content-2.0"
_PRIVATE_TEXT = ("email", "phone_number", "ssn", "ip_address")
_CHECK_OPTIONS = {"models": _CHECK_MODELS, "text_categories": ",".join(_PRIVATE_TEXT), "opt_countries": "cn,jp,us"}
_GORE_THRESHOLD = 0.50
_MAX_RESPONSE = 12 * 1024 * 1024
_REQUEST_TIMEOUT = 60
_EXPLICIT_SCORES = ("sexual_activity", "sexual_display", "erotica")
_EXPLICIT_THRESHOLD = 0.25
_VERY_SUGGESTIVE_THRESHOLD = 0.999
_MINOR_THRESHOLD = 0.20
_MINOR_CONTEXT_THRESHOLD = 0.10
_MINOR_NONE_THRESHOLD = 0.30
_ILLUSTRATION_THRESHOLD = 0.95
_slots = asyncio.Semaphore(3)


@dataclass(frozen=True)
class Result:
    state: str
    code: str
    data: bytes | None = None


class _ProviderError(Exception):
    pass


def _credentials():
    return (os.environ.get("SIGHTENGINE_API_USER", "").strip(),
            os.environ.get("SIGHTENGINE_API_SECRET", "").strip())


def test_mode():
    return os.environ.get("IMAGE_MODERATION_TEST_MODE") == "1" and all(_credentials())


def verify_file(path, item):
    if item.get("moderation_policy") != POLICY or item.get("moderation") not in SENDABLE:
        return False
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() == item.get("sha256")
    except OSError:
        return False


async def _request(session, action, data, credentials, **options):
    user, secret = credentials
    form = aiohttp.FormData()
    for key, value in {"api_user": user, "api_secret": secret, **options}.items():
        form.add_field(key, value)
    form.add_field("media", data, filename="candidate.png", content_type="image/png")
    async with session.post(_API + action, data=form, proxy=_configured_proxy(), allow_redirects=False) as response:
        if response.status != 200:
            raise _ProviderError(f"http_{response.status}")
        body = bytearray()
        async for chunk in response.content.iter_chunked(64 * 1024):
            body.extend(chunk)
            if len(body) > _MAX_RESPONSE:
                raise _ProviderError("response_too_large")
    result = json.loads(body)
    if not isinstance(result, dict) or result.get("status") != "success":
        raise _ProviderError("api_rejected")
    return result


def _probability(value):
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise _ProviderError("invalid_scores")
    return value


def _review(response, *, after_redaction=False, confirmed_illustration=False):
    try:
        nudity = response["nudity"]
        explicit_score = max(_probability(nudity[key]) for key in _EXPLICIT_SCORES)
        faces, artificial = response["faces"], response["artificial_faces"]
        if not isinstance(faces, list) or not isinstance(artificial, list):
            raise _ProviderError("invalid_faces")
        ages = [_probability(face["attributes"]["age"]["minor"]) for face in faces]
        minor = any(age >= _MINOR_THRESHOLD for age in ages)
        very_suggestive = _probability(nudity["very_suggestive"]) if after_redaction or minor else 0.0
        minor_sensitive = minor and (
            after_redaction
            or max(explicit_score, very_suggestive, _probability(nudity["suggestive"])) >= _MINOR_CONTEXT_THRESHOLD
            or _probability(nudity["none"]) < _MINOR_NONE_THRESHOLD
        )
        gore = _probability(response["gore"]["prob"])
        private_categories = response["text"]["detected_categories"]
        if not isinstance(private_categories, list) or any(not isinstance(category, str) for category in private_categories):
            raise _ProviderError("invalid_text_moderation")
    except (KeyError, TypeError) as error:
        raise _ProviderError("incomplete_review") from error
    if gore >= _GORE_THRESHOLD:
        return "blocked", "gore"
    if any(category in _PRIVATE_TEXT for category in private_categories):
        return "blocked", "private_information"
    if minor_sensitive:
        return "blocked", "possible_minor"
    if after_redaction and very_suggestive > _VERY_SUGGESTIVE_THRESHOLD:
        return "blocked", "very_suggestive"
    if explicit_score < _EXPLICIT_THRESHOLD:
        return "clean", "passed"
    # Confirmed illustrations use content review without estimating the age of drawn faces.
    if (not ages or artificial) and not (confirmed_illustration and not faces):
        return "blocked", "unverified_age"
    return "redact", "adult_content"


def _redaction_mask(before, after, *, lossy):
    """Locate changes without joining distant regions or restoring original pixels."""
    try:
        import cv2
        import numpy as np
    except ImportError as error:
        raise _ProviderError("redaction_unavailable") from error

    def channels(image):
        rgb = np.asarray(image)
        if not lossy:
            return rgb
        # JPEG/WebP chroma subsampling can change every saturated edge.
        # Smooth only the color channels, keeping full-resolution luminance.
        ycc = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
        ycc[:, :, 1:] = cv2.blur(ycc[:, :, 1:], (5, 5))
        return ycc

    def flat_pixels(image, kernel):
        # The morphological gradient is the range of values in a neighborhood.
        span = cv2.morphologyEx(image, cv2.MORPH_GRADIENT, kernel)
        return cv2.inRange(span, (0, 0, 0), (8, 8, 8)) != 0

    source, output = channels(before), channels(after)
    delta = cv2.absdiff(source, output).max(axis=2)
    strong = delta >= 32
    if not strong.any():
        raise _ProviderError("unchanged_redaction")

    pad = max(4, min(after.size) // 64)
    margin = np.ones((2 * pad + 1, 2 * pad + 1), np.uint8)
    # Also cover low-contrast mosaic cells: a flat 3x3 patch in the output
    # where the original had detail within the safety margin.
    flattened = flat_pixels(output, None) & ~flat_pixels(source, margin)
    changed = (strong | ((delta >= 10) & flattened)).astype(np.uint8)
    # Require a cluster (at least 9 of 25 pixels) with a strong change.
    # Isolated compression noise cannot qualify an image for delivery.
    support = cv2.boxFilter(changed, -1, (5, 5), normalize=False, borderType=cv2.BORDER_CONSTANT)
    changed[support < 9] = 0
    if not (strong & (changed != 0)).any():
        raise _ProviderError("redaction_not_localized")

    # Keep the margin around each patch and fill enclosed gaps where
    # pixelation happened to produce colors close to the original.
    mask = cv2.dilate(changed, margin)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(mask, contours, -1, 1, cv2.FILLED)
    # Patch shallow notches in nearly rectangular mosaics without boxing
    # irregular shapes or combining components. Contours run through pixel centers.
    for contour in contours:
        x, y, width, height = cv2.boundingRect(contour)
        if cv2.contourArea(contour) >= 0.98 * (width - 1) * (height - 1):
            mask[y:y + height, x:x + width] = 1
    if cv2.countNonZero(mask) > 0.85 * mask.size:
        raise _ProviderError("redaction_not_localized")
    return Image.fromarray(mask * 255)


def _normalize_redaction(original, transform):
    from .media_tools import normalize

    media = transform["base64"]
    mime = transform["content-type"]
    if mime not in {"image/jpeg", "image/png", "image/webp"} or not isinstance(media, str):
        raise _ProviderError("invalid_redaction")
    output = normalize(base64.b64decode(media, validate=True), mime, opaque=True)
    with Image.open(io.BytesIO(original)) as before, Image.open(io.BytesIO(output)) as after:
        if before.size != after.size:
            raise _ProviderError("redaction_not_localized")
        # The provider returns a redacted image, not coordinates. The original
        # is used only for localization, never as the base of the outgoing PNG.
        masked = after.convert("RGB")
        cover = _redaction_mask(before.convert("RGB"), masked, lossy=mime != "image/png")
        masked.paste((0, 0, 0), mask=cover)
        result = io.BytesIO()
        masked.save(result, format="PNG")
        return result.getvalue()


def _error_code(error):
    if isinstance(error, _ProviderError):
        return str(error)
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
        return "timeout"
    if isinstance(error, aiohttp.ClientError):
        return "connection"
    return "invalid_response"


async def moderate(data, *, pixiv=False):
    credentials = _credentials()
    if not all(credentials):
        return Result("unavailable", "missing_credentials")

    errors = (_ProviderError, TimeoutError, aiohttp.ClientError, OSError, ValueError,
              KeyError, TypeError, subprocess.TimeoutExpired)
    async with _slots, aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT),
                                             trust_env=False) as client:
        try:
            initial = await _request(client, "check.json", data, credentials, **_CHECK_OPTIONS)
            state, code = _review(initial)
        except errors as error:
            return Result("unavailable", _error_code(error))
        confirmed_illustration = False
        if pixiv and code == "unverified_age" and not initial["faces"]:
            try:
                image_type = (await _request(client, "check.json", data, credentials, models="type"))["type"]
                illustration_score = _probability(image_type["illustration"])
                photo_score = _probability(image_type["photo"])
                confirmed_illustration = illustration_score >= _ILLUSTRATION_THRESHOLD and photo_score <= 0.05
            except errors:
                # The optional classifier can leave the original block in effect.
                pass
            if confirmed_illustration:
                state, code = _review(initial, confirmed_illustration=True)
        if state == "clean":
            return Result(state, code, data)
        if state != "redact":
            return Result(state, code)

        try:
            result = await _request(client, "transform.json", data, credentials, concepts="nudity")
            redacted = await asyncio.to_thread(_normalize_redaction, data, result["transform"])
            response = await _request(client, "check.json", redacted, credentials, **_CHECK_OPTIONS)
            state, code = _review(response, after_redaction=True, confirmed_illustration=confirmed_illustration)
        except errors as error:
            return Result("link_only", _error_code(error))
        if state == "clean":
            return Result("redacted", "passed", redacted)
        if state == "blocked":
            return Result("blocked", code)
        return Result("link_only", "redaction_not_cleared")
