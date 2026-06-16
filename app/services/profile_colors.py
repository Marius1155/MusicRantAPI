"""DEAFENING custom-palette logic.

A user always has the 12 app colors derived from their profile picture (profile_picture_*).
A PRO user additionally has a 12-field custom palette (custom_*) they edit, plus 8 stored
"recommended" companions (the auto-derived best option, kept for suggestion). The effective
theme a client renders is the custom palette if PRO + set, otherwise the app palette.
"""
from __future__ import annotations

from app.models.user import SubscriptionTier, User
from app.utils.colors import COLOR_FIELDS, companions_for

BACKGROUND_FIELDS = (
    "primary_color_light", "primary_color_dark", "secondary_color_light", "secondary_color_dark",
)
# the 8 text/star companion field names
COMPANION_FIELDS = tuple(f"{bg}_{kind}" for bg in BACKGROUND_FIELDS for kind in ("text", "star"))


def has_custom_palette(user: User) -> bool:
    return bool(user.custom_primary_color_light)


def effective_theme_colors(user: User) -> dict[str, str]:
    """The 12 colors a client should theme this profile with: custom if PRO + set, else the
    profile-picture app palette."""
    prefix = (
        "custom_" if user.subscription_tier == SubscriptionTier.PRO and has_custom_palette(user)
        else "profile_picture_"
    )
    return {field: getattr(user, f"{prefix}{field}") for field in COLOR_FIELDS}


def build_custom_palette(
    backgrounds: dict[str, str], overrides: dict[str, str] | None = None
) -> dict[str, str]:
    """From the 4 chosen backgrounds (+ optional text/star overrides) produce the attributes
    to store: 12 custom_* (background + effective companion) and 8 recommended_* companions."""
    overrides = overrides or {}
    out: dict[str, str] = {}
    for bg in BACKGROUND_FIELDS:
        bg_hex = backgrounds[bg]
        rec_text, rec_star = companions_for(bg_hex)
        out[f"custom_{bg}"] = bg_hex
        out[f"recommended_{bg}_text"] = rec_text
        out[f"recommended_{bg}_star"] = rec_star
        out[f"custom_{bg}_text"] = overrides.get(f"{bg}_text") or rec_text
        out[f"custom_{bg}_star"] = overrides.get(f"{bg}_star") or rec_star
    return out


def seed_custom_from_picture(user: User) -> None:
    """On first profile-picture upload, copy the app palette into the (still empty) custom
    palette so a premium user's editor opens on a sensible starting point. No-op once the
    user has customized."""
    if has_custom_palette(user):
        return
    for field in COLOR_FIELDS:
        setattr(user, f"custom_{field}", getattr(user, f"profile_picture_{field}"))
    for comp in COMPANION_FIELDS:
        setattr(user, f"recommended_{comp}", getattr(user, f"profile_picture_{comp}"))
