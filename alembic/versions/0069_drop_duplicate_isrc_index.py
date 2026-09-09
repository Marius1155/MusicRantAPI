"""Drop ix_songs_isrc - a second, identical btree on songs.isrc.

The column was declared `unique=True, index=True`. `unique=True` already makes Postgres build
an index to enforce the constraint (`songs_isrc_key`), so `index=True` added a redundant one:

    songs_isrc_key   UNIQUE INDEX ... (isrc)     760 MB
    ix_songs_isrc           INDEX ... (isrc)     381 MB

Identical structure, so either serves any isrc lookup. The unique one has to stay - ISRC is
the song dedup key that `importers.upsert_song` relies on - which makes the plain one the
removable half.

It is not dead weight in the read path, which is the surprising part: `pg_stat_user_indexes`
showed `ix_songs_isrc` with 3.6M scans and `songs_isrc_key` with **zero**. The planner picked
the smaller one, and it is smaller only because the unique index had accumulated bloat over
the same data. `songs_isrc_key` was therefore REINDEXed before this migration ran, so those
scans land on a compact index rather than a bloated one.

The win is on writes. `songs` carries 10 indexes over 6.5GB against a 9.4GB table, and with
default fillfactor most updates cannot be HOT, so every row change writes all of them - a
large part of why the work_mbid backfill managed only ~850 rows/s. This removes one of those
writes per changed row, and ~380MB.

The model's `index=True` was dropped in the same change; leaving it would make the next
autogenerate propose re-creating this index.

Revision ID: 0069
Revises: 0068
"""
from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index("ix_songs_isrc", table_name="songs",
                      postgresql_concurrently=True, if_exists=True)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index("ix_songs_isrc", "songs", ["isrc"],
                        postgresql_concurrently=True, if_not_exists=True)
