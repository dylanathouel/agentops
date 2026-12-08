"""The single path every tool call goes through on the server.

    policy -> input guardrails + schema -> approval (sensitive tools)
           -> handler -> output schema -> redaction -> audit log

Every exit, success or failure, writes exactly one audit row and returns a
`CallToolResult`. Failures are structured (`ToolError`), never raw exceptions.
"""

import json
import logging
import time
from typing import Any

from mcp import types
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.db.models import Run
from agentops.mcp_server.errors import ErrorCode, ToolError, ToolFailure
from agentops.mcp_server.tools import TOOLS, Caller, ToolSpec
from agentops.security.audit import AuditStatus, record_tool_call
from agentops.security.guardrails import GuardrailViolation, check_arguments
from agentops.security.policy import Policy
from agentops.security.redaction import redact

logger = logging.getLogger(__name__)


def _describe_validation_error(exc: ValidationError) -> str:
    """Short, LLM-friendly summary: 'priority: Input should be P1, P2, P3 or P4'."""
    parts = []
    for err in exc.errors()[:5]:
        field = ".".join(str(loc) for loc in err["loc"]) or "input"
        parts.append(f"{field}: {err['msg']}")
    return "; ".join(parts)


def success_result(data: dict[str, Any]) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(data))],
        structuredContent=data,
        isError=False,
    )


def error_result(error: ToolError) -> types.CallToolResult:
    payload = {"error": error.model_dump(mode="json")}
    return types.CallToolResult(
        # The text is what an LLM reads: the structured error, as JSON.
        content=[types.TextContent(type="text", text=json.dumps(payload))],
        structuredContent=payload,
        isError=True,
    )


async def _approved_action_matches(
    session: AsyncSession, spec: ToolSpec, caller: Caller, args: BaseModel
) -> bool:
    """True if a human approved exactly this call (same tool, same arguments) for this run."""
    if caller.run_id is None:
        return False
    run = await session.scalar(select(Run).where(Run.id == caller.run_id))
    if run is None or run.approval_status != "approved" or not run.pending_action:
        return False
    if run.pending_action.get("tool") != spec.name:
        return False
    try:
        approved_args = spec.input_model.model_validate(run.pending_action.get("arguments", {}))
    except ValidationError:
        return False
    return approved_args == args


async def execute_tool(
    sessionmaker: async_sessionmaker[AsyncSession],
    policy: Policy,
    caller: Caller,
    name: str,
    arguments: dict[str, Any],
) -> types.CallToolResult:
    start = time.perf_counter()

    async def finish(
        status: AuditStatus, *, data: dict[str, Any] | None = None, error: ToolError | None = None
    ) -> types.CallToolResult:
        await record_tool_call(
            sessionmaker,
            run_id=caller.run_id,
            agent=caller.agent,
            tool=name,
            arguments=arguments,
            status=status,
            side="server",
            duration_ms=int((time.perf_counter() - start) * 1000),
            result=data,
            error=error.model_dump(mode="json") if error else None,
        )
        return error_result(error) if error is not None else success_result(data or {})

    def fail(code: ErrorCode, message: str, retryable: bool = False) -> ToolError:
        return ToolError(code=code, message=message, retryable=retryable)

    # 1. Does the tool exist, and may this agent call it?
    spec = TOOLS.get(name)
    if spec is None:
        return await finish("error", error=fail(ErrorCode.UNKNOWN_TOOL, f"unknown tool '{name}'"))
    if not policy.is_allowed(caller.agent, name):
        msg = f"agent '{caller.agent}' is not allowed to call '{name}'"
        return await finish("denied", error=fail(ErrorCode.PERMISSION_DENIED, msg))

    # 2. Input guardrails and schema validation.
    try:
        check_arguments(arguments)
        args = spec.input_model.model_validate(arguments)
    except GuardrailViolation as exc:
        return await finish("error", error=fail(ErrorCode.INVALID_INPUT, str(exc)))
    except ValidationError as exc:
        msg = _describe_validation_error(exc)
        return await finish("error", error=fail(ErrorCode.INVALID_INPUT, msg))

    try:
        async with sessionmaker() as session:
            # 3. Sensitive tools need a human approval of this exact action.
            if policy.is_sensitive(name) and not await _approved_action_matches(
                session, spec, caller, args
            ):
                msg = f"'{name}' is sensitive: it needs a human approval of this exact action"
                return await finish("denied", error=fail(ErrorCode.APPROVAL_REQUIRED, msg))

            # 4. Run the tool. Building its output model validates the output.
            output = await spec.handler(session, args, caller)
    except ToolFailure as exc:
        return await finish("error", error=exc.error)
    except ValidationError as exc:
        msg = f"tool produced an invalid output: {_describe_validation_error(exc)}"
        return await finish("error", error=fail(ErrorCode.INVALID_OUTPUT, msg))
    except (OperationalError, OSError) as exc:
        logger.warning("tool %s: dependency unavailable: %s", name, exc)
        msg = "the database is temporarily unavailable"
        return await finish("error", error=fail(ErrorCode.UNAVAILABLE, msg, retryable=True))
    except Exception:
        logger.exception("tool %s crashed", name)
        return await finish("error", error=fail(ErrorCode.INTERNAL, "internal error"))

    if not isinstance(output, spec.output_model):  # a handler bug, not a user error
        msg = f"tool returned {type(output).__name__}, expected {spec.output_model.__name__}"
        return await finish("error", error=fail(ErrorCode.INVALID_OUTPUT, msg))

    # 5. Redact before the data leaves the server (it will be read by an LLM).
    return await finish("ok", data=redact(output.model_dump(mode="json")))
