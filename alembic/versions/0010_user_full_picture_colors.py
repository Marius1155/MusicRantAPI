"""user profile/banner full 12-field adaptive colors (match album covers)

Revision ID: 0010
Revises: 0009
Create Date: 2026-06-08
"""

from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

# The 12 adaptive-color fields each image gets (mirrors Cover): 4 backgrounds,
# each with a _text and a _star companion.
_BACKGROUNDS = (
    "primary_color_light", "primary_color_dark",
    "secondary_color_light", "secondary_color_dark",
)
_COLOR_FIELDS = tuple(
    name for bg in _BACKGROUNDS for name in (bg, f"{bg}_text", f"{bg}_star")
)
_PREFIXES = ("profile_picture_", "banner_picture_")
_OLD_COLUMNS = (
    "profile_picture_primary_color", "profile_picture_secondary_color",
    "banner_picture_primary_color", "banner_picture_secondary_color",
)


def upgrade() -> None:
    for old in _OLD_COLUMNS:
        op.execute(f"ALTER TABLE users DROP COLUMN IF EXISTS {old}")
    for prefix in _PREFIXES:
        for field in _COLOR_FIELDS:
            op.add_column(
                "users",
                sa.Column(f"{prefix}{field}", sa.String(length=7), nullable=False, server_default=""),
            )


def downgrade() -> None:
    for prefix in _PREFIXES:
        for field in _COLOR_FIELDS:
            op.drop_column("users", f"{prefix}{field}")
    for old in _OLD_COLUMNS:
        op.add_column(
            "users", sa.Column(old, sa.String(length=7), nullable=False, server_default="")
        )
