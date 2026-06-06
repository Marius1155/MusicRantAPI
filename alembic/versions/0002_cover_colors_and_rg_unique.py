"""cover colors 4-field + release_group_mbid unique

Revision ID: 0002
Revises: 0001
Create Date: 2026-05-31
"""

from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Upgrade projects.release_group_mbid from a plain index to a unique index.
    #    NULL values still allowed (manually-added projects have no release group MBID);
    #    PostgreSQL treats NULLs as distinct so multiple NULLs coexist fine.
    op.drop_index("ix_projects_release_group_mbid", table_name="projects")
    op.create_index(
        "ix_projects_release_group_mbid", "projects", ["release_group_mbid"], unique=True
    )

    # 2. Add unique constraint on covers.image (missed in 0001).
    op.create_unique_constraint("uq_covers_image", "covers", ["image"])

    # 3. Unique constraint on (content_type, object_id, position) so upsert_cover
    #    can use ON CONFLICT to update existing rows idempotently.
    op.create_unique_constraint(
        "uq_covers_entity_position", "covers", ["content_type", "object_id", "position"]
    )

    # 4. Swap 2 generic color columns for 4 adaptive ones.
    #    server_default="" handles any rows that might exist during the migration.
    op.drop_column("covers", "primary_color")
    op.drop_column("covers", "secondary_color")
    op.add_column("covers", sa.Column("primary_color_light",   sa.String(7), nullable=False, server_default=""))
    op.add_column("covers", sa.Column("primary_color_dark",    sa.String(7), nullable=False, server_default=""))
    op.add_column("covers", sa.Column("secondary_color_light", sa.String(7), nullable=False, server_default=""))
    op.add_column("covers", sa.Column("secondary_color_dark",  sa.String(7), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("covers", "secondary_color_dark")
    op.drop_column("covers", "secondary_color_light")
    op.drop_column("covers", "primary_color_dark")
    op.drop_column("covers", "primary_color_light")
    op.add_column("covers", sa.Column("primary_color",   sa.String(7), nullable=False, server_default=""))
    op.add_column("covers", sa.Column("secondary_color", sa.String(7), nullable=False, server_default=""))

    op.drop_constraint("uq_covers_entity_position", "covers", type_="unique")
    op.drop_constraint("uq_covers_image", "covers", type_="unique")

    op.drop_index("ix_projects_release_group_mbid", table_name="projects")
    op.create_index("ix_projects_release_group_mbid", "projects", ["release_group_mbid"])
