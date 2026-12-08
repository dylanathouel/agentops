"""The nodes of the graph. Each node reads the state and returns only the
fields it changes; LangGraph merges them and checkpoints the new state."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.agents.knowledge_agent import run_knowledge_agent
from agentops.agents.ops import OpsAgent, OpsTask
from agentops.config import Settings
from agentops.graph import prompts
from agentops.graph.memory import load_memory, remember_run, render_memory
from agentops.graph.state import AgentState, Plan
from agentops.llm.resilience import ModelPair, invoke_with_fallback
from agentops.llm.usage import call_record

# Loads the MCP tools an agent may use, for one run: (agent, run_id) -> tools.
ToolLoader = Callable[[str, uuid.UUID], Awaitable[list[BaseTool]]]


@dataclass
class Dependencies:
    """Everything the nodes need from the outside world; tests inject fakes."""

    settings: Settings
    models: ModelPair
    tool_loader: ToolLoader
    ops_agent: OpsAgent
    sessionmaker: async_sessionmaker[AsyncSession]


def log_step(node: str, detail: str) -> dict[str, Any]:
    return {"node": node, "detail": detail, "at": datetime.now(UTC).isoformat()}


def route(state: AgentState) -> str:
    """After the planner and after each agent: run the next planned step, or finish."""
    plan = state.get("plan", [])
    index = state.get("current_step", 0)
    return str(plan[index]["agent"]) if index < len(plan) else "finalizer"


class AgentNodes:
    def __init__(self, deps: Dependencies) -> None:
        self.deps = deps

    async def planner(self, state: AgentState, runtime: Runtime[None]) -> dict[str, Any]:
        assert runtime.store is not None  # noqa: S101  # the graph is compiled with a store
        memory = await load_memory(runtime.store, state["user_id"])
        messages = [
            SystemMessage(prompts.PLANNER),
            HumanMessage(f"{render_memory(memory)}\n\nUser request: {state['request']}"),
        ]

        async def call(model: BaseChatModel) -> Any:
            # json_schema = the API's native structured outputs (no forced tool call).
            structured = model.with_structured_output(Plan, method="json_schema", include_raw=True)
            return await structured.ainvoke(messages)

        out, info = await invoke_with_fallback(
            self.deps.models,
            call,
            max_attempts=self.deps.settings.llm_max_attempts,
            retry_base_s=self.deps.settings.llm_retry_base_s,
        )
        if out["parsed"] is None:
            raise ValueError(f"planner returned an invalid plan: {out['parsing_error']}")
        plan: Plan = out["parsed"]
        summary = "; ".join(f"{s.agent}: {s.instruction}" for s in plan.steps)
        return {
            "plan": [s.model_dump() for s in plan.steps],
            "current_step": 0,
            "llm_calls": [call_record("planner", info, out["raw"])],
            "steps": [log_step("planner", f"{len(plan.steps)} step(s) - {summary}")],
        }

    async def knowledge_agent(self, state: AgentState) -> dict[str, Any]:
        index = state.get("current_step", 0)
        step = state.get("plan", [])[index]
        run_id = uuid.UUID(state["run_id"])
        settings = self.deps.settings
        result = await run_knowledge_agent(
            models=self.deps.models,
            tools=await self.deps.tool_loader("knowledge_agent", run_id),
            request=state["request"],
            instruction=step["instruction"],
            findings=state.get("findings", []),
            run_id=run_id,
            sessionmaker=self.deps.sessionmaker,
            max_iterations=settings.knowledge_max_iterations,
            max_attempts=settings.llm_max_attempts,
            retry_base_s=settings.llm_retry_base_s,
        )
        tools = ", ".join(result.tools_called) or "no tool"
        return {
            "findings": [f"[knowledge] {result.answer}"],
            "current_step": index + 1,
            "llm_calls": result.llm_calls,
            "steps": [log_step("knowledge_agent", f"used {tools}")],
        }

    async def ops_agent(self, state: AgentState) -> dict[str, Any]:
        index = state.get("current_step", 0)
        step = state.get("plan", [])[index]
        result = await self.deps.ops_agent.run(
            OpsTask(
                run_id=uuid.UUID(state["run_id"]),
                request=state["request"],
                instruction=step["instruction"],
                findings=state.get("findings", []),
            )
        )
        return {
            "findings": [f"[ops] {result.summary}"],
            "proposed_action": result.proposed_action,
            "current_step": index + 1,
            "llm_calls": result.llm_calls,
            "steps": [log_step("ops_agent", result.summary)],
        }

    async def finalizer(self, state: AgentState, runtime: Runtime[None]) -> dict[str, Any]:
        # Deterministic on purpose: no extra LLM call (cost, latency) and no risk
        # of the final answer contradicting what the agents actually did.
        lines = [f"Request: {state['request']}", "", "Findings:"]
        lines += [f"- {f}" for f in state.get("findings", [])] or ["- none"]
        action = state.get("proposed_action")
        if action:
            args = action["arguments"]
            lines += [
                "",
                f"Proposed action: {action['tool']} ({args.get('priority')}, "
                f"team {args.get('team')}): {args.get('title')}",
            ]
        result = "\n".join(lines)

        assert runtime.store is not None  # noqa: S101
        outcome = f"proposed {action['tool']}" if action else "answered"
        await remember_run(runtime.store, state["user_id"], state["request"], outcome)
        return {"result": result, "steps": [log_step("finalizer", "run completed")]}
