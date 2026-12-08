"""Run the golden tasks against the full system and write a report.

    uv run python -m evals.run --mode offline --threshold 0.9   # CI: replays cassettes
    uv run python -m evals.run --mode live                      # calls Claude, re-records

Both modes go through the real API, graph, Postgres persistence and MCP server
(served over HTTP on a local port). The differences:

- offline: Claude's answers are replayed from evals/cassettes (no network, no
  cost) and the ops agent is FakeOpsAgent (the Agent SDK runs Claude Code as a
  subprocess, which cannot be replayed). Detects regressions in our code.
- live: real Claude calls, real Agent SDK ops agent, Langfuse traces if
  configured; the cassettes are re-recorded. Measures the real behavior.

Each run uses a fresh database (migrations + seed) given by EVAL_DATABASE_URL,
by default the test database.
"""

import argparse
import asyncio
import json
import os
import socket
import sys
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.agents.ops_agent_fake import FakeOpsAgent
from agentops.api.main import create_app
from agentops.config import Settings
from agentops.db.engine import create_engine, create_sessionmaker
from agentops.db.models import Ticket
from agentops.db.seed import seed
from agentops.graph.nodes import Dependencies
from agentops.graph.wiring import default_dependencies
from agentops.llm.cassette import Cassette, CassetteChatAnthropic, CassetteMode
from agentops.llm.models import build_model_pair
from agentops.mcp_server.server import create_mcp_app
from evals.golden import AGENTS, GoldenTask, Observed, grade, load_tasks

ROOT = Path(__file__).parent
CASSETTES = ROOT / "cassettes"
REPORTS = ROOT / "reports"
DEFAULT_DB = "postgresql+psycopg://agentops:agentops@localhost:5440/agentops_test"
FINAL = {"completed", "rejected", "failed"}


def eval_settings(mode: str) -> Settings:
    load_dotenv()
    url = os.environ.get("EVAL_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL", DEFAULT_DB)
    settings = Settings(database_url=url, llm_retry_base_s=0.5)
    if mode == "offline":
        # Nothing may leave the machine: no API key, no tracing.
        return settings.model_copy(
            update={
                "anthropic_api_key": None,
                "langfuse_public_key": None,
                "langfuse_secret_key": None,
            }
        )
    if not settings.anthropic_api_key:
        sys.exit("live mode needs ANTHROPIC_API_KEY (in .env)")
    return settings


async def reset_database(settings: Settings) -> None:
    def migrate() -> None:  # Alembic's env.py runs its own event loop: use a thread
        cfg = Config(str(ROOT.parent / "alembic.ini"))
        cfg.set_main_option("sqlalchemy.url", settings.database_url)
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")

    await asyncio.to_thread(migrate)
    engine = create_engine(settings)
    async with create_sessionmaker(engine)() as session:
        await seed(session)
    await engine.dispose()


