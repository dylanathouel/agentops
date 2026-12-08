"""Graph dependencies for tests: everything real except the LLMs.

Scripted chat models replace Claude, FakeOpsAgent replaces the Agent SDK
subprocess; the MCP server (policy, guardrails, approval check, audit) runs
in-process over the real streamable HTTP protocol.
"""

import uuid
from typing import Any

from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.agents.ops_agent_fake import FakeOpsAgent
from agentops.config import Settings
from agentops.graph.nodes import Dependencies
from agentops.graph.state import Plan, PlanStep
from agentops.llm.fake import ScriptedChatModel
from agentops.llm.resilience import ModelPair
from agentops.mcp_client.client import HttpClientFactory, MCPToolClient
from agentops.mcp_client.langchain_tools import load_agent_tools
from agentops.security.policy import Policy

MCP_URL = "http://mcp.test/mcp"

REQUEST = (
    "The payments service returns 500 errors since this morning, find the runbook "
    "and open a P1 ticket for the backend team"
)


def tool_call(name: str, args: dict[str, Any]) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": f"call_{uuid.uuid4().hex[:8]}"}]
    )


def knowledge_plan() -> Plan:
    return Plan(steps=[PlanStep(agent="knowledge_agent", instruction="Find the payments runbook")])


def full_plan() -> Plan:
    return Plan(
        steps=[
            PlanStep(agent="knowledge_agent", instruction="Find the payments 500 runbook"),
            PlanStep(agent="ops_agent", instruction="Open a P1 ticket for backend on payments"),
        ]
    )


KNOWLEDGE_SCRIPT: list[Any] = [
    tool_call("search_docs", {"query": "payments 500 errors runbook"}),
    AIMessage("The runbook is runbook-payments-5xx: check pool, provider, recent deploys."),
]


class Harness:
    """Builds graph dependencies with scripted models (named like the real ones)."""

    def __init__(
        self,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        policy: Policy,
        http_factory: HttpClientFactory,
    ) -> None:
        self.settings = settings.model_copy(update={"llm_retry_base_s": 0})
        self.sessionmaker = sessionmaker
        self.policy = policy
        self.http_factory = http_factory
        self.primary = ScriptedChatModel()
        self.fallback = ScriptedChatModel()

    def mcp_client(self, agent: str, run_id: uuid.UUID) -> MCPToolClient:
        return MCPToolClient(
            url=MCP_URL,
            agent=agent,
            run_id=run_id,
            policy=self.policy,
            sessionmaker=self.sessionmaker,
            http_client_factory=self.http_factory,
        )

    def deps(self) -> Dependencies:
        async def tool_loader(agent: str, run_id: uuid.UUID) -> list[Any]:
            return await load_agent_tools(
                url=MCP_URL,
                agent=agent,
                run_id=run_id,
                policy=self.policy,
                http_client_factory=self.http_factory,
            )

        s = self.settings
        return Dependencies(
            settings=s,
            models=ModelPair(s.primary_model, self.primary, s.fallback_model, self.fallback),
            tool_loader=tool_loader,
            ops_agent=FakeOpsAgent(),
            sessionmaker=self.sessionmaker,
            mcp_client_factory=self.mcp_client,
        )
