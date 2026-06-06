from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings

engine = create_async_engine(settings.DATABASE_URL, echo=settings.DEBUG)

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
