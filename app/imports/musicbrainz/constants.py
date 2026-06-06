from __future__ import annotations


# Primary type IDs we import (Album=1, Single=2, EP=3)
ALLOWED_PRIMARY_TYPE_IDS: frozenset[int] = frozenset({1, 2, 3})

# MusicBrainz primary type name -> our ProjectType enum value
PRIMARY_TYPE_TO_PROJECT_TYPE: dict[str, str] = {
    "Album": "ALBUM",
    "Single": "SINGLE",
    "EP": "EP",
}

# Secondary type names we accept (all stored as ALBUM in our schema)
ACCEPTED_SECONDARY_TYPE_NAMES: frozenset[str] = frozenset({
    "Compilation", "Soundtrack", "Live", "Remix",
})

# Medium format names that indicate a video disc (entire medium skipped)
VIDEO_MEDIUM_FORMAT_NAMES: frozenset[str] = frozenset({
    "DVD-Video", "Blu-ray", "VHS", "HD-DVD", "UMD",
    "DVD", "LaserDisc", "VHD",
})

# Artist type names we skip entirely
SKIP_ARTIST_TYPE_NAMES: frozenset[str] = frozenset({
    "Fictional character", "Special purpose",
})

# Track title values treated as blank/invalid
INVALID_TRACK_TITLES: frozenset[str] = frozenset({
    "", "[unknown]", "[silence]", "?",
})

# MusicBrainz release status ID for "Official"
MB_STATUS_OFFICIAL: int = 1

# Minimum tag vote count to include a genre association
MIN_TAG_VOTE_COUNT: int = 2

# Maximum number of genres to store per entity (ordered by vote count desc)
MAX_GENRES_PER_ENTITY: int = 5


# Date helpers (mirror returns integer date parts; we store ISO strings)

def date_sort_key(
    year: int | None, month: int | None, day: int | None
) -> tuple[int, int, int]:
    """Comparable key for finding the earliest date; nulls sort last."""
    return (year or 9999, month or 12, day or 31)


def iso_from_parts(year: int | None, month: int | None, day: int | None) -> str | None:
    """Build an ISO-ish date string from integer parts. None year -> None."""
    if year is None:
        return None
    y = str(year).zfill(4)
    if month is None:
        return y
    m = str(month).zfill(2)
    if day is None:
        return f"{y}-{m}"
    return f"{y}-{m}-{str(day).zfill(2)}"
