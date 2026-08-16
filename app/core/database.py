import os
from collections.abc import AsyncGenerator
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.core.config import settings

# In Lambda we connect through RDS Proxy, which transaction-pools connections.
# Two adjustments are required for asyncpg behind a pooler:
#  - NullPool: the proxy owns pooling; a SQLAlchemy pool in a frozen Lambda just
#    holds dead sockets between invocations.
#  - kill prepared statements: asyncpg prepares by default, which the proxy can't
#    safely multiplex (it pins the session, defeating the proxy). Disable the cache
#    and give each statement a unique name so multiplexed conns never collide.
_IN_LAMBDA = bool(os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))

if _IN_LAMBDA:
    engine = create_async_engine(
        settings.DATABASE_URL,
        echo=settings.DEBUG,
        poolclass=NullPool,
        connect_args={
            "prepared_statement_cache_size": 0,
            "prepared_statement_name_func": lambda: f"__asyncpg_{uuid4()}__",
        },
    )
else:
    # pre_ping validates a pooled connection before use (avoids user-facing 500s on a
    # connection killed by an RDS failover or idle timeout); recycle drops connections
    # older than 30 min so we never hand out one the server has already closed.
    engine = create_async_engine(
        settings.DATABASE_URL,
        echo=settings.DEBUG,
        pool_pre_ping=True,
        pool_recycle=1800,
    )

async_session_factory = async_sessionmaker(engine, expire_on_commit=False)

# mirror connection, created lazily (only an import needs it)
_mirror_engine = None
_mirror_session_factory: async_sessionmaker[AsyncSession] | None = None


def mirror_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return (creating on first use) the session factory for the MB mirror DB."""
    global _mirror_engine, _mirror_session_factory
    if _mirror_session_factory is None:
        _mirror_engine = create_async_engine(
            settings.MIRROR_DATABASE_URL,
            echo=settings.DEBUG,
            pool_pre_ping=True,
            connect_args={
                # mirror tables live in the musicbrainz schema; our SQL uses bare names
                "server_settings": {"search_path": f"{settings.MIRROR_DB_SCHEMA},public"},
                "timeout": 600,           # allow a slow/waking RDS to connect
                "command_timeout": None,  # no statement timeout for long queries
            },
        )
        _mirror_session_factory = async_sessionmaker(_mirror_engine, expire_on_commit=False)
    return _mirror_session_factory


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        yield session


async def dispose_engines() -> None:
    """Drop pooled connections. asyncpg connections are bound to the event loop that
    opened them, so a Celery task that runs on a fresh loop per call (asyncio.run) must
    not reuse a connection pooled under a previous, now-closed loop. Disposing after each
    task makes the next one open fresh connections on its own loop."""
    await engine.dispose()
    if _mirror_engine is not None:
        await _mirror_engine.dispose()
