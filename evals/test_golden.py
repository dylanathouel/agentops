"""Pytest runner for the golden tasks, offline mode: one test per task.

    uv run pytest evals      # same suite as `python -m evals.run --mode offline`

The CLI (evals/run.py) is what CI runs: it also writes the Markdown/JSON
report and applies the pass-rate threshold. This file gives the same
evaluation as ordinary pytest results, one line per golden task.
"""

from typing import Any

import pytest

from evals.golden import load_tasks
from evals.run import CASSETTES, run_suite

THRESHOLD = 0.9


@pytest.fixture(scope="module")
async def report() -> dict[str, Any]:
    return await run_suite("offline", [], CASSETTES)


@pytest.mark.parametrize("task_id", [t.id for t in load_tasks()])
async def test_golden_task(report: dict[str, Any], task_id: str) -> None:
    result = next(r for r in report["results"] if r["id"] == task_id)
    failed = {name: c["detail"] for name, c in result["criteria"].items() if not c["passed"]}
    assert result["passed"], failed


async def test_pass_rate_meets_the_threshold(report: dict[str, Any]) -> None:
    assert report["pass_rate"] >= THRESHOLD
