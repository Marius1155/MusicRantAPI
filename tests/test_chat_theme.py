"""Chat themes: hand-picked colors and where the background is stored."""
from app.integrations import s3_media
from app.schemas.messaging import ThemeColorsRequest
from app.utils.colors import COLOR_FIELDS, palette_from_picks


def test_palette_from_picks_fills_all_twelve_fields():
    p = palette_from_picks("#1E90FF", "#ffcc00")
    assert set(p) == set(COLOR_FIELDS)
    assert p["primary_color_light"] == p["primary_color_dark"] == "#1e90ff"
    assert p["secondary_color_light"] == p["secondary_color_dark"] == "#ffcc00"
    # Text companions are black or white, picked for contrast.
    assert p["secondary_color_light_text"] == "#000000"
    assert p["primary_color_dark_text"] in ("#000000", "#ffffff")


def test_theme_background_gets_the_banner_rungs():
    prefix = s3_media.conversation_theme_prefix(7)
    assert prefix == "conversations/7/theme"
    assert s3_media.role_for_prefix(prefix) == "banner"
    assert s3_media.role_for_prefix(s3_media.conversation_prefix(7)) == "avatar"


def test_theme_colors_must_be_hex():
    import pytest
    from pydantic import ValidationError

    ThemeColorsRequest(primary="#000000", secondary="#AbCdEf")
    with pytest.raises(ValidationError):
        ThemeColorsRequest(primary="red", secondary="#000000")
