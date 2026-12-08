"""Shared fixtures.

Integration tests need the Postgres from docker-compose (`docker compose up -d`).
They use a separate database (`agentops_test`) that is reset at the start of
every test session by running the Alembic migrations from scratch.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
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

load_dotenv()  # picks up TEST_DATABASE_URL from .env locally; CI sets it directly

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://agentops:agentops@localhost:5440/agentops_test",
)


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(database_url=TEST_DATABASE_URL)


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


# --- MCP server running in-process --------------------------------------------------
MCP_URL = "http://mcp.test/mcp"


@pytest.fixture
async def mcp_app(settings: Settings) -> AsyncIterator[Starlette]:
    """The MCP app with its lifespan running (it starts the SDK session manager).

    The lifespan opens an anyio task group, which must be entered and exited by
    the same asyncio task. pytest-asyncio runs fixture setup and teardown in
    different tasks, so the lifespan is held open by a dedicated task instead.
    """
    app = create_mcp_app(settings)
    started, stop = asyncio.Event(), asyncio.Event()

    async def hold_lifespan() -> None:
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(hold_lifespan())
    await started.wait()
    yield app
    stop.set()
    await task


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
