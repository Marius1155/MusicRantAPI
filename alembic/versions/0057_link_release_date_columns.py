"""Mirror release_date onto the artist link rows.

Same reason as the popularity mirror in 0056: the artist page's default "newest first" order had
to read every one of an artist's rows off disk to sort them (58s for an artist with 50k songs).

Columns only. The backfill is scripts/backfill_link_release_dates.py (32M rows, so it runs in
batches outside a migration) and the indexes come in 0058, once the values are there.

Revision ID: 0057
Revises: 0056
"""
import sqlalchemy as sa
from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None

_TABLES = ("song_artists", "project_artists")


def upgrade() -> None:
    for table in _TABLES:
        # Constant default: no table rewrite even on 32M rows.
        op.add_column(
            table, sa.Column("release_date", sa.String(length=10), nullable=False, server_default="")
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "release_date")
