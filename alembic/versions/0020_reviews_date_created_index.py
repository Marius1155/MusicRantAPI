"""reviews.date_created index for the similarity job's "last 24h" scans.

No-op: ix_reviews_date_created already exists from 0001_initial_schema. This revision is
kept only to preserve the chain (the model's index=True now just declares what 0001 built).

Revision ID: 0020
Revises: 0019
Create Date: 2026-06-12
"""

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
