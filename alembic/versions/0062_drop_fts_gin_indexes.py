"""Drop the Postgres FTS GIN indexes - every search type is on Meilisearch now.

Migration 0007 gave each searchable model two GIN indexes: one on the generated
`search_vector` tsvector, one trigram index on immutable_unaccent(search_text). Every
search that used them - catalog, posts, users, events, series, videos - now queries
Meilisearch instead, so they are maintained on every write and read by nothing.

`search_text` and the generated `search_vector` columns stay. They cost little, they are
what the index documents are built from, and keeping them means re-creating an index is
just this migration's downgrade rather than a backfill.

The songs pair is already gone (dropped for a bulk pass by scripts/song_search_indexes.py
and never rebuilt); listing it here is what makes the schema deterministic rather than
dependent on whether that script last ran --drop or --rebuild.

Ordered before 0061 deliberately. 0061 builds a ~1.2GB index on song_artists, which the
pending dump-sync derive writes to heavily - building it first means paying its maintenance
on every one of those writes, instead of one clean build on the finished data. 0061 was
unapplied everywhere (prod sat at 0060), so re-pointing it costs nothing.

Revision ID: 0062
Revises: 0060
"""
from alembic import op

revision = "0062"
down_revision = "0060"
branch_labels = None
depends_on = None

# Every table carrying SearchableMixin, as created by migration 0007.
TABLES = [
    "songs", "projects", "artists", "music_videos", "performance_videos",
    "events", "event_series", "reviews", "users",
]


def upgrade() -> None:
    # CONCURRENTLY so a drop never blocks a read or a write, which needs autocommit.
    with op.get_context().autocommit_block():
        for table in TABLES:
            for suffix in ("vec", "trgm"):
                op.execute(
                    f"DROP INDEX CONCURRENTLY IF EXISTS ix_{table}_search_{suffix}"
                )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for table in TABLES:
            op.execute(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_{table}_search_vec "
                f"ON public.{table} USING gin (search_vector)"
            )
            op.execute(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_{table}_search_trgm "
                f"ON public.{table} USING gin (immutable_unaccent(search_text) gin_trgm_ops)"
            )
