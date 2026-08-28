import enum
from datetime import datetime

from sqlalchemy import DateTime, Enum as SQLEnum, ForeignKey, Integer, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ImportTaskType(str, enum.Enum):
    DEDUPLICATION = "DEDUPLICATION"
    FEATURE_RESOLUTION = "FEATURE_RESOLUTION"
    # Songs committed but their project write failed, so the album is missing.
    PROJECT_WRITE_FAILED = "PROJECT_WRITE_FAILED"


class ImportTaskStatus(str, enum.Enum):
    PENDING_USER = "PENDING_USER"
    PENDING_ADMIN = "PENDING_ADMIN"
    RESOLVED = "RESOLVED"


class UnresolvedImportTask(Base):
    __tablename__ = "unresolved_import_tasks"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    importer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    task_type: Mapped[ImportTaskType] = mapped_column(SQLEnum(ImportTaskType, name="importtasktype"))
    external_id: Mapped[str] = mapped_column(String(255), index=True)
    resolution_payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[ImportTaskStatus] = mapped_column(
        SQLEnum(ImportTaskStatus, name="importtaskstatus"),
        default=ImportTaskStatus.PENDING_USER,
        index=True,
    )
    date_created: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    date_updated: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    partial_project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    admin_note: Mapped[str] = mapped_column(Text, default="")


class ImportState(Base):
    __tablename__ = "import_state"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    last_replication_packet: Mapped[int | None] = mapped_column(Integer)
    last_full_import_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_replication_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_replication_error: Mapped[str] = mapped_column(Text, default="")
    # High-water-mark for the dump-based incremental sync: rows in the mirror with
    # last_updated after this were re-derived in the last run. Null until the first sync.
    last_dump_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))