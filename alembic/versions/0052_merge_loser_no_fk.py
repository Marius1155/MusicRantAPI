"""drop the FK on song_merge_requests.loser_song_id

Approving a merge deletes the loser song row. With ON DELETE CASCADE that took the
song_merge_requests row with it, so the merge erased its own audit record — caught by
running the merge against a live database inside a transaction.

The loser is *meant* to stop existing, so a foreign key to it is the wrong constraint. The
id is kept as a plain integer, and `absorbed` holds the musicbrainz_id / isrc / isrcs /
title that outlive the row (the musicbrainz_id is also what stops re-derivation recreating
the loser).

Revision ID: 0052
Revises: 0051
Create Date: 2026-08-25
"""
from alembic import op
import sqlalchemy as sa

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("song_merge_requests_loser_song_id_fkey", "song_merge_requests",
                       type_="foreignkey")


def downgrade() -> None:
    op.create_foreign_key("song_merge_requests_loser_song_id_fkey", "song_merge_requests",
                          "songs", ["loser_song_id"], ["id"], ondelete="CASCADE")
