"""music videos / performances / events: drop channel_name + 2-color, add 12 adaptive colors

Revision ID: 0015
Revises: 0014
Create Date: 2026-06-10
"""

from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

_BACKGROUNDS = (
    "primary_color_light", "primary_color_dark",
    "secondary_color_light", "secondary_color_dark",
)
_COLOR_FIELDS = [name for bg in _BACKGROUNDS for name in (bg, f"{bg}_text", f"{bg}_star")]
_TABLES = ("music_videos", "performance_videos", "events", "event_series")


def upgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "primary_color")
        op.drop_column(table, "secondary_color")
        for field in _COLOR_FIELDS:
            op.add_column(table, sa.Column(field, sa.String(length=7), nullable=False, server_default=""))
    op.drop_column("music_videos", "channel_name")
    op.drop_column("performance_videos", "channel_name")


def downgrade() -> None:
    op.add_column("music_videos", sa.Column("channel_name", sa.String(length=500), nullable=False, server_default=""))
    op.add_column("performance_videos", sa.Column("channel_name", sa.String(length=500), nullable=False, server_default=""))
    for table in _TABLES:
        for field in _COLOR_FIELDS:
            op.drop_column(table, field)
        op.add_column(table, sa.Column("primary_color", sa.String(length=7), nullable=False, server_default=""))
        op.add_column(table, sa.Column("secondary_color", sa.String(length=7), nullable=False, server_default=""))
