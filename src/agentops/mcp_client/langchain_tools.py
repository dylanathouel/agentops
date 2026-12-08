"""Load the MCP tools as LangChain tools (langchain-mcp-adapters), for one agent."""

import uuid

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.sessions import McpHttpClientFactory, StreamableHttpConnection

from agentops.mcp_client.client import identity_headers
from agentops.security.policy import Policy


async def load_agent_tools(
    *,
    url: str,
    agent: str,
    run_id: uuid.UUID | None,
    policy: Policy,
    http_client_factory: McpHttpClientFactory | None = None,
) -> list[BaseTool]:
    connection: StreamableHttpConnection = {
        "transport": "streamable_http",
        "url": url,
        # Identity headers: the server checks its policy and audits with them.
        "headers": identity_headers(agent, run_id),
    }
    if http_client_factory is not None:
        connection["httpx_client_factory"] = http_client_factory
    # handle_tool_errors=True: a structured tool error (isError) is given back
    # to the LLM as a tool message it can react to, instead of crashing the run.
    client = MultiServerMCPClient({"agentops": connection}, handle_tool_errors=True)
    tools = await client.get_tools()
    # Client-side policy check: the LLM is only ever shown the allowed tools.
    return [t for t in tools if policy.is_allowed(agent, t.name)]
