"""Unit tests for the artist-photo pure helpers (no DB, no network)."""
from datetime import datetime, timedelta, timezone

from app.integrations.apple_music import extract_apple_artist_id
from app.services.artist_photo import artist_photo_due


# --- extract_apple_artist_id ----------------------------------------------

def test_extract_id_music_url_with_slug():
    assert extract_apple_artist_id(
        "https://music.apple.com/us/artist/taylor-swift/159260351"
    ) == "159260351"


def test_extract_id_music_url_without_slug():
    assert extract_apple_artist_id("https://music.apple.com/gb/artist/159260351") == "159260351"


def test_extract_id_itunes_url():
    assert extract_apple_artist_id(
        "https://itunes.apple.com/us/artist/taylor-swift/id159260351"
    ) == "159260351"


def test_extract_id_ignores_non_artist_urls():
    # An album or song link must NOT yield an id - that's the wrong-artist guard.
    assert extract_apple_artist_id("https://music.apple.com/us/album/1989/1440935467") is None
    assert extract_apple_artist_id("https://open.spotify.com/artist/06HL4z0CvFAxyc27GXpf02") is None


def test_extract_id_handles_empty():
    assert extract_apple_artist_id(None) is None
    assert extract_apple_artist_id("") is None


# --- artist_photo_due ------------------------------------------------------

def _ago(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def test_due_when_never_checked():
    assert artist_photo_due(None, has_photo=False) is True
    assert artist_photo_due(None, has_photo=True) is True


def test_not_due_right_after_check():
    assert artist_photo_due(_ago(0), has_photo=False) is False
    assert artist_photo_due(_ago(0), has_photo=True) is False


def test_miss_retries_on_short_window():
    # No photo: retry once past the 30-day miss window, not before.
    assert artist_photo_due(_ago(20), has_photo=False) is False
    assert artist_photo_due(_ago(31), has_photo=False) is True


def test_hit_refreshes_on_long_window():
    # Existing photo: refresh only past the 90-day window (and not at the 30-day mark).
    assert artist_photo_due(_ago(31), has_photo=True) is False
    assert artist_photo_due(_ago(91), has_photo=True) is True
