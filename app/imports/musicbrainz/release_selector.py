from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

# How MusicBrainz marks (in the disambiguation comment) another mix or edit of the same songs.
# Each has its own recordings and ISRCs, so importing one next to the normal edition makes
# every song on it a second song.
_ALTERNATE_EDITION = re.compile(
    r"\b(atmos|360 ?reality|360ra|spatial audio|surround|5\.1|clean|censored)\b", re.IGNORECASE)

# Same as scripts/detect_song_merges.py: a real copy differs by rounding, an edit by more.
LENGTH_TOLERANCE_MS = 2000

_PUNCT = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"',
                        "\u2013": "-", "\u2014": "-", "\u00a0": " "})


def is_alternate_edition(comment: str | None) -> bool:
    return bool(comment and _ALTERNATE_EDITION.search(comment))


def _title_key(title: str | None) -> str:
    return " ".join((title or "").translate(_PUNCT).casefold().split())


def standard_recordings(recordings: dict[int, dict]) -> dict[int, int]:
    """Among the [recordings] of one album's editions, which normal recording each Dolby
    Atmos / 360 / clean one stands for: same title, same artist credit, same length."""
    normal: dict[tuple, list[tuple[int, int]]] = defaultdict(list)
    for rid, r in recordings.items():
        if r["length"] and not is_alternate_edition(r.get("comment")):
            normal[(_title_key(r["name"]), r["artist_credit"])].append((r["length"], rid))
    out: dict[int, int] = {}
    for rid, r in recordings.items():
        if not r["length"] or not is_alternate_edition(r.get("comment")):
            continue
        near = [(abs(length - r["length"]), other)
                for length, other in normal.get((_title_key(r["name"]), r["artist_credit"]), [])
                if abs(length - r["length"]) <= LENGTH_TOLERANCE_MS]
        if near:
            out[rid] = min(near)[1]
    return out


def with_standard_recordings(tracks: list[dict], standard: dict[int, int]) -> list[dict]:
    """[tracks] of one release with the [standard] recordings swapped in. A release holding
    both mixes keeps one track per song."""
    present = {t["recording"] for t in tracks if t["recording"] not in standard}
    out = []
    for t in tracks:
        target = standard.get(t["recording"])
        if target is None:
            out.append(t)
        elif target not in present:
            present.add(target)
            out.append({**t, "recording": target})
    return out


@dataclass
class ReleaseCandidate:
    int_id: int
    gid: str                    # release MBID
    release_group_int_id: int
    artist_credit_id: int
    date_year: int | None
    date_month: int | None
    date_day: int | None
    valid_track_count: int = 0  # populated during track scan (Pass 1D)
    is_alternate: bool = False  # a Dolby Atmos / 360 / clean edition
    tracks: list[dict] = field(default_factory=list)  # raw track rows for this release


def select_best_release(candidates: list[ReleaseCandidate]) -> ReleaseCandidate | None:
    """
    Pick the release with the most valid (non-video, non-blank) tracks.
    Tiebreaks: the normal edition over a Dolby Atmos / 360 / clean one, then the earliest
    release date. Null year sorts last.

    "Valid" track counts are set during Pass 1D by dump.py using the filtering
    rules in constants.py (VIDEO_MEDIUM_FORMAT_NAMES, INVALID_TRACK_TITLES,
    is_video flag, is_data_track flag).
    """
    if not candidates:
        return None

    def sort_key(r: ReleaseCandidate) -> tuple[int, bool, tuple[int, int, int]]:
        return (
            -r.valid_track_count,
            r.is_alternate,
            (r.date_year or 9999, r.date_month or 12, r.date_day or 31),
        )

    return min(candidates, key=sort_key)
