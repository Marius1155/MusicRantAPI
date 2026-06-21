"""Report (and optionally rebuild) the FTS + trigram GIN search indexes.

The bulk catalog import drops these indexes for speed (see CLAUDE.md / migration 0007).
If they aren't rebuilt afterward, the blended music search sequentially scans the large
catalog tables and times out (socket timeout / Cloudflare 524), while smaller endpoints
(/search/users) and /browse (no fuzzy match) stay fast.

Run from a host that can reach the app DB (the box you run the import scripts from, or via
ECS Exec into the api container), with the app's env (DATABASE_URL) available:

    python scripts/check_search_indexes.py            # report only
    python scripts/check_search_indexes.py --create   # build any missing/invalid (CONCURRENTLY)
"""
from __future__ import annotations

import asyncio
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings

# Must match SEARCHABLE_TABLES in alembic/versions/0007_postgres_fts.py.
SEARCHABLE_TABLES = [
    "artists", "projects", "songs", "music_videos", "performance_videos",
    "events", "event_series", "reviews", "users",
]


def _expected() -> dict[str, str]:
    """index name -> the CREATE statement that builds it (idempotent, concurrent)."""
    out: dict[str, str] = {}
    for t in SEARCHABLE_TABLES:
        out[f"ix_{t}_search_vec"] = (
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_{t}_search_vec "
            f"ON {t} USING gin (search_vector)"
        )
        out[f"ix_{t}_search_trgm"] = (
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_{t}_search_trgm "
            f"ON {t} USING gin (immutable_unaccent(search_text) gin_trgm_ops)"
        )
    return out


async def main(create: bool) -> None:
    # AUTOCOMMIT: CREATE INDEX CONCURRENTLY cannot run inside a transaction block.
    engine = create_async_engine(
        settings.DATABASE_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool
    )
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(text(
                "SELECT c.relname AS name, i.indisvalid AS valid "
                "FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid "
                "WHERE c.relname LIKE 'ix_%_search_%'"
            ))).all()
            have = {r.name: r.valid for r in rows}

            todo: list[tuple[str, str]] = []
            for name, ddl in _expected().items():
                if have.get(name) is True:
                    state = "OK"
                elif name in have:
                    state = "INVALID"  # a failed CONCURRENTLY build leaves an unusable index
                else:
                    state = "MISSING"
                print(f"{name:40s} {state}")
                if state != "OK":
                    todo.append((name, ddl))

            if not todo:
                print("\nAll search indexes present and valid. (If music search is still slow, "
                      "the cause is elsewhere - run EXPLAIN ANALYZE on the query.)")
                return

            print(f"\n{len(todo)} index(es) need building.")
            if not create:
                print("Re-run with --create to build them "
                      "(CONCURRENTLY; can take several minutes on songs/projects).")
                return

            for name, ddl in todo:
                print(f"(re)building {name} ...", flush=True)
                # Drop first so an INVALID leftover is replaced, not skipped by IF NOT EXISTS.
                await conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
                await conn.execute(text(ddl))
            print("\ndone.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main("--create" in sys.argv))
