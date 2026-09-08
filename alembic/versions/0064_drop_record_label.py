"""Drop projects.record_label - the label name lives on the labels row now.

0063 added `labels` and `projects.label_id` but kept the varchar as a synced cache, so the
change was reversible and needed no client release. With the backfill done (2,849,092 of
2,849,106 projects linked) the cache is only a liability:

- keeping it in step meant a rename still rewrote every project on that label - 20,165 rows
  for Columbia - where reading through the FK makes a rename exactly one row, touching no
  album at all;
- `ix_projects_record_label` was 35 MB of index that **nothing queried**. The only WHERE
  clauses on the column were the propagation UPDATE and the backfill guard, both of which
  exist solely to maintain the cache and both of which are deleted with it;
- the name was stored 2,789,321 times over 229,877 distinct values.

The API is unchanged: `Project.record_label` is now a property reading `label.name`, so
`ProjectCore.record_label` still serialises identically and the mobile client needs nothing.

Only the album *detail* endpoint reads it - it is not on ProjectSummary, so search results,
browse rails and list cards never needed it. That endpoint already joins artists (1.9M rows)
and songs (28M); `labels` is 348,690 and stays cached.

**Deploy the code that stops writing this column BEFORE applying this migration**, or
in-flight upserts will fail on a column that no longer exists.

Revision ID: 0064
Revises: 0063
"""
import sqlalchemy as sa
from alembic import op

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index("ix_projects_record_label", table_name="projects",
                      postgresql_concurrently=True, if_exists=True)
    op.drop_column("projects", "record_label")


def downgrade() -> None:
    """Restores the column and refills it from the labels row, so no data is lost.

    Projects whose label was deleted upstream (14 at the time of writing) come back NULL -
    their cached name pointed at a label that no longer exists, which is why they were never
    linked in the first place.
    """
    op.add_column("projects", sa.Column("record_label", sa.String(length=500), nullable=True))
    op.execute("""
        UPDATE projects p SET record_label = l.name
        FROM labels l WHERE l.id = p.label_id
    """)
    with op.get_context().autocommit_block():
        op.create_index("ix_projects_record_label", "projects", ["record_label"],
                        postgresql_concurrently=True, if_not_exists=True)
