"""A user's video upload being transcoded + moderated, before it is attached to anything.

The app uploads a clip, starts a job here, waits until it is `ready`, and only then sends the
message / creates the post with it - so what goes out is already playable, never an empty
player waiting on MediaConvert.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class VideoJobStatus:
    PROCESSING = "processing"
    READY = "ready"
    REJECTED = "rejected"   # frame moderation said no (posts only)
    UNCHECKED = "unchecked"  # moderation couldn't answer even after retries: refused, not passed (D13)
    TOO_LONG = "too_long"   # longer than the video limit
    FAILED = "failed"


class VideoJob(Base):
    __tablename__ = "video_jobs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # "post" or "dm"; a dm job belongs to one conversation (its storage prefix is under it).
    purpose: Mapped[str] = mapped_column(String(10))
    conversation_id: Mapped[int | None] = mapped_column(Integer)
    # Storage prefix the transcode writes under; the worker finds the job by it.
    prefix: Mapped[str] = mapped_column(String(255), unique=True)
    status: Mapped[str] = mapped_column(String(16), default=VideoJobStatus.PROCESSING)
    url: Mapped[str | None] = mapped_column(String(500))
    poster_url: Mapped[str | None] = mapped_column(String(500))
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    # Set once a message/post uses it, so one processed clip can't be attached twice.
    consumed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
