"""Shared OpenAI-compatible OCR config and cropped-image request."""

import base64
from io import BytesIO

import httpx

from .multimodal_client import MultimodalClient


_DEFAULT_MODEL = "qwen3.5-ocr"


def configured_ocr(*, allow_multimodal_fallback=False):
    client = MultimodalClient()
    dedicated = client.get_section("OCR_MODEL")
    if dedicated and dedicated.get("api_key") and dedicated.get("api_base"):
        return dict(dedicated)
    if allow_multimodal_fallback and client.is_available():
        return {**client._config, "model": _DEFAULT_MODEL}
    return None


async def request_ocr(image, config, prompt, *, timeout, max_tokens=None):
    """Send one OCR request and return the raw message for task-specific parsing."""
    buf = BytesIO()
    image.save(buf, format="PNG")
    uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    tokens = config.get("max_tokens", 2048)
    if max_tokens is not None:
        tokens = min(tokens, max_tokens) if type(tokens) is int and tokens > 0 else max_tokens
    body = {
        "model": config.get("model") or _DEFAULT_MODEL,
        "temperature": config.get("temperature", 0.0),
        "max_tokens": tokens,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": uri}},
        ]}],
    }
    headers = {"Authorization": f"Bearer {config['api_key']}", "Content-Type": "application/json"}
    url = config["api_base"].rstrip("/") + "/chat/completions"
    async with httpx.AsyncClient() as client:
        response = await client.post(url, headers=headers, json=body, timeout=timeout)
        response.raise_for_status()
        return response.json()["choices"][0]["message"]
