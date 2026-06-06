"""postgres full-text + trigram search columns and indexes

Revision ID: 0007
Revises: 0006
Create Date: 2026-06-04
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

# tables that get search_text + search_vector
SEARCHABLE_TABLES = [
    "artists", "projects", "songs", "music_videos", "performance_videos",
    "events", "event_series", "reviews", "users",
]


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS unaccent")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    # immutable wrapper so unaccent() can be used in a generated column / index expression
    op.execute(
        """
        CREATE OR REPLACE FUNCTION immutable_unaccent(text)
        RETURNS text
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
        AS $$ SELECT unaccent('unaccent', $1) $$
        """
    )

    for t in SEARCHABLE_TABLES:
        op.execute(f"ALTER TABLE {t} ADD COLUMN search_text text NOT NULL DEFAULT ''")
        op.execute(
            f"""
            ALTER TABLE {t} ADD COLUMN search_vector tsvector
            GENERATED ALWAYS AS (to_tsvector('simple', immutable_unaccent(search_text))) STORED
            """
        )
        op.execute(f"CREATE INDEX ix_{t}_search_vec ON {t} USING gin (search_vector)")
        op.execute(
            f"CREATE INDEX ix_{t}_search_trgm ON {t} "
            f"USING gin (immutable_unaccent(search_text) gin_trgm_ops)"
        )


def downgrade() -> None:
    for t in SEARCHABLE_TABLES:
        op.execute(f"DROP INDEX IF EXISTS ix_{t}_search_trgm")
        op.execute(f"DROP INDEX IF EXISTS ix_{t}_search_vec")
        op.execute(f"ALTER TABLE {t} DROP COLUMN IF EXISTS search_vector")
        op.execute(f"ALTER TABLE {t} DROP COLUMN IF EXISTS search_text")

    op.execute("DROP FUNCTION IF EXISTS immutable_unaccent(text)")
    # Extensions left installed (harmless, may be used elsewhere).
