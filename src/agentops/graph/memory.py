"""Long-term memory, per user, in the LangGraph store (PostgreSQL).

Two kinds of memory, not to be confused:
- Run state (thread): the checkpointer saves the state of ONE run after every
  node, keyed by thread_id = run_id. It lets a run pause (human approval) and
  resume, even after a restart. It is forgotten when the run ends.
- Long-term memory (store): survives across runs, keyed by user. Here: the
  user's preferences and a short history of their last requests, which the
  planner reads at the start of every new run.
"""

from typing import Any, TypedDict

from langgraph.store.base import BaseStore

HISTORY_SIZE = 5


def _namespace(user_id: str) -> tuple[str, ...]:
    return ("users", user_id)


class UserMemory(TypedDict):
    preferences: dict[str, Any]
    history: list[dict[str, str]]


async def load_memory(store: BaseStore, user_id: str) -> UserMemory:
    prefs = await store.aget(_namespace(user_id), "preferences")
    history = await store.aget(_namespace(user_id), "history")
    return {
        "preferences": prefs.value if prefs else {},
        "history": history.value.get("items", []) if history else [],
    }


async def set_preferences(store: BaseStore, user_id: str, preferences: dict[str, Any]) -> None:
    await store.aput(_namespace(user_id), "preferences", preferences)


async def remember_run(store: BaseStore, user_id: str, request: str, outcome: str) -> None:
    """Append a run to the user's history, keeping only the most recent ones."""
    memory = await load_memory(store, user_id)
    items = [*memory["history"], {"request": request[:300], "outcome": outcome[:300]}]
    await store.aput(_namespace(user_id), "history", {"items": items[-HISTORY_SIZE:]})


def render_memory(memory: UserMemory) -> str:
    lines = []
    if memory["preferences"]:
        prefs = ", ".join(f"{k}={v}" for k, v in sorted(memory["preferences"].items()))
        lines.append(f"User preferences: {prefs}")
    if memory["history"]:
        lines.append("User's recent requests:")
        lines += [f"- {h['request']} -> {h['outcome']}" for h in memory["history"]]
    return "\n".join(lines) or "No memory about this user yet."
