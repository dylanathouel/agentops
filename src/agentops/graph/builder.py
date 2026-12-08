"""Assemble the LangGraph graph.

    START -> planner -> (router) -> knowledge_agent | ops_agent -> (router) -> ... -> finalizer
    ops_agent proposed an action -> (router) -> approval (interrupt, waits for a human)
    approval: approved -> execute_action -> (router)
              rejected -> (router)

The router sends the run to the approval node when a sensitive action is
pending, else to the agent of the next planned step, or to the finalizer.
"""

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from agentops.graph.nodes import AgentNodes, Dependencies, route, route_after_approval
from agentops.graph.state import AgentState

NEXT_NODES = ["knowledge_agent", "ops_agent", "approval", "finalizer"]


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
    graph.add_node("approval", nodes.approval)
    graph.add_node("execute_action", nodes.execute_action)
    graph.add_node("finalizer", nodes.finalizer)

    graph.add_edge(START, "planner")
    for node in ("planner", "knowledge_agent", "ops_agent", "execute_action"):
        graph.add_conditional_edges(node, route, NEXT_NODES)
    graph.add_conditional_edges("approval", route_after_approval, ["execute_action", *NEXT_NODES])
    graph.add_edge("finalizer", END)

    return graph.compile(checkpointer=checkpointer, store=store, interrupt_before=interrupt_before)
