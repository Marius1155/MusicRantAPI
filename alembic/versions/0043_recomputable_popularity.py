"""recomputable popularity: float popularity_score + last_reviewed_at on reviewable types

The reviewable catalog objects switch popularity_score from int to float (the Reddit-hot
score is fractional; an int truncated away the log10(review_count) term) and gain a
last_reviewed_at timestamp that drives the recency half of the score.

Revision ID: 0043
Revises: 0042
Create Date: 2026-06-16
"""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None

# Directly-reviewable types (artists/event_series are recomputed in the async roll-up and
# are already float, so they need no column changes).
_TABLES = ("songs", "projects", "music_videos", "performance_videos", "covers", "events")


def upgrade() -> None:
    for table in _TABLES:
        op.alter_column(
            table, "popularity_score",
            type_=sa.Float(), existing_type=sa.Integer(),
            existing_nullable=False, postgresql_using="popularity_score::double precision",
        )
        op.add_column(table, sa.Column("last_reviewed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "last_reviewed_at")
        op.alter_column(
            table, "popularity_score",
            type_=sa.Integer(), existing_type=sa.Float(),
            existing_nullable=False, postgresql_using="popularity_score::integer",
        )
