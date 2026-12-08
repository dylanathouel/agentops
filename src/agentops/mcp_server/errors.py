"""Structured tool errors.

Tools never let raw exceptions reach the client: every failure becomes a
`ToolError` with a stable code, a message an LLM can act on, and a `retryable`
flag that tells the caller whether trying again can help.
"""

from enum import StrEnum

from pydantic import BaseModel


class ErrorCode(StrEnum):
    UNKNOWN_TOOL = "unknown_tool"
    PERMISSION_DENIED = "permission_denied"  # policy refuses this agent/tool pair
    APPROVAL_REQUIRED = "approval_required"  # sensitive tool without human approval
    INVALID_INPUT = "invalid_input"  # schema or guardrail violation
    NOT_FOUND = "not_found"
    INVALID_OUTPUT = "invalid_output"  # the tool produced data violating its schema
    UNAVAILABLE = "unavailable"  # a dependency (DB) is down: retrying may help
    INTERNAL = "internal"


class ToolError(BaseModel):
    code: ErrorCode
    message: str
    retryable: bool = False


class ToolFailure(Exception):
    """Raised by tool handlers for expected failures (e.g. ticket not found)."""

    def __init__(self, code: ErrorCode, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.error = ToolError(code=code, message=message, retryable=retryable)
