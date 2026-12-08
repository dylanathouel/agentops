"""The runs API: start a run, follow it, approve or reject its sensitive action, audit it.

Runs execute in the background (FastAPI BackgroundTasks): POST returns 202 at
once with the run id, and the client polls GET /runs/{id}.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, HTTPException, Path, Query, Request, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.api.runner import RunExecutor
from agentops.api.schemas import (
    ID_PATTERN,
    AuditEntry,
    Decision,
    Preferences,
    RunCreate,
    RunCreated,
    RunOut,
    RunSummary,
)
from agentops.db.models import Run, ToolCall
from agentops.graph.memory import set_preferences

router = APIRouter(tags=["runs"])


def _sessionmaker(request: Request) -> async_sessionmaker[AsyncSession]:
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    return sessionmaker


def _executor(request: Request) -> RunExecutor:
    executor: RunExecutor = request.app.state.executor
    return executor


def _run_out(run: Run) -> RunOut:
    return RunOut(
        run_id=run.id,
        user_id=run.user_id,
        request=run.request,
        status=run.status,
        pending_action=run.pending_action,
        approval_status=run.approval_status,
        steps=run.steps,
        result=run.result,
        model_used=run.model_used,
        fallback_used=run.fallback_used,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        cost_usd=run.cost_usd,
        error=run.error,
        created_at=run.created_at,
        updated_at=run.updated_at,
    )


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
async def create_run(body: RunCreate, request: Request, background: BackgroundTasks) -> RunCreated:
    async with _sessionmaker(request)() as session:
        run = Run(user_id=body.user_id, request=body.request, status="pending")
        session.add(run)
        await session.commit()
    background.add_task(_executor(request).start, run.id)
    return RunCreated(run_id=run.id, status="pending")


@router.get("/runs")
async def list_runs(
    request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> list[RunSummary]:
    """The most recent runs first (used by the web UI's history)."""
    async with _sessionmaker(request)() as session:
        runs = (
            await session.scalars(select(Run).order_by(Run.created_at.desc(), Run.id).limit(limit))
        ).all()
    return [
        RunSummary(
            run_id=r.id,
            user_id=r.user_id,
            request=r.request,
            status=r.status,
            cost_usd=r.cost_usd,
            created_at=r.created_at,
        )
        for r in runs
    ]


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, request: Request) -> RunOut:
    async with _sessionmaker(request)() as session:
        run = await session.scalar(select(Run).where(Run.id == run_id))
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    return _run_out(run)


async def _decide(
    run_id: uuid.UUID,
    approved: bool,
    body: Decision,
    request: Request,
    background: BackgroundTasks,
) -> RunCreated:
    # One atomic UPDATE: of two concurrent decisions on the same run, exactly
    # one matches `status = 'awaiting_approval'`; the other gets a 409.
    # approval_status is written before the graph resumes: the MCP server
    # reads it to allow the sensitive call.
    async with _sessionmaker(request)() as session:
        decided = await session.scalar(
            update(Run)
            .where(Run.id == run_id, Run.status == "awaiting_approval")
            .values(approval_status="approved" if approved else "rejected", status="running")
            .returning(Run.id)
        )
        await session.commit()
        if decided is None:
            exists = await session.scalar(select(Run.id).where(Run.id == run_id))
            if exists is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
            raise HTTPException(status.HTTP_409_CONFLICT, "run is not awaiting approval")

    decision: dict[str, Any] = {
        "approved": approved,
        "reviewer": body.reviewer,
        "comment": body.comment,
    }
    background.add_task(_executor(request).resume, run_id, decision)
    return RunCreated(run_id=run_id, status="running")


@router.post("/runs/{run_id}/approve", status_code=status.HTTP_202_ACCEPTED)
async def approve_run(
    run_id: uuid.UUID, body: Decision, request: Request, background: BackgroundTasks
) -> RunCreated:
    return await _decide(run_id, True, body, request, background)


@router.post("/runs/{run_id}/reject", status_code=status.HTTP_202_ACCEPTED)
async def reject_run(
    run_id: uuid.UUID, body: Decision, request: Request, background: BackgroundTasks
) -> RunCreated:
    return await _decide(run_id, False, body, request, background)


@router.get("/runs/{run_id}/audit")
async def get_audit(run_id: uuid.UUID, request: Request) -> list[AuditEntry]:
    async with _sessionmaker(request)() as session:
        if await session.scalar(select(Run.id).where(Run.id == run_id)) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
        rows = (
            await session.scalars(
                select(ToolCall).where(ToolCall.run_id == run_id).order_by(ToolCall.id)
            )
        ).all()
    return [
        AuditEntry(
            id=r.id,
            agent=r.agent,
            tool=r.tool,
            status=r.status,
            side=r.side,
            arguments=r.arguments,
            result=r.result,
            error=r.error,
            duration_ms=r.duration_ms,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.put("/users/{user_id}/preferences", status_code=status.HTTP_204_NO_CONTENT)
async def put_preferences(
    user_id: Annotated[str, Path(pattern=ID_PATTERN)], body: Preferences, request: Request
) -> None:
    """Long-term memory: preferences the planner reads in every run of this user."""
    await set_preferences(request.app.state.store, user_id, body.preferences)
