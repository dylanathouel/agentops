"""MCP server exposing the internal tools over Streamable HTTP.

Built on the official SDK's low-level `Server` rather than the FastMCP
decorators, on purpose: with `@mcp.tool`, the SDK validates arguments *before*
our code runs, so an invalid call would be rejected without being audited and
without a structured error. Here the SDK handles the protocol and transport,
and every call goes through our own pipeline (see pipeline.py).

Transport: stateless Streamable HTTP with JSON responses. No session state is
kept between requests, so any replica can serve any request (no sticky sessions
needed behind a Kubernetes Service).

Caller identity comes from two HTTP headers sent by the MCP clients:
    X-Agent-Id: knowledge_agent | ops_agent | executor
    X-Run-Id:   the run's UUID (for the audit log and the approval check)
Limitation: a header is a claim, not an authentication. Production would give
each agent its own credential (e.g. OAuth client credentials / mTLS).
"""

import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from agentops.config import Settings
from agentops.db.engine import create_engine, create_sessionmaker, database_is_ready
from agentops.mcp_server.pipeline import execute_tool
from agentops.mcp_server.tools import TOOLS, Caller
from agentops.security.policy import Policy, load_policy

AGENT_HEADER = "x-agent-id"
RUN_HEADER = "x-run-id"


def caller_from_headers(headers: Mapping[str, str]) -> Caller:
    agent = headers.get(AGENT_HEADER) or "anonymous"  # unknown agents are denied by the policy
    try:
        run_id = uuid.UUID(headers[RUN_HEADER]) if headers.get(RUN_HEADER) else None
    except ValueError:
        run_id = None
    return Caller(agent=agent, run_id=run_id)


def build_server(sessionmaker: async_sessionmaker[AsyncSession], policy: Policy) -> Server:
    server: Server = Server("agentops-tools")

    def current_caller() -> Caller:
        try:
            request = server.request_context.request
        except LookupError:  # called outside of a request
            request = None
        return caller_from_headers(request.headers if isinstance(request, Request) else {})

    @server.list_tools()  # type: ignore[no-untyped-call, untyped-decorator]
    async def list_tools() -> list[types.Tool]:
        # Each agent only discovers the tools it is allowed to call.
        caller = current_caller()
        return [
            types.Tool(
                name=spec.name,
                description=spec.description,
                inputSchema=spec.input_model.model_json_schema(),
                outputSchema=spec.output_model.model_json_schema(),
            )
            for spec in TOOLS.values()
            if policy.is_allowed(caller.agent, spec.name)
        ]

    # validate_input=False: the SDK must not reject calls before our pipeline
    # sees them (they would escape the audit log). The pipeline validates instead.
    @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
    async def call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        return await execute_tool(sessionmaker, policy, current_caller(), name, arguments)

    return server


class _MCPEndpoint:
    """ASGI endpoint forwarding requests to the SDK's session manager."""

    def __init__(self, manager: StreamableHTTPSessionManager) -> None:
        self.manager = manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.manager.handle_request(scope, receive, send)


def create_mcp_app(settings: Settings) -> Starlette:
    engine = create_engine(settings)
    server = build_server(create_sessionmaker(engine), load_policy(settings.policy_path))
    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)

    async def healthz(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def readyz(request: Request) -> JSONResponse:
        if await database_is_ready(engine):
            return JSONResponse({"status": "ok", "database": "up"})
        return JSONResponse({"status": "unavailable", "database": "down"}, status_code=503)

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async with manager.run():  # the session manager needs a running task group
            yield
        await engine.dispose()

    return Starlette(
        routes=[
            Route("/healthz", healthz),
            Route("/readyz", readyz),
            Route("/mcp", _MCPEndpoint(manager), methods=["GET", "POST", "DELETE"]),
        ],
        lifespan=lifespan,
    )
