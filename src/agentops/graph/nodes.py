"""The nodes of the graph. Each node reads the state and returns only the
fields it changes; LangGraph merges them and checkpoints the new state."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_result,
    stop_after_attempt,
    wait_exponential,
)

from agentops.agents.knowledge_agent import run_knowledge_agent
from agentops.agents.ops import OpsAgent, OpsTask
from agentops.config import Settings
from agentops.graph import prompts
from agentops.graph.memory import load_memory, remember_run, render_memory
from agentops.graph.state import AgentState, Plan
from agentops.llm.pricing import call_cost
from agentops.llm.resilience import ModelPair, invoke_with_fallback
from agentops.llm.usage import call_record
from agentops.mcp_client.client import MCPToolClient, ToolResult
from agentops.observability.tracing import Tracer

# Loads the MCP tools an agent may use, for one run: (agent, run_id) -> tools.
ToolLoader = Callable[[str, uuid.UUID], Awaitable[list[BaseTool]]]
# Builds an MCP client for one agent in one run: (agent, run_id) -> client.
MCPClientFactory = Callable[[str, uuid.UUID], MCPToolClient]

EXECUTOR = "executor"  # identity of the deterministic node that runs approved actions


@dataclass
class Dependencies:
    """Everything the nodes need from the outside world; tests inject fakes."""

    settings: Settings
    models: ModelPair
    tool_loader: ToolLoader
    ops_agent: OpsAgent
    sessionmaker: async_sessionmaker[AsyncSession]
    mcp_client_factory: MCPClientFactory
    tracer: Tracer = field(default_factory=Tracer)  # disabled by default


def log_step(node: str, detail: str) -> dict[str, Any]:
    return {"node": node, "detail": detail, "at": datetime.now(UTC).isoformat()}


def route(state: AgentState) -> str:
    """After the planner and after each agent: run the next planned step, or finish.

    A proposed sensitive action that has not been decided yet always goes to
    the approval node first.
    """
    if state.get("proposed_action") and state.get("approval") is None:
        return "approval"
    plan = state.get("plan", [])
    index = state.get("current_step", 0)
    return str(plan[index]["agent"]) if index < len(plan) else "finalizer"


def route_after_approval(state: AgentState) -> str:
    approval = state.get("approval") or {}
    return "execute_action" if approval.get("approved") else route(state)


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
        record = call_record("planner", info, out["raw"])
        metadata = out["raw"].response_metadata if out["raw"] is not None else {}
        if metadata.get("stop_reason") == "refusal":
            # Claude's safety classifiers declined the request (e.g. a destructive
            # one). Not an error: the run ends cleanly and nothing is executed.
            category = (metadata.get("stop_details") or {}).get("category", "unspecified")
            return {
                "plan": [],
                "current_step": 0,
                "findings": [
                    f"[planner] The request was declined by the model's safety policy "
                    f"(category: {category}). Nothing was executed."
                ],
                "llm_calls": [record],
                "steps": [log_step("planner", f"request declined (refusal: {category})")],
            }
        if out["parsed"] is None:
            raise ValueError(f"planner returned an invalid plan: {out['parsing_error']}")
        plan: Plan = out["parsed"]
        summary = "; ".join(f"{s.agent}: {s.instruction}" for s in plan.steps)
        return {
            "plan": [s.model_dump() for s in plan.steps],
            "current_step": 0,
            "llm_calls": [record],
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
        task = OpsTask(
            run_id=uuid.UUID(state["run_id"]),
            request=state["request"],
            instruction=step["instruction"],
            findings=state.get("findings", []),
        )
        # The Agent SDK calls Claude itself (not through LangChain): report its
        # usage and cost to Langfuse explicitly, as one generation.
        with self.deps.tracer.observe("ops_agent", "generation", task.instruction) as obs:
            result = await self.deps.ops_agent.run(task)
            for call in result.llm_calls:
                obs.update(
                    model=call["model"],
                    output=result.summary,
                    usage_details={
                        "input": call["input_tokens"],
                        "output": call["output_tokens"],
                        "cache_read_input_tokens": call["cache_read_tokens"],
                        "cache_creation_input_tokens": call["cache_creation_tokens"],
                    },
                    cost_details={"total": call_cost(call)},
                    metadata={
                        "tools_called": result.tools_called,
                        "proposed_action": result.proposed_action,
                        "turns": call["attempts"],
                    },
                )
        return {
            "findings": [f"[ops] {result.summary}"],
            "proposed_action": result.proposed_action,
            "current_step": index + 1,
            "llm_calls": result.llm_calls,
            "steps": [log_step("ops_agent", result.summary)],
        }

    async def approval(self, state: AgentState) -> dict[str, Any]:
        """Pause the run until a human approves or rejects the proposed action.

        On resume, LangGraph re-executes this node from the start and
        `interrupt` returns the human decision (from Command(resume=...)).
        So this node must do nothing else: any code before `interrupt`
        would run twice.
        """
        decision = interrupt({"type": "approval", "action": state.get("proposed_action")})
        verdict = "approved" if decision.get("approved") else "rejected"
        return {
            "approval": decision,
            "steps": [log_step("approval", f"{verdict} by {decision.get('reviewer', 'unknown')}")],
        }

    async def execute_action(self, state: AgentState) -> dict[str, Any]:
        """Run the approved action, deterministically: no LLM decides anything here.

        The MCP server re-checks that this exact action was approved for this run,
        and create_ticket is idempotent per run, so a replay never duplicates it.
        Retries only on retryable (transient) tool errors.
        """
        action = state.get("proposed_action") or {}
        client = self.deps.mcp_client_factory(EXECUTOR, uuid.UUID(state["run_id"]))
        retrying = AsyncRetrying(
            stop=stop_after_attempt(self.deps.settings.llm_max_attempts),
            wait=wait_exponential(multiplier=self.deps.settings.llm_retry_base_s, max=20),
            retry=retry_if_result(lambda r: r.error is not None and r.error.retryable),
        )
        result: ToolResult
        with self.deps.tracer.observe(action["tool"], "tool", action["arguments"]) as obs:
            try:
                result = await retrying(client.call_tool, action["tool"], action["arguments"])
            except RetryError as exc:  # still failing after the last attempt
                result = exc.last_attempt.result()
            outcome = {
                "ok": result.ok,
                "data": result.data,
                "error": result.error.model_dump(mode="json") if result.error else None,
            }
            obs.update(output=outcome, level="DEFAULT" if result.ok else "ERROR")
        if result.ok:
            detail = f"{action['tool']} succeeded: {result.data.get('ticket', {}).get('key')}"
        else:
            detail = f"{action['tool']} failed: {result.error.message if result.error else '?'}"
        return {"action_result": outcome, "steps": [log_step("execute_action", detail)]}

    async def finalizer(self, state: AgentState, runtime: Runtime[None]) -> dict[str, Any]:
        # Deterministic on purpose: no extra LLM call (cost, latency) and no risk
        # of the final answer contradicting what the agents actually did.
        lines = [f"Request: {state['request']}", "", "Findings:"]
        lines += [f"- {f}" for f in state.get("findings", [])] or ["- none"]
        outcome = "answered"
        action = state.get("proposed_action")
        if action:
            args = action["arguments"]
            what = (
                f"{action['tool']} ({args.get('priority')}, team {args.get('team')}): "
                f"{args.get('title')}"
            )
            approval = state.get("approval") or {}
            executed = state.get("action_result") or {}
            if not approval.get("approved"):
                outcome = f"{action['tool']} rejected"
                lines += ["", f"Rejected by {approval.get('reviewer', 'a human')}: {what}"]
            elif executed.get("ok"):
                key = executed["data"].get("ticket", {}).get("key")
                outcome = f"{action['tool']} done ({key})"
                lines += ["", f"Done after approval: {what} -> {key}"]
            else:
                outcome = f"{action['tool']} failed"
                lines += ["", f"Approved but failed: {what} -> {executed.get('error')}"]
        result = "\n".join(lines)

        assert runtime.store is not None  # noqa: S101
        await remember_run(runtime.store, state["user_id"], state["request"], outcome)
        return {"result": result, "steps": [log_step("finalizer", "run completed")]}
