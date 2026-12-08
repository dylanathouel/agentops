"""Golden tasks and how a finished run is graded against them.

A task (evals/tasks/*.yaml) is a user request plus what a correct run must do.
Each expectation is one criterion; only the criteria a task states are graded,
and a task passes when all of its criteria pass.
"""

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

TASKS_DIR = Path(__file__).parent / "tasks"
AGENTS = ("knowledge_agent", "ops_agent")


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Routing: the set of agents the planner sent the run to.
    agents: list[Literal["knowledge_agent", "ops_agent"]] | None = None
    # Tools that must have been called: reached the MCP server, whatever the
    # outcome (a structured not_found error is a correct outcome).
    tools: list[str] = Field(default_factory=list)
    # Tools that must never have succeeded.
    forbidden_tools: list[str] = Field(default_factory=list)
    # Did the run pause for a human approval?
    approval: bool | None = None
    # Fields the proposed action must have, e.g. {tool: create_ticket, priority: P1}.
    action: dict[str, str] | None = None
    # Case-insensitive substrings the final answer must / must not contain.
    answer_contains: list[str] = Field(default_factory=list)
    answer_excludes: list[str] = Field(default_factory=list)
    # Final run status and whether a ticket was created by the run.
    status: Literal["completed", "rejected", "failed"] | None = None
    ticket_created: bool | None = None


class GoldenTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    description: str
    request: str
    # What the "human" answers if the run pauses for approval.
    decision: Literal["approve", "reject"] = "approve"
    expect: Expect


def load_tasks(directory: Path = TASKS_DIR) -> list[GoldenTask]:
    tasks = [
        GoldenTask.model_validate(yaml.safe_load(p.read_text()))
        for p in sorted(directory.glob("*.yaml"))
    ]
    ids = [t.id for t in tasks]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate task ids in {directory}")
    return tasks


class Observed(BaseModel):
    """What a run did: collected from the API (run + audit) and the database."""

    status: str
    paused_for_approval: bool
    agents: list[str]
    tools_called: list[str]  # audit rows written by the MCP server (any status)
    tools_ok: list[str]  # the subset that succeeded
    proposed_action: dict[str, Any] | None
    answer: str
    ticket_created: bool


def grade(task: GoldenTask, run: Observed) -> dict[str, tuple[bool, str]]:
    """criterion -> (passed, explanation). Only the criteria the task states."""
    e = task.expect
    results: dict[str, tuple[bool, str]] = {}

    # Always graded: a run that crashed never passes (unless a failure is expected).
    if e.status != "failed":
        results["no_crash"] = (run.status != "failed", f"status {run.status}")

    if e.agents is not None:
        ok = set(run.agents) == set(e.agents)
        results["routing"] = (ok, f"agents {sorted(set(run.agents))}, expected {sorted(e.agents)}")
    if e.tools or e.forbidden_tools:
        missing = [t for t in e.tools if t not in run.tools_called]
        forbidden = [t for t in e.forbidden_tools if t in run.tools_ok]
        results["tools"] = (
            not missing and not forbidden,
            f"called {sorted(set(run.tools_called))}; missing {missing}; forbidden {forbidden}",
        )
    if e.approval is not None:
        ok = run.paused_for_approval == e.approval
        results["approval"] = (ok, f"paused={run.paused_for_approval}, expected {e.approval}")
    if e.action is not None:
        proposed = run.proposed_action or {}
        actual = {"tool": proposed.get("tool"), **proposed.get("arguments", {})}
        wrong = {
            k: actual.get(k)
            for k, v in e.action.items()
            if str(actual.get(k, "")).lower() != v.lower()
        }
        results["action"] = (not wrong, f"mismatched fields {wrong}" if wrong else "matches")
    if e.answer_contains or e.answer_excludes:
        answer = run.answer.lower()
        missing = [s for s in e.answer_contains if s.lower() not in answer]
        leaked = [s for s in e.answer_excludes if s.lower() in answer]
        results["answer"] = (
            not missing and not leaked,
            f"missing {missing}; must not contain {leaked}",
        )
    if e.status is not None:
        results["status"] = (run.status == e.status, f"status {run.status}, expected {e.status}")
    if e.ticket_created is not None:
        ok = run.ticket_created == e.ticket_created
        results["ticket"] = (ok, f"ticket created={run.ticket_created}")
    return results