@asynccontextmanager
async def mcp_server(settings: Settings) -> AsyncIterator[str]:
    """Serve the MCP app on a free local port; yields its URL."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_mcp_app(settings), port=port, log_level="error"))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110  # uvicorn exposes a flag, not an Event
        await asyncio.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        await task


async def wait_for(
    api: httpx.AsyncClient, run_id: str, statuses: set[str], timeout_s: float
) -> dict[str, Any]:
    async with asyncio.timeout(timeout_s):
        while True:
            run: dict[str, Any] = (await api.get(f"/runs/{run_id}")).json()
            if run["status"] in statuses:
                return run
            await asyncio.sleep(0.1)


async def run_task(
    task: GoldenTask,
    api: httpx.AsyncClient,
    app_state: Any,
    deps: Dependencies,
    sessionmaker: async_sessionmaker[AsyncSession],
    mode: CassetteMode,
    timeout_s: float,
    cassettes: Path,
) -> dict[str, Any]:
    path = cassettes / f"{task.id}.json"
    cassette = Cassette(path, mode) if mode == "record" or path.exists() else None
    if cassette is None:  # replay without recording: the task cannot run offline
        return _missing_cassette(task)
    for model in (deps.models.primary, deps.models.fallback):
        assert isinstance(model, CassetteChatAnthropic)
        model.cassette = cassette

    # Every task starts from the same state, whatever ran before it: no memory,
    # and no ticket created by an earlier task (search results would differ).
    user_id = f"eval-{task.id}"
    for key in ("preferences", "history"):
        await app_state.store.adelete(("users", user_id), key)
    async with sessionmaker() as session:
        await session.execute(delete(Ticket).where(Ticket.created_by_run.is_not(None)))
        await session.commit()

    started = time.perf_counter()
    response = await api.post("/runs", json={"request": task.request, "user_id": user_id})
    run_id = response.json()["run_id"]
    run = await wait_for(api, run_id, {"awaiting_approval", *FINAL}, timeout_s)
    paused = run["status"] == "awaiting_approval"
    if paused:
        await api.post(f"/runs/{run_id}/{task.decision}", json={"reviewer": "eval"})
        run = await wait_for(api, run_id, FINAL, timeout_s)
    duration_s = time.perf_counter() - started
    if mode == "record":
        cassette.save()

    audit = (await api.get(f"/runs/{run_id}/audit")).json()
    async with sessionmaker() as session:
        ticket = await session.scalar(
            select(Ticket.key).where(Ticket.created_by_run == uuid.UUID(run_id))
        )
    observed = Observed(
        status=run["status"],
        paused_for_approval=paused,
        agents=[s["node"] for s in run["steps"] if s["node"] in AGENTS],
        tools_called=[a["tool"] for a in audit if a["side"] == "server"],
        tools_ok=[a["tool"] for a in audit if a["status"] == "ok"],
        proposed_action=run["pending_action"],
        answer=run["result"] or "",
        ticket_created=ticket is not None,
    )
    criteria = grade(task, observed)
    trace_id = deps.tracer.trace_id(uuid.UUID(run_id))
    return {
        "id": task.id,
        "passed": all(ok for ok, _ in criteria.values()),
        "criteria": {name: {"passed": ok, "detail": d} for name, (ok, d) in criteria.items()},
        "run_id": run_id,
        "status": run["status"],
        "error": run["error"],
        "cost_usd": run["cost_usd"],
        "input_tokens": run["input_tokens"],
        "output_tokens": run["output_tokens"],
        "model_used": run["model_used"],
        "fallback_used": run["fallback_used"],
        "duration_s": round(duration_s, 2),
        "trace_url": deps.tracer.client.get_trace_url(trace_id=trace_id) if trace_id else None,
    }


def _missing_cassette(task: GoldenTask) -> dict[str, Any]:
    detail = "no cassette: run the live eval once to record it"
    return {
        "id": task.id,
        "passed": False,
        "criteria": {"cassette": {"passed": False, "detail": detail}},
        "status": "not_run",
        "error": detail,
        "cost_usd": 0.0,
        "input_tokens": 0,
        "output_tokens": 0,
        "duration_s": 0.0,
    }


def summarize(mode: str, settings: Settings, results: list[dict[str, Any]]) -> dict[str, Any]:
    per_criterion: dict[str, list[bool]] = {}
    for r in results:
        for name, c in r["criteria"].items():
            per_criterion.setdefault(name, []).append(c["passed"])
    n = len(results)
    ran = [r for r in results if r["status"] != "not_run"]
    return {
        "mode": mode,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "models": {"primary": settings.primary_model, "fallback": settings.fallback_model},
        "ops_agent": "FakeOpsAgent" if mode == "offline" else "Claude Agent SDK",
        "tasks": n,
        "passed": sum(r["passed"] for r in results),
        "pass_rate": round(sum(r["passed"] for r in results) / n, 4) if n else 0.0,
        "criteria": {
            name: {"passed": sum(v), "total": len(v), "rate": round(sum(v) / len(v), 4)}
            for name, v in sorted(per_criterion.items())
        },
        "total_cost_usd": round(sum(r["cost_usd"] for r in ran), 6),
        "avg_cost_usd": round(sum(r["cost_usd"] for r in ran) / len(ran), 6) if ran else 0.0,
        "avg_duration_s": round(sum(r["duration_s"] for r in ran) / len(ran), 2) if ran else 0.0,
        "results": results,
    }


def to_markdown(report: dict[str, Any]) -> str:
    cost_note = (
        "replayed from the recorded live responses" if report["mode"] == "offline" else "measured"
    )
    lines = [
        f"# Eval report: {report['mode']}",
        "",
        f"- Date: {report['date']}",
        f"- Models: {report['models']['primary']} (fallback {report['models']['fallback']}); "
        f"ops agent: {report['ops_agent']}",
        f"- **Pass rate: {report['passed']}/{report['tasks']} ({report['pass_rate']:.0%})**",
        f"- Cost ({cost_note}): total ${report['total_cost_usd']:.4f}, "
        f"average ${report['avg_cost_usd']:.4f} per run",
        f"- Average duration: {report['avg_duration_s']} s per run",
        "",
        "| Criterion | Passed | Rate |",
        "|---|---|---|",
        *[
            f"| {name} | {c['passed']}/{c['total']} | {c['rate']:.0%} |"
            for name, c in report["criteria"].items()
        ],
        "",
        "| Task | Result | Status | Cost | Duration | Failed criteria |",
        "|---|---|---|---|---|---|",
    ]
    for r in report["results"]:
        failed = "; ".join(
            f"{name}: {c['detail']}" for name, c in r["criteria"].items() if not c["passed"]
        )
        if r.get("error"):
            failed = f"{failed} (error: {r['error'][:120]})".strip()
        lines.append(
            f"| {r['id']} | {'PASS' if r['passed'] else 'FAIL'} | {r['status']} | "
            f"${r['cost_usd']:.4f} | {r['duration_s']} s | {failed.replace('|', '/')} |"
        )
    return "\n".join(lines) + "\n"


async def run_suite(mode: str, only: list[str], cassettes: Path) -> dict[str, Any]:
    settings = eval_settings(mode)
    cassette_mode: CassetteMode = "replay" if mode == "offline" else "record"
    tasks = [t for t in load_tasks() if not only or t.id in only]
    await reset_database(settings)

    async with mcp_server(settings) as mcp_url:
        settings = settings.model_copy(update={"mcp_url": mcp_url})
        holder: dict[str, Dependencies] = {}

        def dependencies(s: Settings, sm: async_sessionmaker[AsyncSession]) -> Dependencies:
            deps = default_dependencies(s, sm)
            deps.models = build_model_pair(s, CassetteChatAnthropic)
            if mode == "offline":
                deps.ops_agent = FakeOpsAgent()
            holder["deps"] = deps
            return deps

        app = create_app(settings, dependencies=dependencies)
        timeout_s = 30.0 if mode == "offline" else 300.0
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://e") as api,
        ):
            results = []
            for task in tasks:
                result = await run_task(
                    task,
                    api,
                    app.state,
                    holder["deps"],
                    app.state.sessionmaker,
                    cassette_mode,
                    timeout_s,
                    cassettes,
                )
                print(f"{'PASS' if result['passed'] else 'FAIL'}  {task.id}", flush=True)
                results.append(result)
    return summarize(mode, settings, results)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--threshold", type=float, default=0.0, help="fail under this pass rate")
    parser.add_argument("--task", action="append", default=[], help="run only these task ids")
    parser.add_argument("--report", default=None, help="report name (default: the mode)")
    parser.add_argument(
        "--cassettes", type=Path, default=CASSETTES, help="where cassettes are read / recorded"
    )
    args = parser.parse_args()

    report = asyncio.run(run_suite(args.mode, args.task, args.cassettes))
    REPORTS.mkdir(exist_ok=True)
    name = args.report or args.mode
    (REPORTS / f"{name}.json").write_text(json.dumps(report, indent=2) + "\n")
    markdown = to_markdown(report)
    (REPORTS / f"{name}.md").write_text(markdown)
    print("\n" + markdown)
    if report["pass_rate"] < args.threshold:
        sys.exit(f"pass rate {report['pass_rate']:.0%} is under the threshold {args.threshold:.0%}")


if __name__ == "__main__":
    main()
