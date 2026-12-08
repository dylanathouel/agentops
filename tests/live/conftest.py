"""Fixtures for live tests: a real MCP server listening on a local port."""

import asyncio
import socket
from collections.abc import AsyncIterator

import pytest
import uvicorn

from agentops.config import Settings, get_settings
from agentops.mcp_server.server import create_mcp_app


@pytest.fixture
def live_settings(settings: Settings) -> Settings:
    key = get_settings().anthropic_api_key
    if not key:
        pytest.skip("ANTHROPIC_API_KEY is not set")
    return settings.model_copy(update={"anthropic_api_key": key})


@pytest.fixture
async def mcp_url(live_settings: Settings) -> AsyncIterator[str]:
    """Serve the MCP app on a free port: the Agent SDK's CLI subprocess needs a real URL."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_mcp_app(live_settings), port=port, log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110  # uvicorn exposes a flag, not an Event
        await asyncio.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    await task
