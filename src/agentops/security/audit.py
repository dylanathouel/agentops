"""Audit log writer: one `tool_calls` row per tool call, whatever the outcome."""

import logging
import uuid
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.db.models import ToolCall
from agentops.security.redaction import redact

logger = logging.getLogger(__name__)

AuditStatus = Literal["ok", "error", "denied"]
AuditSide = Literal["client", "server"]


async def record_tool_call(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    run_id: uuid.UUID | None,
    agent: str,
    tool: str,
    arguments: dict[str, Any],
    status: AuditStatus,
    side: AuditSide,
    duration_ms: int,
    result: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
) -> None:
    """Write the audit row in its own transaction.

    Arguments and results are redacted: the audit log must not become a second
    copy of the secrets we hide from the LLM. A failure to write the audit row is
    logged but never raised, so auditing can't break a tool call.
    """
    row = ToolCall(
        run_id=run_id,
        agent=agent,
        tool=tool,
        arguments=redact(arguments),
        result=redact(result) if result is not None else None,
        error=error,
        status=status,
        side=side,
        duration_ms=duration_ms,
    )
    try:
        async with sessionmaker() as session:
            session.add(row)
            await session.commit()
    except Exception:
        logger.exception("failed to write audit row for %s/%s", agent, tool)
