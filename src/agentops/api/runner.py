"""Drive runs of the graph in the background and mirror their progress in `runs`.

The graph's checkpointer is the source of truth for a run's state; the `runs`
row is a read model for the API (status, steps, tokens, cost), updated after
every node, so GET /runs/{id} shows progress while the run executes.

Run statuses:
    pending -> running -> awaiting_approval -> running -> completed | rejected | failed
                       \\-> completed | failed  (when no approval is needed)
"""

import logging
import uuid
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.db.models import Run
from agentops.graph.state import AgentState, initial_state
from agentops.llm.pricing import run_cost

logger = logging.getLogger(__name__)


def progress_fields(values: dict[str, Any]) -> dict[str, Any]:
    """The `runs` columns derived from the graph state: steps, tokens, cost, models."""
    calls: list[dict[str, Any]] = values.get("llm_calls", [])
    models = sorted({c["model"] for c in calls})
    return {
        "steps": values.get("steps", []),
        "input_tokens": sum(c.get("input_tokens", 0) for c in calls),
        "output_tokens": sum(c.get("output_tokens", 0) for c in calls),
        "cost_usd": run_cost(calls),
        "model_used": ",".join(models)[:64] or None,
        "fallback_used": any(c.get("fallback_used") for c in calls),
    }


def final_fields(values: dict[str, Any], interrupted: bool) -> dict[str, Any]:
    """Status (and result or pending action) once the graph has stopped."""
    if interrupted:
        return {"status": "awaiting_approval", "pending_action": values.get("proposed_action")}
    fields: dict[str, Any] = {"result": values.get("result")}
    approval = values.get("approval")
    action_result = values.get("action_result")
    if approval is not None and not approval.get("approved"):
        fields["status"] = "rejected"
    elif action_result is not None and not action_result.get("ok"):
        fields["status"] = "failed"
        fields["error"] = f"approved action failed: {action_result.get('error')}"
    else:
        fields["status"] = "completed"
    return fields


class RunExecutor:
    def __init__(
        self,
        graph: CompiledStateGraph[AgentState, Any, Any, Any],
        sessionmaker: async_sessionmaker[AsyncSession],
    ) -> None:
        self.graph = graph
        self.sessionmaker = sessionmaker

    async def _update(self, run_id: uuid.UUID, **fields: Any) -> None:
        async with self.sessionmaker() as session:
            await session.execute(update(Run).where(Run.id == run_id).values(**fields))
            await session.commit()

    async def start(self, run_id: uuid.UUID) -> None:
        async with self.sessionmaker() as session:
            run = await session.scalar(select(Run).where(Run.id == run_id))
        if run is None:
            logger.error("run %s vanished before it started", run_id)
            return
        await self._update(run_id, status="running")
        await self._drive(run_id, initial_state(str(run_id), run.user_id, run.request))

    async def resume(self, run_id: uuid.UUID, decision: dict[str, Any]) -> None:
        """Continue a paused run: `interrupt()` in the approval node returns `decision`."""
        await self._drive(run_id, Command(resume=decision))

    async def _drive(self, run_id: uuid.UUID, graph_input: Any) -> None:
        config: RunnableConfig = {"configurable": {"thread_id": str(run_id)}}
        try:
            # stream_mode="values": the full state after each node.
            async for values in self.graph.astream(graph_input, config, stream_mode="values"):
                await self._update(run_id, **progress_fields(values))
            snapshot = await self.graph.aget_state(config)
        except Exception as exc:
            # The last checkpoint is kept: the run could be retried from there.
            logger.exception("run %s failed", run_id)
            await self._update(run_id, status="failed", error=f"{type(exc).__name__}: {exc}")
            return
        await self._update(run_id, **final_fields(snapshot.values, bool(snapshot.interrupts)))
