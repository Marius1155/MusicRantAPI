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

class SyncRunStatus(str, enum.Enum):
    DRAINING = "DRAINING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class SyncItemKind(str, enum.Enum):
    RELEASE_GROUP = "RELEASE_GROUP"
    ARTIST = "ARTIST"
    # Labels are their own item so a label edit costs one row update instead of dragging
    # that label's whole catalogue in for a re-derive.
    LABEL = "LABEL"


class SyncItemStatus(str, enum.Enum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    DONE = "DONE"
    FAILED = "FAILED"


class SyncRun(Base):
    """One dump-sync run: what changed, and how far we have got applying it.

    The ledger exists to separate *what changed* from *what has been applied*. Before it, a
    chunk that failed three times was logged and skipped while the high-water-mark advanced
    past it anyway, so those changes were lost with no record that they ever existed.
    """

    __tablename__ = "sync_runs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    status: Mapped[SyncRunStatus] = mapped_column(
        SQLEnum(SyncRunStatus, name="syncrunstatus"),
        default=SyncRunStatus.DRAINING, index=True,
    )
    # The high-water-mark this plan was built from.
    since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The mirror's max(last_updated) at plan time. Becomes the new high-water-mark, but only
    # once every item is settled - never before.
    candidate_high_water: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    planned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rg_count: Mapped[int] = mapped_column(Integer, default=0)
    artist_count: Mapped[int] = mapped_column(Integer, default=0)
    # Mirror row counts at plan time. The next run compares against these to notice a
    # truncated or half-loaded mirror before deriving anything from it.
    mirror_fingerprint: Mapped[dict] = mapped_column(JSON, default=dict)
    notes: Mapped[str] = mapped_column(Text, default="")


class SyncItem(Base):
    """One entity to re-derive. Claimed with FOR UPDATE SKIP LOCKED, so concurrent drainers
    never receive the same row and never block each other.

    FAILED is terminal *for this run* but not for the catalog: the next plan folds failed
    items back in, which is what lets the watermark advance without losing them.
    """

    __tablename__ = "sync_items"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("sync_runs.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[SyncItemKind] = mapped_column(SQLEnum(SyncItemKind, name="syncitemkind"))
    mbid: Mapped[str] = mapped_column(String(36))
    status: Mapped[SyncItemStatus] = mapped_column(
        SQLEnum(SyncItemStatus, name="syncitemstatus"), default=SyncItemStatus.PENDING
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    # When the current claim was taken. A row still IN_PROGRESS long after this is one whose
    # worker died; it is reset to PENDING rather than stranded, and re-deriving is idempotent.
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
