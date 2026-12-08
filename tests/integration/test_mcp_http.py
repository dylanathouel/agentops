"""End-to-end over the real MCP protocol and Streamable HTTP transport.

The Starlette app runs in-process (httpx.ASGITransport): same code path as in
production (SDK client -> HTTP -> SDK server -> our pipeline), no open port.
"""

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette

from agentops.config import Settings
from agentops.db.models import ToolCall
from agentops.mcp_client.client import HttpClientFactory, MCPToolClient, parse_result
from agentops.mcp_server.server import create_mcp_app
from agentops.security.policy import Policy

URL = "http://mcp.test/mcp"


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
    def factory(headers: dict[str, str]) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=mcp_app), headers=headers)

    return factory


def make_client(
    agent: str,
    policy: Policy,
    sessionmaker: async_sessionmaker[AsyncSession],
    http_factory: HttpClientFactory,
) -> MCPToolClient:
    return MCPToolClient(
        url=URL,
        agent=agent,
        run_id=None,
        policy=policy,
        sessionmaker=sessionmaker,
        http_client_factory=http_factory,
    )


async def test_health_endpoints(mcp_app: Starlette) -> None:
    transport = httpx.ASGITransport(app=mcp_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://mcp.test") as c:
        assert (await c.get("/healthz")).status_code == 200
        assert (await c.get("/readyz")).json() == {"status": "ok", "database": "up"}


async def test_tools_advertise_typed_input_and_output_schemas(
    seeded: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    policy: Policy,
    http_factory: HttpClientFactory,
) -> None:
    client = make_client("ops_agent", policy, sessionmaker, http_factory)
    tools = {t.name: t for t in await client.list_tools()}
    create = tools["create_ticket"]
    assert create.inputSchema["properties"]["priority"]["enum"] == ["P1", "P2", "P3", "P4"]
    assert create.inputSchema["additionalProperties"] is False
    assert create.outputSchema is not None
    assert "ticket" in create.outputSchema["properties"]


async def test_each_agent_only_discovers_its_allowed_tools(
    seeded: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    policy: Policy,
    http_factory: HttpClientFactory,
) -> None:
    knowledge = make_client("knowledge_agent", policy, sessionmaker, http_factory)
    ops = make_client("ops_agent", policy, sessionmaker, http_factory)
    assert {t.name for t in await knowledge.list_tools()} == {
        "search_docs",
        "get_ticket",
        "list_services",
    }
    assert {t.name for t in await ops.list_tools()} == {
        "get_ticket",
        "list_services",
        "create_ticket",
    }


async def test_allowed_call_succeeds_over_http(
    seeded: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    policy: Policy,
    http_factory: HttpClientFactory,
) -> None:
    client = make_client("knowledge_agent", policy, sessionmaker, http_factory)
    result = await client.call_tool("search_docs", {"query": "payments 500"})
    assert result.ok
    assert result.data["results"][0]["slug"] == "runbook-payments-5xx"

    [row] = (await seeded.scalars(select(ToolCall))).all()
    assert (row.agent, row.status, row.side) == ("knowledge_agent", "ok", "server")


async def test_forbidden_call_is_refused_client_side_without_reaching_the_server(
    seeded: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    policy: Policy,
    http_factory: HttpClientFactory,
) -> None:
    client = make_client("knowledge_agent", policy, sessionmaker, http_factory)
    result = await client.call_tool("create_ticket", {"title": "x"})
    assert not result.ok
    assert result.error is not None and result.error.code == "permission_denied"

    # Only a client-side audit row: the request never left the client.
    rows = (await seeded.scalars(select(ToolCall))).all()
    assert [(r.side, r.status) for r in rows] == [("client", "denied")]


async def test_forbidden_call_is_refused_server_side_when_the_client_skips_the_check(
    seeded: AsyncSession, http_factory: HttpClientFactory
) -> None:
    # A raw SDK client that ignores the policy (misconfigured or malicious).
    http_client = http_factory({"X-Agent-Id": "knowledge_agent"})
    async with (
        http_client,
        streamable_http_client(URL, http_client=http_client) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        raw = await session.call_tool("create_ticket", {"title": "x"})

    result = parse_result(raw)
    assert not result.ok
    assert result.error is not None and result.error.code == "permission_denied"
    [row] = (await seeded.scalars(select(ToolCall))).all()
    assert (row.side, row.status, row.tool) == ("server", "denied", "create_ticket")


async def test_unreachable_server_is_a_retryable_error(
    seeded: AsyncSession, sessionmaker: async_sessionmaker[AsyncSession], policy: Policy
) -> None:
    client = MCPToolClient(
        url="http://127.0.0.1:1/mcp",
        agent="knowledge_agent",
        run_id=None,
        policy=policy,
        sessionmaker=sessionmaker,
    )
    result = await client.call_tool("list_services", {})
    assert result.error is not None
    assert (result.error.code, result.error.retryable) == ("unavailable", True)
