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
