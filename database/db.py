"""Async database engine, session management, and initialization."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from database.models import Base

import structlog

logger = structlog.get_logger(__name__)


def _db_url(path: str | None = None) -> str:
    """Build an async SQLite URL from a filesystem path."""
    db_path = path or os.getenv("DATABASE_PATH", "./data/landcom.db")
    # Ensure the parent directory exists.
    parent = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(parent, exist_ok=True)
    return f"sqlite+aiosqlite:///{db_path}"


class DatabaseSession:
    """Manages a single async engine and a session factory.

    Usage::

        db = DatabaseSession()
        await db.create_all()
        async with db.session() as s:
            ...
        await db.close()
    """

    def __init__(self, db_path: str | None = None, echo: bool = False) -> None:
        self._url = _db_url(db_path)
        self._engine: AsyncEngine = create_async_engine(self._url, echo=echo)
        self._factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=self._engine, expire_on_commit=False, class_=AsyncSession
        )
        logger.info("database_initialized", url=self._url)

    @property
    def engine(self) -> AsyncEngine:
        return self._engine

    async def create_all(self) -> None:
        """Create all tables defined on the ORM Base."""
        async with self._engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("database_tables_created")

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[AsyncSession, None]:
        """Provide a transactional session scope.

        Commits on success, rolls back on exception, always closes.
        """
        session = self._factory()
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            logger.exception("session_rolled_back")
            raise
        finally:
            await session.close()

    async def close(self) -> None:
        await self._engine.dispose()
        logger.info("database_closed")


# Module-level singleton, lazily created.
_db: DatabaseSession | None = None


def get_database(db_path: str | None = None) -> DatabaseSession:
    """Return the process-wide DatabaseSession, creating it on first use."""
    global _db
    if _db is None:
        _db = DatabaseSession(db_path)
    return _db


async def create_database(db_path: str | None = None) -> DatabaseSession:
    """Initialize the database and create tables. Returns the DatabaseSession."""
    db = get_database(db_path)
    await db.create_all()
    return db


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Async generator yielding a session, for dependency injection."""
    db = get_database()
    async with db.session() as session:
        yield session
