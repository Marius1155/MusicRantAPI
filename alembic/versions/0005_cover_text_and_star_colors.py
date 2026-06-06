"""cover text + star companion colors (8 new columns)

Revision ID: 0005
Revises: 0004
Create Date: 2026-06-03
"""

from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

# a _text and a _star color for each of the 4 backgrounds
_NEW_COLUMNS = (
    "primary_color_light_text",
    "primary_color_light_star",
    "primary_color_dark_text",
    "primary_color_dark_star",
    "secondary_color_light_text",
    "secondary_color_light_star",
    "secondary_color_dark_text",
    "secondary_color_dark_star",
)


def upgrade() -> None:
    for name in _NEW_COLUMNS:
        op.add_column("covers", sa.Column(name, sa.String(7), nullable=False, server_default=""))


def downgrade() -> None:
    for name in reversed(_NEW_COLUMNS):
        op.drop_column("covers", name)
