"""FastAPI application factory.

Run locally with:  uv run uvicorn agentops.api.main:app --port 8080
(the MCP server must run too: uv run python -m agentops.mcp_server)
"""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.api.routes_health import router as health_router
from agentops.api.routes_runs import router as runs_router
from agentops.api.routes_ui import STATIC_DIR
from agentops.api.routes_ui import router as ui_router
from agentops.api.runner import RunExecutor
from agentops.config import Settings, get_settings
from agentops.db.engine import create_engine, create_sessionmaker
from agentops.graph.builder import build_graph
from agentops.graph.nodes import Dependencies
from agentops.graph.persistence import open_persistence
from agentops.graph.wiring import default_dependencies

# Builds the graph's dependencies; tests pass one with scripted models.
DependenciesFactory = Callable[[Settings, async_sessionmaker[AsyncSession]], Dependencies]


def create_app(
    settings: Settings | None = None,
    dependencies: DependenciesFactory = default_dependencies,
) -> FastAPI:
    settings = settings or get_settings()
    # The engine is created eagerly (it connects lazily), so it is available
    # even when the ASGI lifespan is not run, e.g. in the health tests.
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # One LangGraph checkpointer + store (and their connection pool) for
        # the whole process, shared by all runs.
        async with open_persistence(settings) as (checkpointer, store):
            deps = dependencies(settings, sessionmaker)
            graph = build_graph(deps, checkpointer, store)
            app.state.store = store
            app.state.executor = RunExecutor(graph, sessionmaker, deps.tracer)
            yield
        deps.tracer.shutdown()  # send the last buffered traces
        await engine.dispose()  # close pooled connections on shutdown

    app = FastAPI(title="AgentOps", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = sessionmaker
    app.include_router(health_router)
    app.include_router(runs_router)
    app.include_router(ui_router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
