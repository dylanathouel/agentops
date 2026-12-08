"""Run the MCP server:  uv run python -m agentops.mcp_server"""

import uvicorn

from agentops.config import get_settings
from agentops.mcp_server.server import create_mcp_app


def main() -> None:
    settings = get_settings()
    uvicorn.run(create_mcp_app(settings), host=settings.mcp_host, port=settings.mcp_port)


if __name__ == "__main__":
    main()
