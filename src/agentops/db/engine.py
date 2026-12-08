"""Async SQLAlchemy engine, session factory and readiness check."""

import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from agentops.config import Settings

logger = logging.getLogger(__name__)


def create_engine(settings: Settings) -> AsyncEngine:
    # Creating the engine does not open a connection: the pool connects lazily.
    return create_async_engine(
        settings.database_url,
        pool_pre_ping=True,  # drop dead connections (e.g. after a DB restart)
        connect_args={"connect_timeout": settings.db_connect_timeout},
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False lets us read attributes after commit without
    # triggering a new (implicit, sync) load.
    return async_sessionmaker(engine, expire_on_commit=False)


async def database_is_ready(engine: AsyncEngine, timeout_s: float = 3.0) -> bool:
    """True if a `SELECT 1` succeeds within `timeout_s`. Used by /readyz probes."""
    try:
        async with asyncio.timeout(timeout_s):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
    except Exception as exc:  # any failure means "not ready"
        logger.warning("readiness check failed: %s", exc)
        return False
    return True
