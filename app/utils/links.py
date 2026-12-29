"""Pull URLs out of message text for the conversation's shared-links list."""
from __future__ import annotations

import re

# Deliberately conservative: scheme-qualified only, so "musicrant.app" in prose is not a link
# while a pasted URL is. Trailing punctuation is excluded because a URL at the end of a
# sentence would otherwise swallow the full stop.
_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_TRAILING = ".,;:!?)]}'\""


def extract_urls(text: str) -> list[str]:
    """URLs in [text], in order, without duplicates."""
    seen: set[str] = set()
    out: list[str] = []
    for match in _URL.finditer(text):
        url = match.group(0).rstrip(_TRAILING)
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


# Where each provider serves its files from (KLIPY's list: docs.klipy.com/network-requirements).
_KLIPY_HOSTS = {"static.klipy.com", "static1.klipy.com", "static2.klipy.com"}
_KLIPY_ID = re.compile(r"klipy:(gif|sticker|clip|meme):[^\s/?#:]{1,200}")
_GIPHY_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _gif_host(url: str) -> str | None:
    """The provider a hot-linked GIF is served by, or None if it's anywhere else."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    if (parts.scheme != "https" or parts.username or parts.password or port not in (None, 443)
            or "\\" in url or any(c.isspace() for c in url)):
        return None
    if host == "giphy.com" or host.endswith(".giphy.com"):
        return "giphy"
    return "klipy" if host in _KLIPY_HOSTS else None


def require_gif_url(url: str) -> str:
    """A hot-linked GIF must really be on GIPHY or KLIPY. Every viewer's app fetches this URL,
    so an arbitrary host would let a poster log viewers' IPs or serve them anything. Parsed with
    urlsplit: a prefix/suffix test on the raw string passes "https://evil.example?.giphy.com"."""
    if _gif_host(url) is None:
        raise ValueError("Only GIPHY and KLIPY GIFs are allowed.")
    return url


def gif_kind(gif_id: str | None) -> str:
    """"gif", "sticker", "clip" or "meme", from a stored id. GIPHY ids are always GIFs."""
    match = _KLIPY_ID.fullmatch(gif_id or "")
    return match.group(1) if match else "gif"


def check_gif(url: str, gif_id: str | None, still_url: str | None) -> None:
    """The three parts of a GIF must agree: the id belongs to the provider serving the file, and
    a clip (a video with sound) comes with the picture shown before it's played."""
    host = _gif_host(url)
    if gif_id is not None:
        pattern = _KLIPY_ID if host == "klipy" else _GIPHY_ID
        if not pattern.fullmatch(gif_id):
            raise ValueError("That GIF id isn't valid.")
    if still_url is not None and _gif_host(still_url) != host:
        raise ValueError("The preview must come from the same provider.")
    if gif_kind(gif_id) == "clip" and still_url is None:
        raise ValueError("A clip needs its preview.")
