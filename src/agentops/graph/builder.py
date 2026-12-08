"""Assemble the LangGraph graph.

    START -> planner -> (router) -> knowledge_agent -> (router) -> ... -> finalizer -> END
                                \\-> ops_agent ------/

The router sends the run to the agent of the next planned step, or to the
finalizer when the plan is done.
"""

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from agentops.graph.nodes import AgentNodes, Dependencies, route
from agentops.graph.state import AgentState

NEXT_NODES = ["knowledge_agent", "ops_agent", "finalizer"]


def build_graph(
    deps: Dependencies,
    checkpointer: BaseCheckpointSaver[str] | None,
    store: BaseStore | None,
    *,
    interrupt_before: list[str] | None = None,
) -> CompiledStateGraph[AgentState, None, AgentState, AgentState]:
    nodes = AgentNodes(deps)
    graph = StateGraph(AgentState)
    graph.add_node("planner", nodes.planner)
    graph.add_node("knowledge_agent", nodes.knowledge_agent)
    graph.add_node("ops_agent", nodes.ops_agent)
    graph.add_node("finalizer", nodes.finalizer)

    graph.add_edge(START, "planner")
    for node in ("planner", "knowledge_agent", "ops_agent"):
        graph.add_conditional_edges(node, route, NEXT_NODES)
    graph.add_edge("finalizer", END)

    return graph.compile(checkpointer=checkpointer, store=store, interrupt_before=interrupt_before)
