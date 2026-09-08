"""Normalise record labels into their own table.

`projects.record_label` is a varchar, so a label rename in MusicBrainz can only reach us by
re-deriving every album on that label. Measured on the 2026-09-07 dump sync: **538,969 of
1,088,374 release groups (50% of the run) were pulled in by the `label` change-detection
branch alone** - full re-derives, ~15 mirror queries and a rewrite of the project, its songs,
artists, junctions, genres, links and search_text each, to maybe update one string.

With `projects.label_id`, a rename becomes one UPDATE of one `labels` row plus a targeted
UPDATE of the affected projects' cached name, and the `label` branch comes out of
release-group change detection entirely.

`record_label` deliberately stays. It is kept in step with `labels.name`, so every existing
read path and the API response are untouched by this migration - no join, no client release.
Dropping it is a later migration, once label_id is fully backfilled and verified.

Both changes here are cheap: CREATE TABLE, and a nullable column with no default, which is
metadata-only on PG11+ even on a 3.7M-row table. Safe to apply on a db.t4g.micro.

Revision ID: 0063
Revises: 0061
"""
import sqlalchemy as sa
from alembic import op

revision = "0063"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "labels",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        # The gid is the identity: it survives a rename, which is the whole point.
        sa.Column("musicbrainz_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_labels_musicbrainz_id", "labels", ["musicbrainz_id"], unique=True)
    op.create_index("ix_labels_name", "labels", ["name"])

    # Nullable, no default -> metadata-only, instant on 3.7M rows.
    op.add_column("projects", sa.Column("label_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_projects_label_id", "projects", "labels", ["label_id"], ["id"], ondelete="SET NULL",
    )
    # Concurrently: this one does scan the table, and it should not block the API.
    with op.get_context().autocommit_block():
        op.create_index("ix_projects_label_id", "projects", ["label_id"],
                        postgresql_concurrently=True, if_not_exists=True)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index("ix_projects_label_id", table_name="projects",
                      postgresql_concurrently=True, if_exists=True)
    op.drop_constraint("fk_projects_label_id", "projects", type_="foreignkey")
    op.drop_column("projects", "label_id")
    op.drop_index("ix_labels_name", table_name="labels")
    op.drop_index("ix_labels_musicbrainz_id", table_name="labels")
    op.drop_table("labels")
