"""Run one request through the graph with the real models, from the terminal.

Needs ANTHROPIC_API_KEY in .env, the database, and the MCP server running:
    uv run python -m agentops.mcp_server &
    uv run python -m agentops.graph.demo "Find the runbook for payments 500 errors"
"""

import asyncio
import json
import sys
import uuid

from langchain_core.tools import BaseTool

from agentops.agents.ops_agent_sdk import ClaudeSDKOpsAgent
from agentops.config import get_settings
from agentops.db.engine import create_engine, create_sessionmaker
from agentops.graph.builder import build_graph
from agentops.graph.nodes import Dependencies
from agentops.graph.persistence import open_persistence
from agentops.graph.state import initial_state
from agentops.llm.models import build_model_pair
from agentops.mcp_client.langchain_tools import load_agent_tools
from agentops.security.policy import get_policy


async def main(request: str) -> None:
    settings = get_settings()
    engine = create_engine(settings)
    policy = get_policy(settings.policy_path)

    async def tool_loader(agent: str, run_id: uuid.UUID) -> list[BaseTool]:
        return await load_agent_tools(
            url=settings.mcp_url, agent=agent, run_id=run_id, policy=policy
        )

    sessionmaker = create_sessionmaker(engine)
    deps = Dependencies(
        settings=settings,
        models=build_model_pair(settings),
        tool_loader=tool_loader,
        ops_agent=ClaudeSDKOpsAgent(settings, policy, sessionmaker),
        sessionmaker=sessionmaker,
    )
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
    print(final["result"])
    print("\nProposed action (held for approval):")
    print(json.dumps(final.get("proposed_action"), indent=2))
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
