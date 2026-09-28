"""Apply pending Alembic migrations before the API starts serving.

Twice a deploy shipped code that read a column its migration hadn't added yet, and every
request touching that table 500'd until someone ran `alembic upgrade head` by hand. Running it
here makes the new code and its schema arrive together.

A Postgres advisory lock serialises this across API tasks starting at once. If a migration
fails the process exits non-zero, the new task never becomes healthy, and ECS keeps the old
one serving - a failed migration stops the deploy instead of breaking production.

Migrations that take long (big index builds, backfills) should still be run by hand before
the push, so this finds nothing to do; a slow one here would outlast the health-check grace.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys

import asyncpg

from app.core.config import settings

# Any fixed number; only this script takes this lock.
LOCK_KEY = 7_302_113


def _dsn() -> str:
    return settings.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://", 1)


async def main() -> int:
    conn = await asyncpg.connect(_dsn())
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", LOCK_KEY)
        result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=False)
        return result.returncode
    finally:
        try:
            await conn.execute("SELECT pg_advisory_unlock($1)", LOCK_KEY)
        finally:
            await conn.close()


if __name__ == "__main__":
    code = asyncio.run(main())
    if code != 0:
        print("migrate_on_start: alembic upgrade failed; not starting the API", file=sys.stderr)
    sys.exit(code)
