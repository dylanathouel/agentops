"""Async SQLAlchemy engine and session factory."""

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from agentops.config import Settings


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
