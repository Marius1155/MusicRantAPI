"""widen songs.title / projects.title to text

MusicBrainz has titles longer than varchar(500) — 202 recordings and 10 release groups
exceed it, and the longest are 1059 / 1024 characters, so varchar(1000) would not be enough
either (42 and 2 exceed that). MusicBrainz itself stores these as unbounded text.

An over-long title aborted the derivation transaction, and because projects are written last
that stranded the already-committed songs on no album. Truncating instead would silently
corrupt titles, so the column is widened; failures are now recorded (see 0048), which is the
real backstop.

varchar(n) -> text is binary coercible, so Postgres changes the type without rewriting the
table or its indexes. Brief ACCESS EXCLUSIVE lock only — do not run it against a live
derivation, which holds these tables.

Revision ID: 0049
Revises: 0048
Create Date: 2026-08-25
"""
from alembic import op
import sqlalchemy as sa

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("songs", "projects"):
        op.alter_column(table, "title", type_=sa.Text(), existing_type=sa.String(500),
                        existing_nullable=False)


def downgrade() -> None:
    # Narrowing needs a full scan to validate, and would fail on any row already over 500.
    for table in ("songs", "projects"):
        op.execute(f"UPDATE {table} SET title = left(title, 500) WHERE length(title) > 500")
        op.alter_column(table, "title", type_=sa.String(500), existing_type=sa.Text(),
                        existing_nullable=False)
