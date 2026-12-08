"""Interface of the ops agent, implemented with the Claude Agent SDK (phase 4)
and by a rule-based fake for tests and offline evals."""

import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, Field


@dataclass(frozen=True)
class OpsTask:
    run_id: uuid.UUID
    request: str
    instruction: str
    findings: list[str]


class OpsResult(BaseModel):
    summary: str
    # The sensitive call the agent wants to make, held for human approval:
    # {"tool": "create_ticket", "arguments": {...}}. None if nothing to approve.
    proposed_action: dict[str, Any] | None = None
    tools_called: list[str] = Field(default_factory=list)
    llm_calls: list[dict[str, Any]] = Field(default_factory=list)


class OpsAgent(Protocol):
    async def run(self, task: OpsTask) -> OpsResult: ...
