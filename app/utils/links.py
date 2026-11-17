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


def require_giphy_url(url: str) -> str:
    """A hot-linked GIF must really be on Giphy. Every viewer's app fetches this URL, so an
    arbitrary host would let a poster log viewers' IPs or serve them anything. Parsed with
    urlsplit: a prefix/suffix test on the raw string passes "https://evil.example?.giphy.com"."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        host, parts = "", None
    ok = (
        parts is not None and parts.scheme == "https" and not parts.username and not parts.password
        and (host == "giphy.com" or host.endswith(".giphy.com"))
        and "\\" not in url and not any(c.isspace() for c in url)
    )
    if not ok:
        raise ValueError("Only GIPHY GIFs are allowed.")
    return url
