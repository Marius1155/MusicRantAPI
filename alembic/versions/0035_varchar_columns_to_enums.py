"""convert event/report/message/search varchar columns to their model enums

The models declare these as enums but the migrations created them as plain varchar
(a pre-existing model<->migration gap; varchar tolerated the name strings). All affected
tables are empty pre-launch, so the conversion is trivial. Enum types are created with
labels = member NAMES (uppercase), matching how SQLAlchemy serializes str-enums.

Revision ID: 0035
Revises: 0034
Create Date: 2026-06-15
"""

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

# enum type -> labels in model definition order
_ENUMS = {
    "eventtype": ["AWARD_SHOW", "TOUR", "FESTIVAL", "TV_APPEARANCE", "LIVE_SESSION", "RESIDENCY", "OTHER"],
    "reportstatus": ["PENDING", "RESOLVED", "DISMISSED"],
    "messagetype": ["TEXT", "IMAGE", "VIDEO", "GIF"],
    "searchcategory": ["MUSIC", "OUTFIT"],
}

# (table, column, enum type)
_COLUMNS = [
    ("events", "event_type", "eventtype"),
    ("event_series", "series_type", "eventtype"),
    ("reports", "status", "reportstatus"),
    ("messages", "message_type", "messagetype"),
    ("search_history", "category", "searchcategory"),
]


def upgrade() -> None:
    for name, labels in _ENUMS.items():
        vals = ", ".join(f"'{lbl}'" for lbl in labels)
        op.execute(f"CREATE TYPE {name} AS ENUM ({vals})")
    for table, col, typ in _COLUMNS:
        op.execute(f"ALTER TABLE {table} ALTER COLUMN {col} DROP DEFAULT")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN {col} TYPE {typ} USING {col}::text::{typ}")


def downgrade() -> None:
    for table, col, _typ in _COLUMNS:
        op.execute(f"ALTER TABLE {table} ALTER COLUMN {col} TYPE varchar USING {col}::text")
    for name in _ENUMS:
        op.execute(f"DROP TYPE {name}")
