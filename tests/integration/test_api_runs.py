"""The runs API end to end: POST /runs -> approval -> resume, with scripted LLMs.

Real: FastAPI app and its lifespan, background tasks, Postgres checkpointer and
store, the MCP server (in-process) with its approval check and audit log.
"""

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from agentops.db.models import Ticket
from tests.harness import KNOWLEDGE_SCRIPT, REQUEST, Harness, full_plan, knowledge_plan

FINAL = {"completed", "rejected", "failed"}


async def wait_for(
    api: httpx.AsyncClient, run_id: str, statuses: set[str], timeout_s: float = 10
) -> dict[str, Any]:
    """Poll GET /runs/{id} until the run reaches one of `statuses`."""
    async with asyncio.timeout(timeout_s):
        while True:
            run: dict[str, Any] = (await api.get(f"/runs/{run_id}")).json()
            if run["status"] in statuses:
                return run
            await asyncio.sleep(0.05)


async def start_run(api: httpx.AsyncClient, request: str = REQUEST) -> str:
    response = await api.post("/runs", json={"request": request, "user_id": "alice"})
    assert response.status_code == 202
    assert response.json()["status"] == "pending"
    run_id: str = response.json()["run_id"]
    return run_id


async def run_ticket(harness: Harness, run_id: str) -> Ticket | None:
    async with harness.sessionmaker() as session:
        return await session.scalar(
            select(Ticket).where(Ticket.created_by_run == uuid.UUID(run_id))
        )


async def test_approve_resumes_the_run_and_creates_the_ticket(
    api: httpx.AsyncClient, harness: Harness
) -> None:
    harness.primary.script = [full_plan(), *KNOWLEDGE_SCRIPT]
    run_id = await start_run(api)

    paused = await wait_for(api, run_id, {"awaiting_approval", *FINAL})
    assert paused["status"] == "awaiting_approval"
    assert paused["pending_action"]["tool"] == "create_ticket"
    assert paused["pending_action"]["arguments"]["priority"] == "P1"
    assert [s["node"] for s in paused["steps"]] == ["planner", "knowledge_agent", "ops_agent"]
    assert await run_ticket(harness, run_id) is None  # nothing executed yet

    response = await api.post(f"/runs/{run_id}/approve", json={"reviewer": "bob"})
    assert response.status_code == 202
    done = await wait_for(api, run_id, FINAL)

    assert done["status"] == "completed"
    assert done["approval_status"] == "approved"
    ticket = await run_ticket(harness, run_id)
    assert ticket is not None and ticket.priority == "P1" and ticket.team == "backend"
    assert ticket.key in done["result"]
    assert [s["node"] for s in done["steps"]][-3:] == ["approval", "execute_action", "finalizer"]

    # Tokens and cost: 3 scripted calls (planner + 2 knowledge), 1000 in / 200 out
    # each, all on the primary model (Sonnet 5.5: $2 / $10 per million tokens).
    assert (done["input_tokens"], done["output_tokens"]) == (3000, 600)
    assert done["cost_usd"] == pytest.approx(3000 * 2e-6 + 600 * 10e-6)
    assert done["model_used"] == harness.settings.primary_model
    assert done["fallback_used"] is False

    audit = (await api.get(f"/runs/{run_id}/audit")).json()
    assert [(a["agent"], a["tool"], a["status"], a["side"]) for a in audit] == [
        ("knowledge_agent", "search_docs", "ok", "server"),
        ("executor", "create_ticket", "ok", "server"),
    ]


async def test_reject_finishes_the_run_without_executing_the_action(
    api: httpx.AsyncClient, harness: Harness
) -> None:
    harness.primary.script = [full_plan(), *KNOWLEDGE_SCRIPT]
    run_id = await start_run(api)
    await wait_for(api, run_id, {"awaiting_approval"})

    response = await api.post(
        f"/runs/{run_id}/reject", json={"reviewer": "bob", "comment": "already tracked"}
    )
    assert response.status_code == 202
    done = await wait_for(api, run_id, FINAL)

    assert done["status"] == "rejected"
    assert done["approval_status"] == "rejected"
    assert "Rejected by bob" in done["result"]
    assert await run_ticket(harness, run_id) is None
    audit = (await api.get(f"/runs/{run_id}/audit")).json()
    assert "create_ticket" not in [a["tool"] for a in audit]


