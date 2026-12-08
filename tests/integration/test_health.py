import httpx

from agentops.api.main import create_app
from agentops.config import Settings


async def test_healthz_is_always_ok(client: httpx.AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


async def test_readyz_ok_when_database_is_up(client: httpx.AsyncClient) -> None:
    resp = await client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "database": "up"}


async def test_readyz_503_when_database_is_down() -> None:
    # Port 1 on localhost: nothing listens there, the connection is refused.
    app = create_app(
        Settings(database_url="postgresql+psycopg://u:p@127.0.0.1:1/none", db_connect_timeout=1)
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        ready = await c.get("/readyz")
        live = await c.get("/healthz")
    await app.state.engine.dispose()

    assert ready.status_code == 503
    assert ready.json() == {"status": "unavailable", "database": "down"}
    # Liveness must not depend on the database: the pod should not be restarted.
    assert live.status_code == 200
