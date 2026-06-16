from __future__ import annotations

from sqlalchemy import Computed, String, Text
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

# tsvector expression; the GIN indexes + immutable_unaccent live in the search migration
TSVECTOR_EXPR = "to_tsvector('simple', immutable_unaccent(search_text))"
SEARCH_TEXT_MAX = 1000


def build_search_text(*parts: str | None, limit: int = SEARCH_TEXT_MAX) -> str:
    """Join the parts into the value stored in search_text."""
    joined = " ".join(p.strip() for p in parts if p and p.strip())
    return joined[:limit]


class SearchableMixin:
    search_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    search_vector = mapped_column(
        TSVECTOR, Computed(TSVECTOR_EXPR, persisted=True), nullable=True
    )


class AdaptiveColorsMixin:
    """The 12 adaptive UI colors (matches Cover): 4 backgrounds, each with a text
    and a star companion. Filled by app.utils.colors; same field names everywhere."""
    primary_color_light: Mapped[str] = mapped_column(String(7), default="")
    primary_color_dark: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_light: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_dark: Mapped[str] = mapped_column(String(7), default="")
    primary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    primary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    primary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    primary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")
