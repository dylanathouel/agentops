"""PostgreSQL persistence for LangGraph: checkpointer (run state) and store (memory)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from agentops.config import Settings


@asynccontextmanager
async def open_persistence(
    settings: Settings,
) -> AsyncIterator[tuple[AsyncPostgresSaver, AsyncPostgresStore]]:
    """Open one connection pool shared by the checkpointer and the store.

    The connection settings are the ones LangGraph requires: autocommit (each
    checkpoint is committed at once), dict rows, and no server-side prepared
    statements (prepare_threshold=0), which break behind connection poolers.
    """
    pool = AsyncConnectionPool(
        settings.psycopg_url,
        min_size=1,
        max_size=10,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    async with pool:
        checkpointer = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
        store = AsyncPostgresStore(pool)  # type: ignore[arg-type]
        # Create LangGraph's own tables if needed (they are not managed by
        # Alembic: LangGraph owns and migrates their schema).
        await checkpointer.setup()
        await store.setup()
        yield checkpointer, store
