"""Shared fixtures.

Integration tests need the Postgres from docker-compose (`docker compose up -d`).
They use a separate database (`agentops_test`) that is reset at the start of
every test session by running the Alembic migrations from scratch.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import httpx
import pytest
from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.applications import Starlette

from agentops.api.main import create_app
from agentops.config import Settings
from agentops.db.engine import create_engine, create_sessionmaker
from agentops.db.seed import seed
from agentops.mcp_client.client import HttpClientFactory
from agentops.mcp_server.server import create_mcp_app
from agentops.security.policy import Policy, load_policy
from tests.harness import Harness

load_dotenv()  # picks up TEST_DATABASE_URL from .env locally; CI sets it directly

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://agentops:agentops@localhost:5440/agentops_test",
)


@pytest.fixture(scope="session")
def settings() -> Settings:
    # Tracing off in tests, even when .env holds Langfuse keys.
    return Settings(
        database_url=TEST_DATABASE_URL, langfuse_public_key=None, langfuse_secret_key=None
    )


@pytest.fixture(scope="session")
def migrated_db(settings: Settings) -> Iterator[None]:
    """Drop everything, then apply all migrations: every session starts clean."""
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", settings.database_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(scope="session")
async def engine(settings: Settings, migrated_db: None) -> AsyncIterator[AsyncEngine]:
    eng = create_engine(settings)
    yield eng
    await eng.dispose()


@pytest.fixture
async def db_session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session on an empty database (all tables truncated before the test)."""
    async with engine.begin() as conn:
        await conn.execute(
            text("TRUNCATE services, docs, tickets, runs, tool_calls RESTART IDENTITY CASCADE")
        )
    async with create_sessionmaker(engine)() as session:
        yield session


@pytest.fixture
async def client(settings: Settings, migrated_db: None) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await app.state.engine.dispose()


@pytest.fixture
def sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_sessionmaker(engine)


@pytest.fixture
async def seeded(db_session: AsyncSession) -> AsyncSession:
    """Empty database + demo data."""
    await seed(db_session)
    return db_session


@pytest.fixture(scope="session")
def policy() -> Policy:
    return load_policy("policies.yaml")


# --- ASGI apps running in-process ---------------------------------------------------
@asynccontextmanager
async def running_lifespan(app: Starlette) -> AsyncIterator[None]:
    """Run an app's lifespan (startup ... shutdown) around the block.

    A lifespan may open an anyio task group, which must be entered and exited
    by the same asyncio task. pytest-asyncio runs fixture setup and teardown in
    different tasks, so the lifespan is held open by a dedicated task instead.
    """
    started, stop = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(hold())
    startup = asyncio.create_task(started.wait())
    await asyncio.wait([task, startup], return_when=asyncio.FIRST_COMPLETED)
    if task.done():  # startup failed: surface its exception
        startup.cancel()
        task.result()
    try:
        yield
    finally:
        stop.set()
        await task


@pytest.fixture
async def mcp_app(settings: Settings) -> AsyncIterator[Starlette]:
    """The MCP app with its lifespan running (it starts the SDK session manager)."""
    app = create_mcp_app(settings)
    async with running_lifespan(app):
        yield app


@pytest.fixture
def http_factory(mcp_app: Starlette) -> HttpClientFactory:
    """httpx clients that talk to the in-process MCP app (no network)."""

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx.Timeout | None = None,
        auth: httpx.Auth | None = None,
    ) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mcp_app),
            headers=headers,
            timeout=timeout or httpx.Timeout(30.0),
            auth=auth,
        )

    return factory


@pytest.fixture
async def harness(
    seeded: AsyncSession,
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    policy: Policy,
    http_factory: HttpClientFactory,
) -> Harness:
    """Graph dependencies with scripted LLMs, on a freshly seeded database."""
    return Harness(settings, sessionmaker, policy, http_factory)


@pytest.fixture
async def api(settings: Settings, harness: Harness) -> AsyncIterator[httpx.AsyncClient]:
    """The full API (lifespan included: checkpointer, store, graph) with scripted LLMs."""
    app: FastAPI = create_app(settings, dependencies=lambda _s, _sm: harness.deps())
    async with running_lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