async def test_a_run_can_be_decided_only_once(api: httpx.AsyncClient, harness: Harness) -> None:
    harness.primary.script = [full_plan(), *KNOWLEDGE_SCRIPT]
    run_id = await start_run(api)
    await wait_for(api, run_id, {"awaiting_approval"})

    # Two reviewers click at the same time: the atomic UPDATE lets only one win.
    first, second = await asyncio.gather(
        api.post(f"/runs/{run_id}/approve", json={"reviewer": "bob"}),
        api.post(f"/runs/{run_id}/approve", json={"reviewer": "eve"}),
    )
    late_reject = await api.post(f"/runs/{run_id}/reject", json={"reviewer": "eve"})

    assert sorted([first.status_code, second.status_code]) == [202, 409]
    assert late_reject.status_code == 409
    await wait_for(api, run_id, FINAL)
    async with harness.sessionmaker() as session:
        tickets = (
            await session.scalars(select(Ticket).where(Ticket.created_by_run == uuid.UUID(run_id)))
        ).all()
    assert len(tickets) == 1


async def test_a_run_without_sensitive_action_completes_without_approval(
    api: httpx.AsyncClient, harness: Harness
) -> None:
    harness.primary.script = [knowledge_plan(), *KNOWLEDGE_SCRIPT]
    run_id = await start_run(api, "What is the runbook for payments 500 errors?")

    done = await wait_for(api, run_id, FINAL)

    assert done["status"] == "completed"
    assert done["pending_action"] is None and done["approval_status"] is None
    assert "runbook-payments-5xx" in done["result"]
    # Approving a run that never asked for it is refused.
    response = await api.post(f"/runs/{run_id}/approve", json={"reviewer": "bob"})
    assert response.status_code == 409


async def test_a_crashing_run_is_marked_failed(api: httpx.AsyncClient, harness: Harness) -> None:
    harness.primary.script = []  # both models have nothing to say: the planner fails
    run_id = await start_run(api)

    done = await wait_for(api, run_id, FINAL)

    assert done["status"] == "failed"
    assert "ScriptExhausted" in done["error"]


async def test_unknown_run_is_404(api: httpx.AsyncClient) -> None:
    unknown = uuid.uuid4()
    assert (await api.get(f"/runs/{unknown}")).status_code == 404
    assert (await api.get(f"/runs/{unknown}/audit")).status_code == 404
    decision = {"reviewer": "bob"}
    assert (await api.post(f"/runs/{unknown}/approve", json=decision)).status_code == 404
    assert (await api.post(f"/runs/{unknown}/reject", json=decision)).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"request": ""},
        {"request": "x" * 2001},
        {"request": "hello", "user_id": "alice; DROP TABLE runs"},
    ],
)
async def test_invalid_run_requests_are_rejected(
    api: httpx.AsyncClient, body: dict[str, Any]
) -> None:
    assert (await api.post("/runs", json=body)).status_code == 422


async def test_user_preferences_reach_the_planner(api: httpx.AsyncClient, harness: Harness) -> None:
    user = f"user-{uuid.uuid4().hex[:6]}"
    response = await api.put(
        f"/users/{user}/preferences", json={"preferences": {"default_team": "data"}}
    )
    assert response.status_code == 204
    harness.primary.script = [knowledge_plan(), *KNOWLEDGE_SCRIPT]

    response = await api.post("/runs", json={"request": "payments runbook?", "user_id": user})
    await wait_for(api, response.json()["run_id"], FINAL)

    planner_prompt = str(harness.primary.received[0][-1].content)
    assert "default_team=data" in planner_prompt
