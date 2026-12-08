"""The web UI page and the runs list it uses (GET /runs)."""

from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from agentops.db.models import Run


async def test_index_serves_the_page_with_a_strict_csp(client: httpx.AsyncClient) -> None:
    response = await client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert '<script src="/static/app.js"' in response.text
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp


async def test_static_assets_are_served(client: httpx.AsyncClient) -> None:
    js = await client.get("/static/app.js")
    assert js.status_code == 200
    # Model output must never be inserted as HTML.
    assert "innerHTML" not in js.text
    assert (await client.get("/static/style.css")).status_code == 200
    assert (await client.get("/static/missing.js")).status_code == 404


async def test_page_is_not_in_the_openapi_schema(client: httpx.AsyncClient) -> None:
    paths = (await client.get("/openapi.json")).json()["paths"]
    assert "/" not in paths and "/runs" in paths


async def test_list_runs_newest_first_with_limit(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    assert (await client.get("/runs")).json() == []

    start = datetime(2026, 12, 1, tzinfo=UTC)
    for i in range(3):
        db_session.add(
            Run(
                user_id="alice",
                request=f"request {i}",
                status="completed",
                created_at=start + timedelta(minutes=i),
            )
        )
    await db_session.commit()

    runs = (await client.get("/runs")).json()
    assert [r["request"] for r in runs] == ["request 2", "request 1", "request 0"]
    assert set(runs[0]) == {"run_id", "user_id", "request", "status", "cost_usd", "created_at"}
    assert [r["request"] for r in (await client.get("/runs?limit=2")).json()] == [
        "request 2",
        "request 1",
    ]


async def test_list_runs_rejects_out_of_range_limits(client: httpx.AsyncClient) -> None:
    assert (await client.get("/runs?limit=0")).status_code == 422
    assert (await client.get("/runs?limit=101")).status_code == 422
