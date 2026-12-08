"""MCP client used by the platform to call tools on behalf of one agent in one run.

Client-side permission check: before any network call, the policy is checked
here too. A forbidden call is refused locally (and audited with side="client"),
and `list_tools` only returns the tools the agent may use, so its LLM never
even sees the others. The server checks again: defense in depth.
"""

import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.mcp_server.errors import ErrorCode, ToolError
from agentops.security.audit import record_tool_call
from agentops.security.policy import Policy

# Builds the httpx client used for the MCP connection. Tests inject one that
# talks to the server in-process (httpx.ASGITransport) instead of over the network.
HttpClientFactory = Callable[[dict[str, str]], httpx.AsyncClient]


def default_http_client(headers: dict[str, str]) -> httpx.AsyncClient:
    return httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(30.0))


@dataclass
class ToolResult:
    ok: bool
    data: dict[str, Any]
    error: ToolError | None = None


def is_connection_error(exc: BaseException) -> bool:
    """True for network failures, even when wrapped in an ExceptionGroup.

    The SDK transport runs inside an anyio task group, which wraps errors in
    (possibly nested) ExceptionGroups.
    """
    if isinstance(exc, BaseExceptionGroup):
        return any(is_connection_error(e) for e in exc.exceptions)
    return isinstance(exc, httpx.HTTPError | OSError)


def identity_headers(agent: str, run_id: uuid.UUID | None) -> dict[str, str]:
    headers = {"X-Agent-Id": agent}
    if run_id is not None:
        headers["X-Run-Id"] = str(run_id)
    return headers


def parse_result(result: types.CallToolResult) -> ToolResult:
    data = result.structuredContent or {}
    if result.isError:
        if "error" in data:
            return ToolResult(ok=False, data=data, error=ToolError.model_validate(data["error"]))
        # An error the SDK produced itself (not our pipeline): plain text only.
        text = " ".join(c.text for c in result.content if isinstance(c, types.TextContent))
        return ToolResult(
            ok=False, data=data, error=ToolError(code=ErrorCode.INTERNAL, message=text)
        )
    return ToolResult(ok=True, data=data)


class MCPToolClient:
    def __init__(
        self,
        *,
        url: str,
        agent: str,
        run_id: uuid.UUID | None,
        policy: Policy,
        sessionmaker: async_sessionmaker[AsyncSession],
        http_client_factory: HttpClientFactory = default_http_client,
    ) -> None:
        self.url = url
        self.agent = agent
        self.run_id = run_id
        self.policy = policy
        self.sessionmaker = sessionmaker
        self.http_client_factory = http_client_factory

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[ClientSession]:
        # The server is stateless: one short connection per operation is enough.
        http_client = self.http_client_factory(identity_headers(self.agent, self.run_id))
        async with (
            http_client,
            streamable_http_client(self.url, http_client=http_client) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session

    async def list_tools(self) -> list[types.Tool]:
        async with self._session() as session:
            tools = (await session.list_tools()).tools
        return [t for t in tools if self.policy.is_allowed(self.agent, t.name)]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        if not self.policy.is_allowed(self.agent, name):
            error = ToolError(
                code=ErrorCode.PERMISSION_DENIED,
                message=f"agent '{self.agent}' is not allowed to call '{name}'",
            )
            await record_tool_call(
                self.sessionmaker,
                run_id=self.run_id,
                agent=self.agent,
                tool=name,
                arguments=arguments,
                status="denied",
                side="client",
                duration_ms=0,
                error=error.model_dump(mode="json"),
            )
            return ToolResult(ok=False, data={}, error=error)

        start = time.perf_counter()
        try:
            async with self._session() as session:
                result = await session.call_tool(name, arguments)
        except Exception as exc:
            if not is_connection_error(exc):
                raise
            # The server itself is unreachable: no server-side audit row can
            # exist, so record the failure here.
            error = ToolError(
                code=ErrorCode.UNAVAILABLE,
                message=f"MCP server unreachable at {self.url}",
                retryable=True,
            )
            await record_tool_call(
                self.sessionmaker,
                run_id=self.run_id,
                agent=self.agent,
                tool=name,
                arguments=arguments,
                status="error",
                side="client",
                duration_ms=int((time.perf_counter() - start) * 1000),
                error=error.model_dump(mode="json"),
            )
            return ToolResult(ok=False, data={}, error=error)
        return parse_result(result)
