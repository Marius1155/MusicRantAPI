"""The DM quick-reaction bar stored in user settings: defaults, validation, dedup."""
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.schemas.profile import DEFAULT_QUICK_REACTIONS, UpdateSettingsRequest, UserSettingsResponse


def _prefs(**kw):
    base = dict(push_enabled=True, notif_likes=True, notif_replies=True, notif_reposts=True,
                notif_follows=True, notif_mentions=True, notif_messages=True, email_marketing=False,
                mention_policy="EVERYONE", quick_reactions=None)
    return SimpleNamespace(**{**base, **kw})


def test_unset_reactions_read_back_as_the_defaults():
    assert UserSettingsResponse.model_validate(_prefs()).quick_reactions == DEFAULT_QUICK_REACTIONS


def test_saved_reactions_round_trip_in_order():
    saved = ["🔥", "❤️", "🫡"]
    assert UserSettingsResponse.model_validate(_prefs(quick_reactions=saved)).quick_reactions == saved


def test_update_accepts_sequences_and_dedupes():
    req = UpdateSettingsRequest(quick_reactions=["👍🏽", "🇷🇴", "1️⃣", "👨‍👩‍👧", "👍🏽"])
    assert req.quick_reactions == ["👍🏽", "🇷🇴", "1️⃣", "👨‍👩‍👧"]


@pytest.mark.parametrize("bad", [["lol"], ["❤️ x"], [""], ["a"], [], ["😀"] * 9])
def test_update_rejects_words_blanks_and_too_many(bad):
    with pytest.raises(ValidationError):
        UpdateSettingsRequest(quick_reactions=bad)
