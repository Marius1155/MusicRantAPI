"""events: add the three columns 0001 omitted (name, picture, picture_is_confirmed)

0001 built event_series with name/picture/picture_is_confirmed but created events without
them, while the Event model requires all three. Every query loading an Event - /browse's
featured rail, /events, event detail, event search - died on "column events.name does not
exist". /event-series was unaffected, which is what localised it.

Idempotent on purpose. Production was built with create_all + stamp rather than by running
this chain, so the live table may already carry some of these; ADD COLUMN IF NOT EXISTS is
correct against both a clean chain build and prod.

Revision ID: 0053
Revises: 0052
Create Date: 2026-08-31
"""
from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NOT NULL needs a server default to apply to a table that already has rows. name is
    # then stripped of it, because the model gives it no default and inserts must supply
    # one; picture_is_confirmed keeps its default, which is the model's own False.
    op.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS name varchar(255) NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE events ALTER COLUMN name DROP DEFAULT")
    op.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS picture varchar(500)")
    op.execute(
        "ALTER TABLE events ADD COLUMN IF NOT EXISTS picture_is_confirmed "
        "boolean NOT NULL DEFAULT false"
    )
    # Event.name is index=True; search_vector is generated from search_text and needs nothing.
    op.execute("CREATE INDEX IF NOT EXISTS ix_events_name ON events (name)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_events_name")
    for col in ("picture_is_confirmed", "picture", "name"):
        op.execute(f"ALTER TABLE events DROP COLUMN IF EXISTS {col}")
