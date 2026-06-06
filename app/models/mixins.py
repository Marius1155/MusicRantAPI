from __future__ import annotations

from sqlalchemy import Computed, Text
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
