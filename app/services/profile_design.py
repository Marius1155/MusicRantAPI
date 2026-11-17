"""Checks on a DEAFENING profile design before it's stored.

The design is the app's to interpret (layout, colors, borders, effects); the server only makes
sure it can't be used to smuggle anything: bounded size and depth, and every URL in it points at
our own media CDN (an image the user uploaded through /users/me/design-images, which was
moderated like a banner). Anything else is refused rather than stripped, so the app shows why.
"""
from __future__ import annotations

import json
from urllib.parse import urlparse

from fastapi import HTTPException, status

from app.core.config import settings

MAX_BYTES = 64 * 1024
MAX_DEPTH = 8
MAX_ITEMS = 400  # entries in any one list (stickers, gradient stops...)
MAX_STICKERS = 100
# Sizes, positions, widths and angles. A value far outside what the editor can produce makes
# the app try to lay out something enormous and crash for everyone who opens the profile.
MAX_NUMBER = 100_000


def _check(value, depth: int, cdn: str, own_path: str | None = None, key: str = "") -> None:
    if depth > MAX_DEPTH:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That design is nested too deeply.")
    if isinstance(value, dict):
        if len(value) > MAX_ITEMS:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That design has too many settings.")
        for k, v in value.items():
            if not isinstance(k, str) or len(k) > 64:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid design key.")
            _check(v, depth + 1, cdn, own_path, k)
    elif isinstance(value, list):
        if len(value) > MAX_ITEMS:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That design has too many items.")
        for v in value:
            _check(v, depth + 1, cdn, own_path, key)
    elif isinstance(value, bool):
        return
    elif isinstance(value, (int, float)):
        # Sticker ids are millisecond timestamps; everything else is a measurement.
        if value != value or abs(value) > (10**15 if key == "id" else MAX_NUMBER):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A design value is out of range.")
    elif isinstance(value, str):
        if len(value) > 2000:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A design value is too long.")
        lowered = value.strip().lower()
        if lowered.startswith(("http://", "https://", "//", "data:", "javascript:", "file:")):
            parsed = urlparse(value.strip())
            host = (parsed.hostname or "").lower()
            # Their own uploads only. The CDN also holds private message media, which is never
            # moderated; any other path would let a design show one of those to every visitor.
            foreign = own_path is not None and (
                not parsed.path.startswith(own_path) or ".." in parsed.path)
            if not (lowered.startswith("https://") and cdn and host == cdn) or foreign:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    "Design images must be uploaded through the app.",
                )


def validate_design(design: dict, user_id: int | None = None) -> dict:
    raw = json.dumps(design, separators=(",", ":"))
    if len(raw.encode()) > MAX_BYTES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That design is too large.")
    own_path = f"/users/{user_id}/" if user_id is not None else None
    stickers = design.get("stickers") if isinstance(design, dict) else None
    if isinstance(stickers, list) and len(stickers) > MAX_STICKERS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That design has too many stickers.")
    _check(design, 0, (settings.MEDIA_CDN_DOMAIN or "").lower(), own_path)
    return design
