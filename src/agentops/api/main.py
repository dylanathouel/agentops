"""FastAPI application factory.

Run locally with:  uv run uvicorn agentops.api.main:app --port 8080
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from agentops.api.routes_health import router as health_router
from agentops.config import Settings, get_settings
from agentops.db.engine import create_engine, create_sessionmaker


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    # The engine is created eagerly (it connects lazily), so it is available
    # even when the ASGI lifespan is not run, e.g. in tests.
    engine = create_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await engine.dispose()  # close pooled connections on shutdown

    app = FastAPI(title="AgentOps", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = create_sessionmaker(engine)
    app.include_router(health_router)
    return app


app = create_app()
