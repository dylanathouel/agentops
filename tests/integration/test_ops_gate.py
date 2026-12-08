"""The ops agent's permission gate (the Agent SDK `can_use_tool` callback)."""

import uuid
from typing import Any

from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny, ToolPermissionContext
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.agents.ops_agent_sdk import HELD_FOR_APPROVAL, OpsPermissionGate
from agentops.db.models import Ticket, ToolCall
from agentops.security.policy import Policy

CONTEXT = ToolPermissionContext(tool_use_id="toolu_1")
TICKET: dict[str, Any] = {
    "title": "Payments returning 500 errors",
    "description": "Payments returns 500 since 9am. Runbook: runbook-payments-5xx.",
    "priority": "P1",
    "team": "backend",
    "service": "payments",
}


def gate(policy: Policy, sessionmaker: async_sessionmaker[AsyncSession]) -> OpsPermissionGate:
    return OpsPermissionGate(policy, uuid.uuid4(), sessionmaker)


async def audit(session: AsyncSession) -> list[tuple[str, str, str, str | None]]:
    rows = (await session.scalars(select(ToolCall).order_by(ToolCall.id))).all()
    return [(r.tool, r.status, r.side, (r.error or {}).get("code")) for r in rows]


async def test_create_ticket_is_captured_not_executed(
    db_session: AsyncSession, sessionmaker: async_sessionmaker[AsyncSession], policy: Policy
) -> None:
    g = gate(policy, sessionmaker)
    decision = await g("mcp__agentops__create_ticket", TICKET, CONTEXT)

    assert isinstance(decision, PermissionResultDeny)
    assert decision.message == HELD_FOR_APPROVAL
    assert decision.interrupt is False  # the agent may still answer with a summary
    assert g.proposed_action == {"tool": "create_ticket", "arguments": TICKET}
    assert await audit(db_session) == [("create_ticket", "denied", "client", "approval_required")]
    assert (await db_session.scalars(select(Ticket))).first() is None


async def test_invalid_ticket_is_refused_so_the_model_can_fix_it(
    db_session: AsyncSession, sessionmaker: async_sessionmaker[AsyncSession], policy: Policy
) -> None:
    g = gate(policy, sessionmaker)
    decision = await g("mcp__agentops__create_ticket", TICKET | {"priority": "urgent"}, CONTEXT)

    assert isinstance(decision, PermissionResultDeny)
    assert "priority" in decision.message
    assert g.proposed_action is None
    assert await audit(db_session) == [("create_ticket", "denied", "client", "invalid_input")]


async def test_only_the_first_valid_proposal_is_kept(
    db_session: AsyncSession, sessionmaker: async_sessionmaker[AsyncSession], policy: Policy
) -> None:
    g = gate(policy, sessionmaker)
    await g("mcp__agentops__create_ticket", TICKET, CONTEXT)
    await g("mcp__agentops__create_ticket", TICKET | {"priority": "P4"}, CONTEXT)
    assert g.proposed_action is not None
    assert g.proposed_action["arguments"]["priority"] == "P1"


async def test_tools_outside_the_policy_are_denied(
    db_session: AsyncSession, sessionmaker: async_sessionmaker[AsyncSession], policy: Policy
) -> None:
    g = gate(policy, sessionmaker)
    for name in (
        "mcp__agentops__search_docs",  # exists, but not allowed for ops_agent
        "mcp__other__delete_everything",  # another MCP server
        "Bash",  # a built-in Claude Code tool
    ):
        assert isinstance(await g(name, {}, CONTEXT), PermissionResultDeny)
    assert [row[1:] for row in await audit(db_session)] == [
        ("denied", "client", "permission_denied")
    ] * 3


async def test_allowed_read_tool_is_allowed(
    db_session: AsyncSession, sessionmaker: async_sessionmaker[AsyncSession], policy: Policy
) -> None:
    decision = await gate(policy, sessionmaker)("mcp__agentops__get_ticket", {}, CONTEXT)
    assert isinstance(decision, PermissionResultAllow)
