"""Saved GIFs (GIPHY and KLIPY favourites) and the user's own named lists of them.

A GIF is saved once per user (keyed by its provider id) and can sit in any number of lists, the
same shape as bookmarks and their folders. Only the provider's URLs and sizes are stored; the
files stay there.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SavedGif(Base):
    __tablename__ = "saved_gifs"
    __table_args__ = (
        UniqueConstraint("user_id", "giphy_id", name="uq_saved_gifs_user_giphy"),
        Index("ix_saved_gifs_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # A bare GIPHY id, or "klipy:<gif|sticker|clip|meme>:<slug>".
    giphy_id: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(String(500))
    # A lighter rendition for grids; for a clip (a video) the picture to show.
    preview_url: Mapped[str | None] = mapped_column(String(500))
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GifList(Base):
    __tablename__ = "gif_lists"
    __table_args__ = (Index("ix_gif_lists_user", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(60))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GifListItem(Base):
    __tablename__ = "gif_list_items"

    list_id: Mapped[int] = mapped_column(ForeignKey("gif_lists.id", ondelete="CASCADE"), primary_key=True)
    saved_gif_id: Mapped[int] = mapped_column(ForeignKey("saved_gifs.id", ondelete="CASCADE"), primary_key=True)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
