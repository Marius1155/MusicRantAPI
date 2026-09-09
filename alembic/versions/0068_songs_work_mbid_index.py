"""Index songs.work_mbid, now that it is looked up and not only written.

0067 deliberately left the column unindexed, because at that point nothing queried it: it
existed only to be read while building a search document for rows already selected by id.
The song page's "Alternative Versions" list changes that - it asks
`WHERE work_mbid = ? AND id != ?` on every view, which without an index is a sequential scan
of ~30M rows.

**Partial.** Only about a fifth of recordings have a MusicBrainz work (far more for
well-known artists, but a fifth of the catalog), so a full index would carry ~23M NULL
entries that no query can use - `work_mbid = ?` never matches NULL. `songs` already uses this
shape for `ix_songs_added_by_id`.

**Run this AFTER scripts/backfill_song_works.py, not before.** Building it first means every
one of the ~7.7M backfill updates also maintains the index; building it after is one pass
over the rows that ended up non-null. Same reason the full import drops the GIN search
indexes during load and rebuilds them after.

CONCURRENTLY so the table keeps taking writes; it needs autocommit, hence the block, and it
can leave an INVALID index behind if it fails - check `indisvalid` and reindex if so.

Revision ID: 0068
Revises: 0067
"""
from alembic import op

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_songs_work_mbid", "songs", ["work_mbid"],
            postgresql_concurrently=True, if_not_exists=True,
            postgresql_where="work_mbid IS NOT NULL",
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index("ix_songs_work_mbid", table_name="songs",
                      postgresql_concurrently=True, if_exists=True)
