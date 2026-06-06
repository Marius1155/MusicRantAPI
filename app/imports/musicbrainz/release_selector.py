from __future__ import annotations

from dataclasses import dataclass, field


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
    tracks: list[dict] = field(default_factory=list)  # raw track rows for this release


def select_best_release(candidates: list[ReleaseCandidate]) -> ReleaseCandidate | None:
    """
    Pick the release with the most valid (non-video, non-blank) tracks.
    Tiebreak: earliest release date. Null year sorts last.

    "Valid" track counts are set during Pass 1D by dump.py using the filtering
    rules in constants.py (VIDEO_MEDIUM_FORMAT_NAMES, INVALID_TRACK_TITLES,
    is_video flag, is_data_track flag).
    """
    if not candidates:
        return None

    def sort_key(r: ReleaseCandidate) -> tuple[int, tuple[int, int, int]]:
        return (
            -r.valid_track_count,
            (r.date_year or 9999, r.date_month or 12, r.date_day or 31),
        )

    return min(candidates, key=sort_key)
