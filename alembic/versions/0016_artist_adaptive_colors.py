"""artists: drop the 2-color fields, add the 12 adaptive colors (same as covers/videos)

Revision ID: 0016
Revises: 0015
Create Date: 2026-06-11
"""

from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

_BACKGROUNDS = (
    "primary_color_light", "primary_color_dark",
    "secondary_color_light", "secondary_color_dark",
)
_COLOR_FIELDS = [name for bg in _BACKGROUNDS for name in (bg, f"{bg}_text", f"{bg}_star")]


def upgrade() -> None:
    op.drop_column("artists", "primary_color")
    op.drop_column("artists", "secondary_color")
    for field in _COLOR_FIELDS:
        op.add_column("artists", sa.Column(field, sa.String(length=7), nullable=False, server_default=""))


def downgrade() -> None:
    for field in _COLOR_FIELDS:
        op.drop_column("artists", field)
    op.add_column("artists", sa.Column("primary_color", sa.String(length=7), nullable=False, server_default=""))
    op.add_column("artists", sa.Column("secondary_color", sa.String(length=7), nullable=False, server_default=""))
