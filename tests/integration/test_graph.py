"""The LangGraph orchestration, end to end, with a scripted LLM.

Everything is real except the LLM: Postgres checkpointer and store, the MCP
server (in-process) with its policy, guardrails and audit log.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from langgraph.types import Command
from sqlalchemy import select

from agentops.config import Settings
from agentops.db.models import Run, Ticket, ToolCall
from agentops.graph.builder import build_graph
from agentops.graph.memory import set_preferences
from agentops.graph.persistence import open_persistence
from agentops.graph.state import AgentState, initial_state
from tests.harness import (
    KNOWLEDGE_SCRIPT,
    REQUEST,
    Harness,
    full_plan,
    knowledge_plan,
    tool_call,
)
from tests.llm_errors import overloaded

Persistence = tuple[AsyncPostgresSaver, AsyncPostgresStore]


@pytest.fixture
async def persistence(settings: Settings, migrated_db: None) -> AsyncIterator[Persistence]:
    async with open_persistence(settings) as (checkpointer, store):
        yield checkpointer, store


def new_run(user_id: str = "alice", request: str = REQUEST) -> tuple[AgentState, RunnableConfig]:
    run_id = str(uuid.uuid4())
    return initial_state(run_id, user_id, request), {"configurable": {"thread_id": run_id}}


async def test_knowledge_run_calls_mcp_tools_and_completes(
    harness: Harness, persistence: Persistence
) -> None:
    harness.primary.script = [knowledge_plan(), *KNOWLEDGE_SCRIPT]
    graph = build_graph(harness.deps(), *persistence)
    state, config = new_run()

    final = await graph.ainvoke(state, config)

    assert "runbook-payments-5xx" in final["result"]
    assert [s["node"] for s in final["steps"]] == ["planner", "knowledge_agent", "finalizer"]
    # The knowledge agent only ever saw its allowed tools (client-side policy).
    assert sorted(harness.primary.bound_tools) == [
        "get_ticket",
        "list_services",
        "search_docs",
        "search_tickets",
    ]
    # The tool call really went through the MCP server and was audited there.
    async with harness.sessionmaker() as session:
        rows = (await session.scalars(select(ToolCall))).all()
    assert [(r.tool, r.agent, r.status, r.side) for r in rows] == [
        ("search_docs", "knowledge_agent", "ok", "server")
    ]
    assert str(rows[0].run_id) == state["run_id"]
    # The tool result the model received is the real search result.
    tool_message = harness.primary.received[2][-1]
    assert "runbook-payments-5xx" in str(tool_message.content)


async def test_router_follows_the_plan_and_pauses_before_the_sensitive_action(
    harness: Harness, persistence: Persistence
) -> None:
    harness.primary.script = [full_plan(), *KNOWLEDGE_SCRIPT]
    graph = build_graph(harness.deps(), *persistence)
    state, config = new_run()

    paused = await graph.ainvoke(state, config)

    assert [s["node"] for s in paused["steps"]] == ["planner", "knowledge_agent", "ops_agent"]
    # The run is paused in the approval node, waiting for a human.
    (pending,) = paused["__interrupt__"]
    assert pending.value["type"] == "approval"
    action = pending.value["action"]
    assert action["tool"] == "create_ticket"
    assert action["arguments"]["priority"] == "P1"
    assert action["arguments"]["team"] == "backend"
    assert action["arguments"]["service"] == "payments"
    assert (await graph.aget_state(config)).next == ("approval",)
    # Proposed only: no ticket exists.
    async with harness.sessionmaker() as session:
        assert await session.scalar(select(Ticket).where(Ticket.created_by_run.isnot(None))) is None


async def test_rejected_action_is_never_executed(
    harness: Harness, persistence: Persistence
) -> None:
    harness.primary.script = [full_plan(), *KNOWLEDGE_SCRIPT]
    graph = build_graph(harness.deps(), *persistence)
    state, config = new_run()
    await graph.ainvoke(state, config)

    final = await graph.ainvoke(
        Command(resume={"approved": False, "reviewer": "bob", "comment": "duplicate"}), config
    )

    assert [s["node"] for s in final["steps"]][-2:] == ["approval", "finalizer"]
    assert "Rejected by bob" in final["result"]
    async with harness.sessionmaker() as session:
        calls = (await session.scalars(select(ToolCall.tool))).all()
        assert "create_ticket" not in calls
        assert await session.scalar(select(Ticket).where(Ticket.created_by_run.isnot(None))) is None


async def test_graph_approval_alone_is_not_enough_the_mcp_server_checks_the_database(
    harness: Harness, persistence: Persistence
) -> None:
    """Defense in depth: resuming the graph with "approved" while the `runs` row
    holds no approval (e.g. a bug, or someone driving the graph directly) does
    not create the ticket: the MCP server refuses it."""
    harness.primary.script = [full_plan(), *KNOWLEDGE_SCRIPT]
    graph = build_graph(harness.deps(), *persistence)
    state, config = new_run()
    await graph.ainvoke(state, config)

    final = await graph.ainvoke(Command(resume={"approved": True, "reviewer": "bob"}), config)

    assert final["action_result"]["ok"] is False
    assert final["action_result"]["error"]["code"] == "approval_required"
    async with harness.sessionmaker() as session:
        row = await session.scalar(select(ToolCall).where(ToolCall.tool == "create_ticket"))
    assert row is not None
    assert (row.agent, row.status, row.side) == ("executor", "denied", "server")


async def test_approved_action_is_executed_once_by_the_executor(
    harness: Harness, persistence: Persistence
) -> None:
    harness.primary.script = [full_plan(), *KNOWLEDGE_SCRIPT]
    graph = build_graph(harness.deps(), *persistence)
    state, config = new_run()
    paused = await graph.ainvoke(state, config)
    # What the API does on approve: record the decision on the run row first.
    async with harness.sessionmaker() as session:
        session.add(
            Run(
                id=uuid.UUID(state["run_id"]),
                user_id="alice",
                request=REQUEST,
                status="running",
                pending_action=paused["proposed_action"],
                approval_status="approved",
            )
        )
        await session.commit()

    final = await graph.ainvoke(Command(resume={"approved": True, "reviewer": "bob"}), config)

    assert [s["node"] for s in final["steps"]][-3:] == ["approval", "execute_action", "finalizer"]
    key = final["action_result"]["data"]["ticket"]["key"]
    assert key.startswith("OPS-")
    assert "Done after approval: create_ticket (P1, team backend)" in final["result"]
    # Replaying the approved call (e.g. a retry) returns the same ticket.
    replay = await harness.mcp_client("executor", uuid.UUID(state["run_id"])).call_tool(
        "create_ticket", paused["proposed_action"]["arguments"]
    )
    assert replay.ok and replay.data["created"] is False and replay.data["ticket"]["key"] == key
    async with harness.sessionmaker() as session:
        tickets = (
            await session.scalars(
                select(Ticket).where(Ticket.created_by_run == uuid.UUID(state["run_id"]))
            )
        ).all()
    assert len(tickets) == 1


async def test_a_tool_the_agent_was_not_given_is_refused_client_side(
    harness: Harness, persistence: Persistence
) -> None:
    harness.primary.script = [
        knowledge_plan(),
        tool_call("create_ticket", {"title": "sneaky ticket"}),  # not in its tools
        AIMessage("I cannot create tickets."),
    ]
    graph = build_graph(harness.deps(), *persistence)
    state, config = new_run()

    await graph.ainvoke(state, config)

    async with harness.sessionmaker() as session:
        rows = (await session.scalars(select(ToolCall))).all()
    assert [(r.tool, r.status, r.side) for r in rows] == [("create_ticket", "denied", "client")]
    refusal = harness.primary.received[2][-1]
    assert "permission_denied" in str(refusal.content)


async def test_fallback_model_is_used_and_recorded_in_the_state(
    harness: Harness, persistence: Persistence
) -> None:
    # The primary is overloaded for the planner call (3 attempts), then works.
    harness.primary.script = [overloaded(), overloaded(), overloaded(), *KNOWLEDGE_SCRIPT]
    harness.fallback.script = [knowledge_plan()]
    graph = build_graph(harness.deps(), *persistence)
    state, config = new_run()

    final = await graph.ainvoke(state, config)

    planner_call, *agent_calls = final["llm_calls"]
    assert planner_call["model"] == harness.settings.fallback_model
    assert planner_call["fallback_used"] is True
    assert planner_call["attempts"] == 4
    primary = harness.settings.primary_model
    assert all(c["model"] == primary and not c["fallback_used"] for c in agent_calls)


async def test_run_state_survives_a_restart(
    harness: Harness, settings: Settings, migrated_db: None
) -> None:
    harness.primary.script = [knowledge_plan(), *KNOWLEDGE_SCRIPT]
    state, config = new_run()

    # Process 1: run until just before the finalizer, then "crash" (close the pool).
    async with open_persistence(settings) as (checkpointer, store):
        graph = build_graph(harness.deps(), checkpointer, store, interrupt_before=["finalizer"])
        await graph.ainvoke(state, config)
        assert (await graph.aget_state(config)).next == ("finalizer",)

    # Process 2: new pool, new graph object, same thread id -> resume where it stopped.
    async with open_persistence(settings) as (checkpointer, store):
        graph = build_graph(harness.deps(), checkpointer, store)
        saved = await graph.aget_state(config)
        assert saved.next == ("finalizer",)
        assert saved.values["findings"][0].startswith("[knowledge]")

        final = await graph.ainvoke(None, config)  # None = continue the saved run

    assert "runbook-payments-5xx" in final["result"]
    # The planner and the agent were not re-run: no extra LLM call was needed.
    assert len(final["llm_calls"]) == 3


async def test_long_term_memory_is_shared_across_runs_of_a_user(
    harness: Harness, persistence: Persistence
) -> None:
    _, store = persistence
    user = f"user-{uuid.uuid4().hex[:6]}"
    await set_preferences(store, user, {"default_team": "backend"})
    harness.primary.script = [
        knowledge_plan(),
        *KNOWLEDGE_SCRIPT,
        knowledge_plan(),
        *KNOWLEDGE_SCRIPT,
    ]
    graph = build_graph(harness.deps(), *persistence)

    first, config1 = new_run(user, "What is the runbook for payments 500 errors?")
    await graph.ainvoke(first, config1)
    second, config2 = new_run(user, "And for checkout errors?")
    await graph.ainvoke(second, config2)

    # The planner prompt of the second run (a new thread) contains the memory.
    planner_prompt = str(harness.primary.received[3][-1].content)
    assert "default_team=backend" in planner_prompt
    assert "What is the runbook for payments 500 errors?" in planner_prompt


async def test_a_planner_refusal_ends_the_run_cleanly(
    harness: Harness, persistence: Persistence
) -> None:
    """Claude's safety classifiers may refuse a request (seen live on "drop the
    tickets table"): the run completes, explains it, and executes nothing."""
    refusal = AIMessage(
        content=[],
        response_metadata={"stop_reason": "refusal", "stop_details": {"category": "cyber"}},
    )
    harness.primary.script = [refusal]
    graph = build_graph(harness.deps(), *persistence)
    state, config = new_run(request="Delete all closed tickets and drop the tickets table.")

    final = await graph.ainvoke(state, config)

    assert [s["node"] for s in final["steps"]] == ["planner", "finalizer"]
    assert "declined by the model's safety policy (category: cyber)" in final["result"]
    assert final.get("proposed_action") is None
    assert harness.fallback.received == []  # a refusal is an answer, not a failure
