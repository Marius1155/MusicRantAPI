"""sync_runs / sync_items: a durable ledger for the dump-based incremental sync

The sync used to detect changes, derive them, and advance the high-water-mark in one pass.
A chunk that failed three times was logged and skipped, and the watermark advanced anyway -
so those changes were never revisited and nothing recorded that they had been lost.

The ledger separates *what changed* from *what has been applied*. The watermark advances
only when every item is settled, and items that failed are carried into the next run's plan
rather than being dropped, so progress never depends on nothing having gone wrong.

Enum labels are serialized by NAME (see the 0032/0033 note in CLAUDE.md), so the labels
created here are uppercase to match the Python member names.

Revision ID: 0054
Revises: 0053
Create Date: 2026-09-06
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None

# create_type=False: created explicitly below, otherwise create_table emits a second
# CREATE TYPE in the same transaction and fails on the duplicate.
_RUN_STATUS = postgresql.ENUM(
    "DRAINING", "COMPLETED", "FAILED", name="syncrunstatus", create_type=False
)
_ITEM_KIND = postgresql.ENUM(
    "RELEASE_GROUP", "ARTIST", name="syncitemkind", create_type=False
)
_ITEM_STATUS = postgresql.ENUM(
    "PENDING", "IN_PROGRESS", "DONE", "FAILED", name="syncitemstatus", create_type=False
)


def upgrade() -> None:
    bind = op.get_bind()
    _RUN_STATUS.create(bind, checkfirst=True)
    _ITEM_KIND.create(bind, checkfirst=True)
    _ITEM_STATUS.create(bind, checkfirst=True)

    op.create_table(
        "sync_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("status", _RUN_STATUS, nullable=False, server_default="DRAINING"),
        sa.Column("since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("candidate_high_water", sa.DateTime(timezone=True), nullable=True),
        sa.Column("planned_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rg_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("artist_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("mirror_fingerprint", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index("ix_sync_runs_status", "sync_runs", ["status"])
    op.create_index("ix_sync_runs_planned_at", "sync_runs", ["planned_at"])

    op.create_table(
        "sync_items",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("run_id", sa.Integer(),
                  sa.ForeignKey("sync_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", _ITEM_KIND, nullable=False),
        sa.Column("mbid", sa.String(length=36), nullable=False),
        sa.Column("status", _ITEM_STATUS, nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Every FK column indexed: Postgres scans the child table per deleted parent row
    # otherwise, which is the bug migration 0047 had to clean up.
    op.create_index("ix_sync_items_run_id", "sync_items", ["run_id"])
    # The claim query: pending items of one run, oldest first.
    op.create_index("ix_sync_items_run_status", "sync_items", ["run_id", "status", "id"])
    # Planning is idempotent - re-planning the same run must not duplicate work.
    op.create_index("uq_sync_items_run_kind_mbid", "sync_items",
                    ["run_id", "kind", "mbid"], unique=True)


def downgrade() -> None:
    op.drop_table("sync_items")
    op.drop_table("sync_runs")
    bind = op.get_bind()
    for enum_name in ("syncitemstatus", "syncitemkind", "syncrunstatus"):
        postgresql.ENUM(name=enum_name).drop(bind, checkfirst=True)
