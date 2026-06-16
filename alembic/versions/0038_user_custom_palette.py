"""replace the 2 custom accent colors with the full DEAFENING custom palette

A premium user now gets a 12-field custom palette (4 backgrounds + text/star companions,
same shape as the profile picture's app palette) plus 8 stored "recommended" companions
(the auto-derived best option, kept so we can suggest them after a manual override).

Revision ID: 0038
Revises: 0037
Create Date: 2026-06-15
"""

import sqlalchemy as sa
from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None

_BG = ("primary_color_light", "primary_color_dark", "secondary_color_light", "secondary_color_dark")
# 12 custom fields: each background + its text/star companion
_CUSTOM = tuple(n for bg in _BG for n in (bg, f"{bg}_text", f"{bg}_star"))
# 8 recommended fields: just the companions
_RECOMMENDED = tuple(f"{bg}_{kind}" for bg in _BG for kind in ("text", "star"))


def upgrade() -> None:
    op.drop_column("users", "custom_primary_color")
    op.drop_column("users", "custom_secondary_color")
    for name in _CUSTOM:
        op.add_column("users", sa.Column(f"custom_{name}", sa.String(7), nullable=False, server_default=""))
    for name in _RECOMMENDED:
        op.add_column("users", sa.Column(f"recommended_{name}", sa.String(7), nullable=False, server_default=""))


def downgrade() -> None:
    for name in _RECOMMENDED:
        op.drop_column("users", f"recommended_{name}")
    for name in _CUSTOM:
        op.drop_column("users", f"custom_{name}")
    op.add_column("users", sa.Column("custom_primary_color", sa.String(7), nullable=False, server_default=""))
    op.add_column("users", sa.Column("custom_secondary_color", sa.String(7), nullable=False, server_default=""))
