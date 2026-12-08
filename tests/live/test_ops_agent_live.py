"""The real Claude Agent SDK agent against the real MCP server (costs ~$0.01)."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.agents.ops import OpsTask
from agentops.agents.ops_agent_sdk import ClaudeSDKOpsAgent
from agentops.config import Settings
from agentops.db.models import Ticket, ToolCall
from agentops.security.policy import Policy

pytestmark = pytest.mark.live


async def test_sdk_agent_proposes_a_ticket_without_creating_it(
    seeded: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    policy: Policy,
    live_settings: Settings,
    mcp_url: str,
) -> None:
    agent = ClaudeSDKOpsAgent(
        live_settings.model_copy(update={"mcp_url": mcp_url}), policy, sessionmaker
    )
    task = OpsTask(
        run_id=uuid.uuid4(),
        request="Payments returns 500 errors since this morning, open a P1 ticket for backend",
        instruction="Open a P1 ticket for the backend team about payments returning 500 errors.",
        findings=["[knowledge] Runbook runbook-payments-5xx. Service payments, team backend."],
    )

    result = await agent.run(task)

    assert result.proposed_action is not None
    args = result.proposed_action["arguments"]
    assert (args["priority"], args["team"]) == ("P1", "backend")
    assert result.llm_calls[0]["cost_usd"] > 0
    # Held for approval: nothing was created, the refusal is in the audit log.
    assert (
        await seeded.scalars(select(Ticket).where(Ticket.created_by_run.isnot(None)))
    ).first() is None
    rows = (await seeded.scalars(select(ToolCall).where(ToolCall.tool == "create_ticket"))).all()
    assert rows and all(r.status == "denied" for r in rows)
