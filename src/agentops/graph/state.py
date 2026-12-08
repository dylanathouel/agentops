"""The typed state of one run, as stored by the checkpointer after every node.

Fields annotated with `operator.add` are *appended to* by nodes (a node returns
only its new items); the other fields are overwritten.
"""

import operator
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import BaseModel, Field

AgentName = Literal["knowledge_agent", "ops_agent"]


class PlanStep(BaseModel):
    agent: AgentName
    instruction: str = Field(description="Precise instruction for the agent.", max_length=600)


class Plan(BaseModel):
    """Structured output of the planner."""

    steps: list[PlanStep] = Field(min_length=1, max_length=4)


class AgentState(TypedDict):
    # Input of the run.
    run_id: str
    user_id: str
    request: str
    # Set by the planner, advanced by each agent node.
    plan: NotRequired[list[dict[str, Any]]]
    current_step: NotRequired[int]
    # What the agents found, in order ("[knowledge] ...", "[ops] ...").
    findings: Annotated[list[str], operator.add]
    # Sensitive action proposed by the ops agent: {"tool": ..., "arguments": {...}}.
    proposed_action: NotRequired[dict[str, Any] | None]
    # The human decision, given when the run is resumed:
    # {"approved": bool, "reviewer": str, "comment": str | None}.
    approval: NotRequired[dict[str, Any]]
    # Outcome of the approved action: {"ok": bool, "data": {...}, "error": {...}}.
    action_result: NotRequired[dict[str, Any]]
    # Final answer for the user.
    result: NotRequired[str]
    # One entry per LLM call: node, model actually used, fallback flag, tokens...
    llm_calls: Annotated[list[dict[str, Any]], operator.add]
    # Human-readable log of the run, returned by GET /runs/{id}.
    steps: Annotated[list[dict[str, Any]], operator.add]


def initial_state(run_id: str, user_id: str, request: str) -> AgentState:
    return AgentState(
        run_id=run_id, user_id=user_id, request=request, findings=[], llm_calls=[], steps=[]
    )
