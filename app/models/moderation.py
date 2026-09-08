from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AdminAction(Base):
    """Append-only log of what staff did from the admin tools.

    Every state-changing admin endpoint writes one row. It is the only record of who suspended
    whom or who handed out free premium, so nothing here is ever updated or deleted.
    """

    __tablename__ = "admin_actions"
    __table_args__ = (
        Index("ix_admin_actions_created", "created_at"),
        Index("ix_admin_actions_target", "target_type", "target_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    admin_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    # verb, e.g. "user.suspend" / "cover.disapprove" / "comp.grant"
    action: Mapped[str] = mapped_column(String(50))
    # what it was done to; target_type is the table name ("users", "covers", "reports")
    target_type: Mapped[str] = mapped_column(String(50))
    target_id: Mapped[int] = mapped_column(Integer)
    # free-text summary shown in the log ("30 days - spam")
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
