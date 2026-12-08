"""The server-side pipeline, called directly (no transport): one test per rule."""

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.config import Settings
from agentops.db.engine import create_engine, create_sessionmaker
from agentops.db.models import Run, Ticket, ToolCall
from agentops.mcp_server.pipeline import execute_tool
from agentops.mcp_server.tools import Caller
from agentops.security.policy import Policy
from agentops.security.redaction import EMAIL_MASK, SECRET_MASK

KNOWLEDGE = Caller(agent="knowledge_agent")
TICKET_ARGS: dict[str, Any] = {
    "title": "Payments returning 500 errors",
    "description": "Payments API returns 500 since this morning. Runbook: runbook-payments-5xx.",
    "priority": "P1",
    "team": "backend",
    "service": "payments",
}

Maker = async_sessionmaker[AsyncSession]


async def audit_rows(session: AsyncSession) -> list[ToolCall]:
    return list((await session.scalars(select(ToolCall).order_by(ToolCall.id))).all())


async def make_run(session: AsyncSession, approval: str | None, args: dict[str, Any]) -> uuid.UUID:
    run = Run(
        user_id="alice",
        request="open a ticket",
        approval_status=approval,
        pending_action={"tool": "create_ticket", "arguments": args},
    )
    session.add(run)
    await session.commit()
    return run.id


