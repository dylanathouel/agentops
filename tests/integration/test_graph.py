"""The LangGraph orchestration, end to end, with a scripted LLM.

Everything is real except the LLM: Postgres checkpointer and store, the MCP
server (in-process) with its policy, guardrails and audit log.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.agents.ops_agent_fake import FakeOpsAgent
from agentops.config import Settings
from agentops.db.models import Ticket, ToolCall
from agentops.graph.builder import build_graph
from agentops.graph.memory import set_preferences
from agentops.graph.nodes import Dependencies
from agentops.graph.persistence import open_persistence
from agentops.graph.state import AgentState, Plan, PlanStep, initial_state
from agentops.llm.fake import ScriptedChatModel
from agentops.llm.resilience import ModelPair
from agentops.mcp_client.client import HttpClientFactory
from agentops.mcp_client.langchain_tools import load_agent_tools
from agentops.security.policy import Policy
from tests.conftest import MCP_URL
from tests.llm_errors import overloaded

REQUEST = (
    "The payments service returns 500 errors since this morning, find the runbook "
    "and open a P1 ticket for the backend team"
)


def tool_call(name: str, args: dict[str, Any]) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": f"call_{uuid.uuid4().hex[:8]}"}]
    )


def knowledge_plan() -> Plan:
    return Plan(steps=[PlanStep(agent="knowledge_agent", instruction="Find the payments runbook")])


def full_plan() -> Plan:
    return Plan(
        steps=[
            PlanStep(agent="knowledge_agent", instruction="Find the payments 500 runbook"),
            PlanStep(agent="ops_agent", instruction="Open a P1 ticket for backend on payments"),
        ]
    )


KNOWLEDGE_SCRIPT: list[Any] = [
    tool_call("search_docs", {"query": "payments 500 errors runbook"}),
    AIMessage("The runbook is runbook-payments-5xx: check pool, provider, recent deploys."),
]


class Harness:
    """Builds graphs on fresh persistence, with scripted models."""

    def __init__(
        self,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        policy: Policy,
        http_factory: HttpClientFactory,
    ) -> None:
        self.settings = settings.model_copy(update={"llm_retry_base_s": 0})
        self.sessionmaker = sessionmaker
        self.policy = policy
        self.http_factory = http_factory
        self.primary = ScriptedChatModel()
        self.fallback = ScriptedChatModel()

    def deps(self) -> Dependencies:
        async def tool_loader(agent: str, run_id: uuid.UUID) -> list[Any]:
            return await load_agent_tools(
                url=MCP_URL,
                agent=agent,
                run_id=run_id,
                policy=self.policy,
                http_client_factory=self.http_factory,
            )

        return Dependencies(
            settings=self.settings,
            models=ModelPair("primary-model", self.primary, "fallback-model", self.fallback),
            tool_loader=tool_loader,
            ops_agent=FakeOpsAgent(),
            sessionmaker=self.sessionmaker,
        )


@pytest.fixture
async def harness(
    seeded: AsyncSession,
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    policy: Policy,
    http_factory: HttpClientFactory,
) -> Harness:
    return Harness(settings, sessionmaker, policy, http_factory)


@pytest.fixture
async def persistence(
    settings: Settings, migrated_db: None
) -> AsyncIterator[tuple[AsyncPostgresSaver, AsyncPostgresStore]]:
    async with open_persistence(settings) as (checkpointer, store):
        yield checkpointer, store


def new_run(user_id: str = "alice", request: str = REQUEST) -> tuple[AgentState, RunnableConfig]:
    run_id = str(uuid.uuid4())
    return initial_state(run_id, user_id, request), {"configurable": {"thread_id": run_id}}


async def test_knowledge_run_calls_mcp_tools_and_completes(
    harness: Harness, persistence: tuple[AsyncPostgresSaver, AsyncPostgresStore]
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


async def test_router_follows_the_plan_and_ops_proposes_without_executing(
    harness: Harness, persistence: tuple[AsyncPostgresSaver, AsyncPostgresStore]
) -> None:
    harness.primary.script = [full_plan(), *KNOWLEDGE_SCRIPT]
    graph = build_graph(harness.deps(), *persistence)
    state, config = new_run()

    final = await graph.ainvoke(state, config)

    assert [s["node"] for s in final["steps"]] == [
        "planner",
        "knowledge_agent",
        "ops_agent",
        "finalizer",
    ]
    action = final["proposed_action"]
    assert action["tool"] == "create_ticket"
    assert action["arguments"]["priority"] == "P1"
    assert action["arguments"]["team"] == "backend"
    assert action["arguments"]["service"] == "payments"
    # Proposed only: no ticket exists (execution needs a human approval, phase 5).
    async with harness.sessionmaker() as session:
        assert await session.scalar(select(Ticket).where(Ticket.created_by_run.isnot(None))) is None


async def test_a_tool_the_agent_was_not_given_is_refused_client_side(
    harness: Harness, persistence: tuple[AsyncPostgresSaver, AsyncPostgresStore]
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
    harness: Harness, persistence: tuple[AsyncPostgresSaver, AsyncPostgresStore]
) -> None:
    # The primary is overloaded for the planner call (3 attempts), then works.
    harness.primary.script = [overloaded(), overloaded(), overloaded(), *KNOWLEDGE_SCRIPT]
    harness.fallback.script = [knowledge_plan()]
    graph = build_graph(harness.deps(), *persistence)
    state, config = new_run()

    final = await graph.ainvoke(state, config)

    planner_call, *agent_calls = final["llm_calls"]
    assert planner_call["model"] == "fallback-model"
    assert planner_call["fallback_used"] is True
    assert planner_call["attempts"] == 4
    assert all(c["model"] == "primary-model" and not c["fallback_used"] for c in agent_calls)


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
    harness: Harness, persistence: tuple[AsyncPostgresSaver, AsyncPostgresStore]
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
