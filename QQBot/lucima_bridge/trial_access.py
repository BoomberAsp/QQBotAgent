"""Derive a loopback credential without exposing the bot's authorization token."""
from __future__ import annotations

import hmac
import re


TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}\Z")


def admin_credential(explicit: str, internal: str) -> str:
    if explicit:
        return explicit if TOKEN.fullmatch(explicit) else ""
    if not TOKEN.fullmatch(internal):
        return ""
    return hmac.new(internal.encode(), b"lucima-trial/admin/v1", "sha256").hexdigest()