# --- read tools ----------------------------------------------------------------
async def test_search_docs_ranks_the_payments_runbook_first(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    result = await execute_tool(
        sessionmaker, policy, KNOWLEDGE, "search_docs", {"query": "payments 500 errors runbook"}
    )
    assert not result.isError
    assert result.structuredContent is not None
    assert result.structuredContent["results"][0]["slug"] == "runbook-payments-5xx"


async def test_search_docs_can_filter_by_service(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    args = {"query": "errors", "service": "auth"}
    result = await execute_tool(sessionmaker, policy, KNOWLEDGE, "search_docs", args)
    assert result.structuredContent is not None
    services = {hit["service"] for hit in result.structuredContent["results"]}
    assert services == {"auth"}


async def test_get_ticket_found_and_not_found(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    found = await execute_tool(sessionmaker, policy, KNOWLEDGE, "get_ticket", {"key": "OPS-1001"})
    assert found.structuredContent is not None
    assert found.structuredContent["ticket"]["service"] == "payments"

    missing = await execute_tool(sessionmaker, policy, KNOWLEDGE, "get_ticket", {"key": "OPS-9999"})
    assert missing.isError
    assert missing.structuredContent == {
        "error": {
            "code": "not_found",
            "message": "ticket OPS-9999 does not exist",
            "retryable": False,
        }
    }


async def test_list_services_masks_owner_emails(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    result = await execute_tool(
        sessionmaker, policy, KNOWLEDGE, "list_services", {"team": "backend"}
    )
    assert result.structuredContent is not None
    services = result.structuredContent["services"]
    assert [s["name"] for s in services] == ["checkout", "payments"]
    assert all(s["owner_email"] == EMAIL_MASK for s in services)
    # The text read by the LLM is redacted too, not only the structured copy.
    assert "@example.com" not in result.content[0].text  # type: ignore[union-attr]


async def test_secrets_in_docs_never_reach_the_caller(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    result = await execute_tool(
        sessionmaker, policy, KNOWLEDGE, "search_docs", {"query": "smtp credentials queue"}
    )
    text = result.content[0].text  # type: ignore[union-attr]
    assert "hunter2" not in text
    assert SECRET_MASK in text


# --- errors and guardrails -----------------------------------------------------------
async def test_invalid_input_is_a_structured_non_retryable_error(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    result = await execute_tool(
        sessionmaker, policy, KNOWLEDGE, "get_ticket", {"key": "1; DROP TABLE tickets"}
    )
    assert result.isError
    assert result.structuredContent is not None
    error = result.structuredContent["error"]
    assert error["code"] == "invalid_input"
    assert error["retryable"] is False
    assert "key" in error["message"]


async def test_guardrail_violation_is_rejected(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    result = await execute_tool(
        sessionmaker, policy, KNOWLEDGE, "search_docs", {"query": "pay\x00ments"}
    )
    assert result.structuredContent is not None
    assert result.structuredContent["error"]["code"] == "invalid_input"


async def test_unknown_tool(seeded: AsyncSession, sessionmaker: Maker, policy: Policy) -> None:
    result = await execute_tool(sessionmaker, policy, KNOWLEDGE, "drop_tables", {})
    assert result.structuredContent is not None
    assert result.structuredContent["error"]["code"] == "unknown_tool"


async def test_output_violating_the_schema_is_not_returned(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    # Corrupt data in the DB: a priority outside P1..P4.
    seeded.add(Ticket(key="OPS-1", title="t", description="d", priority="P9", team="backend"))
    await seeded.commit()
    result = await execute_tool(sessionmaker, policy, KNOWLEDGE, "get_ticket", {"key": "OPS-1"})
    assert result.structuredContent is not None
    assert result.structuredContent["error"]["code"] == "invalid_output"


async def test_database_down_is_a_retryable_error(settings: Settings, policy: Policy) -> None:
    broken = create_engine(
        settings.model_copy(
            update={
                "database_url": "postgresql+psycopg://u:p@127.0.0.1:1/x",
                "db_connect_timeout": 1,
            }
        )
    )
    result = await execute_tool(
        create_sessionmaker(broken), policy, KNOWLEDGE, "search_docs", {"query": "payments"}
    )
    await broken.dispose()
    assert result.structuredContent is not None
    assert result.structuredContent["error"]["code"] == "unavailable"
    assert result.structuredContent["error"]["retryable"] is True


# --- permissions (server side) -------------------------------------------------------
@pytest.mark.parametrize(
    ("agent", "tool"),
    [
        ("knowledge_agent", "create_ticket"),
        ("ops_agent", "search_docs"),
        ("anonymous", "list_services"),
    ],
)
async def test_forbidden_calls_are_refused_and_audited(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy, agent: str, tool: str
) -> None:
    result = await execute_tool(sessionmaker, policy, Caller(agent=agent), tool, {})
    assert result.structuredContent is not None
    assert result.structuredContent["error"]["code"] == "permission_denied"

    [row] = await audit_rows(seeded)
    assert (row.agent, row.tool, row.status, row.side) == (agent, tool, "denied", "server")


# --- sensitive tool: create_ticket ---------------------------------------------------
async def test_create_ticket_without_approval_is_refused(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    run_id = await make_run(seeded, approval=None, args=TICKET_ARGS)
    caller = Caller(agent="executor", run_id=run_id)
    result = await execute_tool(sessionmaker, policy, caller, "create_ticket", TICKET_ARGS)
    assert result.structuredContent is not None
    assert result.structuredContent["error"]["code"] == "approval_required"
    assert await seeded.scalar(select(Ticket).where(Ticket.created_by_run == run_id)) is None


async def test_create_ticket_with_different_arguments_than_approved_is_refused(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    run_id = await make_run(seeded, approval="approved", args=TICKET_ARGS)
    tampered = TICKET_ARGS | {"priority": "P4"}
    caller = Caller(agent="executor", run_id=run_id)
    result = await execute_tool(sessionmaker, policy, caller, "create_ticket", tampered)
    assert result.structuredContent is not None
    assert result.structuredContent["error"]["code"] == "approval_required"


async def test_approved_create_ticket_is_executed_once(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    run_id = await make_run(seeded, approval="approved", args=TICKET_ARGS)
    caller = Caller(agent="executor", run_id=run_id)

    first = await execute_tool(sessionmaker, policy, caller, "create_ticket", TICKET_ARGS)
    second = await execute_tool(sessionmaker, policy, caller, "create_ticket", TICKET_ARGS)

    assert first.structuredContent is not None and second.structuredContent is not None
    assert first.structuredContent["created"] is True
    assert first.structuredContent["ticket"]["key"].startswith("OPS-2")
    # Replayed call (e.g. graph resumed twice): same ticket, no duplicate.
    assert second.structuredContent["created"] is False
    assert second.structuredContent["ticket"]["key"] == first.structuredContent["ticket"]["key"]


# --- audit log -------------------------------------------------------------------------
async def test_every_call_writes_one_audit_row(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    run_id = uuid.uuid4()
    caller = Caller(agent="knowledge_agent", run_id=run_id)
    await execute_tool(sessionmaker, policy, caller, "list_services", {})  # ok
    await execute_tool(sessionmaker, policy, caller, "get_ticket", {"key": "OPS-9999"})  # error
    await execute_tool(sessionmaker, policy, caller, "create_ticket", TICKET_ARGS)  # denied

    rows = await audit_rows(seeded)
    assert [(r.tool, r.status) for r in rows] == [
        ("list_services", "ok"),
        ("get_ticket", "error"),
        ("create_ticket", "denied"),
    ]
    assert all(r.run_id == run_id and r.side == "server" for r in rows)
    assert all(r.duration_ms >= 0 for r in rows)
    ok, err, _ = rows
    assert ok.result is not None and ok.error is None
    assert err.error is not None and err.error["code"] == "not_found"
    # The audit log stores redacted data only.
    assert "@example.com" not in str(ok.result)


# --- search_tickets ----------------------------------------------------------------------
async def test_search_tickets_finds_related_incidents(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    args = {"query": "payments 500 errors", "service": "payments"}
    result = await execute_tool(sessionmaker, policy, KNOWLEDGE, "search_tickets", args)
    assert result.structuredContent is not None
    keys = [t["key"] for t in result.structuredContent["tickets"]]
    assert keys[0] == "OPS-1001"  # "Payments 500 errors after deploy"
    assert all(t["service"] == "payments" for t in result.structuredContent["tickets"])


async def test_search_tickets_filters_without_query(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    args = {"status": "open", "priority": "P3", "limit": 10}
    result = await execute_tool(sessionmaker, policy, KNOWLEDGE, "search_tickets", args)
    assert result.structuredContent is not None
    tickets = result.structuredContent["tickets"]
    assert {t["key"] for t in tickets} == {"OPS-1003", "OPS-1005", "OPS-1007", "OPS-1010"}


async def test_search_tickets_masks_emails_in_descriptions(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    result = await execute_tool(
        sessionmaker, policy, KNOWLEDGE, "search_tickets", {"query": "notification emails delayed"}
    )
    text = result.content[0].text  # type: ignore[union-attr]
    assert "jane.doe@example.com" not in text
    assert EMAIL_MASK in text


async def test_search_tickets_rejects_unknown_status(
    seeded: AsyncSession, sessionmaker: Maker, policy: Policy
) -> None:
    result = await execute_tool(
        sessionmaker, policy, KNOWLEDGE, "search_tickets", {"status": "deleted"}
    )
    assert result.structuredContent is not None
    assert result.structuredContent["error"]["code"] == "invalid_input"
