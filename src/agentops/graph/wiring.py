"""Build the graph's real dependencies (Claude models, MCP over HTTP, SDK ops agent).

Used by the API and the CLI demo. Tests build their own Dependencies instead,
with scripted models and an in-process MCP server.
"""

import uuid

from langchain_core.tools import BaseTool
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.agents.ops_agent_sdk import ClaudeSDKOpsAgent
from agentops.config import Settings
from agentops.graph.nodes import Dependencies
from agentops.llm.models import build_model_pair
from agentops.mcp_client.client import MCPToolClient
from agentops.mcp_client.langchain_tools import load_agent_tools
from agentops.observability.tracing import Tracer
from agentops.security.policy import get_policy


def default_dependencies(
    settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]
) -> Dependencies:
    policy = get_policy(settings.policy_path)

    async def tool_loader(agent: str, run_id: uuid.UUID) -> list[BaseTool]:
        return await load_agent_tools(
            url=settings.mcp_url, agent=agent, run_id=run_id, policy=policy
        )

    def mcp_client_factory(agent: str, run_id: uuid.UUID) -> MCPToolClient:
        return MCPToolClient(
            url=settings.mcp_url,
            agent=agent,
            run_id=run_id,
            policy=policy,
            sessionmaker=sessionmaker,
        )

    return Dependencies(
        settings=settings,
        models=build_model_pair(settings),
        tool_loader=tool_loader,
        ops_agent=ClaudeSDKOpsAgent(settings, policy, sessionmaker),
        sessionmaker=sessionmaker,
        mcp_client_factory=mcp_client_factory,
        tracer=Tracer(settings),
    )
