"""artists + event_series: add popularity_score (accrues from reviews on owned entities)

Revision ID: 0017
Revises: 0016
Create Date: 2026-06-12
"""

from alembic import op
import sqlalchemy as sa

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("artists", "event_series"):
        op.add_column(
            table,
            sa.Column("popularity_score", sa.Float(), nullable=False, server_default="0"),
        )
        op.create_index(f"ix_{table}_popularity_score", table, ["popularity_score"])


def downgrade() -> None:
    for table in ("artists", "event_series"):
        op.drop_index(f"ix_{table}_popularity_score", table_name=table)
        op.drop_column(table, "popularity_score")
