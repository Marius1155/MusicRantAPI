"""song_merge_requests: admin-moderated queue for merging duplicate songs

MusicBrainz holds many recordings of one song by one artist ("Vogue" by Madonna is 26 rows
here), which splits ratings, since a review points at a single song id. Merging is
destructive, so nothing merges without an admin approving it; the detector and user
submissions share this queue.

Enum labels are serialized by NAME (see the 0032/0033 note in CLAUDE.md), so the labels
created here are uppercase to match the Python member names.

Revision ID: 0051
Revises: 0050
Create Date: 2026-08-25
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None

# create_type=False: the types are created explicitly below, otherwise create_table emits a
# second CREATE TYPE in the same transaction and fails on the duplicate.
_STATUS = postgresql.ENUM("PENDING", "APPROVED", "REJECTED", name="mergestatus", create_type=False)
_SOURCE = postgresql.ENUM("DETECTED", "USER", name="mergesource", create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    _STATUS.create(bind, checkfirst=True)
    _SOURCE.create(bind, checkfirst=True)

    op.create_table(
        "song_merge_requests",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("winner_song_id", sa.Integer(),
                  sa.ForeignKey("songs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("loser_song_id", sa.Integer(),
                  sa.ForeignKey("songs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", _STATUS, nullable=False, server_default="PENDING"),
        sa.Column("source", _SOURCE, nullable=False),
        sa.Column("requested_by_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("reviewed_by_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("absorbed", postgresql.JSONB(), nullable=True),
        sa.Column("date_created", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    # Every FK column indexed: Postgres scans the child table per deleted parent row
    # otherwise, which is the bug migration 0047 had to clean up.
    op.create_index("ix_song_merge_requests_winner_song_id", "song_merge_requests", ["winner_song_id"])
    op.create_index("ix_song_merge_requests_loser_song_id", "song_merge_requests", ["loser_song_id"])
    op.create_index("ix_song_merge_requests_requested_by_id", "song_merge_requests", ["requested_by_id"])
    op.create_index("ix_song_merge_requests_status", "song_merge_requests", ["status"])
    op.create_index("ix_song_merge_requests_date_created", "song_merge_requests", ["date_created"])
    # Oldest-pending-first is how the admin queue reads.
    op.create_index("ix_song_merge_status_created", "song_merge_requests", ["status", "date_created"])
    # One OPEN proposal per pair; decided rows stay as history beside it.
    op.create_index(
        "uq_song_merge_pending", "song_merge_requests",
        ["winner_song_id", "loser_song_id"], unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
    )


def downgrade() -> None:
    op.drop_table("song_merge_requests")
    bind = op.get_bind()
    _STATUS.drop(bind, checkfirst=True)
    _SOURCE.drop(bind, checkfirst=True)
