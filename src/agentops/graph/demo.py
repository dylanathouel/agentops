"""Run one request through the graph with the real models, from the terminal.

Needs ANTHROPIC_API_KEY in .env, the database, and the MCP server running:
    uv run python -m agentops.mcp_server &
    uv run python -m agentops.graph.demo "Find the runbook for payments 500 errors"

A run that proposes a sensitive action stops at the approval step: approving
it is done through the API (POST /runs/{id}/approve).
"""

import asyncio
import json
import sys
import uuid

from agentops.config import get_settings
from agentops.db.engine import create_engine, create_sessionmaker
from agentops.graph.builder import build_graph
from agentops.graph.persistence import open_persistence
from agentops.graph.state import initial_state
from agentops.graph.wiring import default_dependencies


async def main(request: str) -> None:
    settings = get_settings()
    engine = create_engine(settings)
    deps = default_dependencies(settings, create_sessionmaker(engine))
    run_id = str(uuid.uuid4())
    try:
        async with open_persistence(settings) as (checkpointer, store):
            graph = build_graph(deps, checkpointer, store)
            final = await graph.ainvoke(
                initial_state(run_id, "demo", request),
                {"configurable": {"thread_id": run_id}},
            )
    finally:
        await engine.dispose()
    if final.get("__interrupt__"):
        print("Paused for human approval of:")
        print(json.dumps(final.get("proposed_action"), indent=2))
    else:
        print(final["result"])
    print("\nLLM calls:")
    for c in final["llm_calls"]:
        cost = f" ${c['cost_usd']:.4f} (SDK)" if c.get("cost_usd") is not None else ""
        print(
            f"- {c['node']:<15} {c['model']:<18} fallback={c['fallback_used']} "
            f"in={c['input_tokens']} out={c['output_tokens']} "
            f"cache_read={c['cache_read_tokens']} {c['latency_ms']}ms{cost}"
        )


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or "Find the runbook for payments 500 errors"))
