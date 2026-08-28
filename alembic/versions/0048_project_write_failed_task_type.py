"""add PROJECT_WRITE_FAILED to importtasktype

Derivation commits artists, then songs, then projects in three separate transactions (the
split is deliberate - see CLAUDE.md). A failure in the third stranded the already-committed
songs on no album with no trace, which is how 103,426 orphan songs accumulated unnoticed.
The failure now records the affected release groups as UnresolvedImportTask rows.

Postgres enum labels are serialized by NAME (see the 0032/0033 note in CLAUDE.md), so the
label added here must match the Python member name exactly.

Revision ID: 0048
Revises: 0047
Create Date: 2026-08-24
"""
from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ALTER TYPE ... ADD VALUE cannot run inside a transaction block that later uses the
    # new label, so do it in its own autocommit block (same pattern as 0046/0047).
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE importtasktype ADD VALUE IF NOT EXISTS 'PROJECT_WRITE_FAILED'")


def downgrade() -> None:
    # Postgres cannot drop an enum label. Rows using it would have to be migrated to another
    # value and the type rebuilt; not worth it for an additive, non-breaking label.
    pass
