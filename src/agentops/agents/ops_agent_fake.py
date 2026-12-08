"""Rule-based ops agent: deterministic stand-in for the Claude Agent SDK agent.

Used by the tests and the offline evals, where the real agent (a Claude Code
subprocess calling the API) can't run. It proposes a ticket built from the
request and the findings, with the same shape the real agent produces.
"""

import re

from agentops.agents.ops import OpsResult, OpsTask
from agentops.db.seed_data import SERVICES

TICKET_WORDS = re.compile(r"\b(ticket|incident)\b", re.IGNORECASE)
PRIORITY = re.compile(r"\bP([1-4])\b")
TEAMS = sorted({s["team"] for s in SERVICES})
SERVICE_NAMES = [s["name"] for s in SERVICES]


class FakeOpsAgent:
    async def run(self, task: OpsTask) -> OpsResult:
        text = f"{task.instruction}\n{task.request}"
        if not TICKET_WORDS.search(text):
            return OpsResult(summary="Nothing to do: no ticket was requested.")

        service = next((s for s in SERVICE_NAMES if s in text.lower()), None)
        team = next((t for t in TEAMS if t in text.lower()), None)
        if team is None and service is not None:
            team = next(s["team"] for s in SERVICES if s["name"] == service)
        priority = f"P{m.group(1)}" if (m := PRIORITY.search(text)) else "P3"

        context = "\n".join(task.findings)
        description = f"Request: {task.request}\n\nFindings:\n{context}"[:3900]
        arguments = {
            "title": f"{service or 'service'} incident: {task.request}"[:200],
            "description": description,
            "priority": priority,
            "team": team or "backend",
        }
        if service:
            arguments["service"] = service
        return OpsResult(
            summary=f"Proposed a {priority} ticket for team {arguments['team']}.",
            proposed_action={"tool": "create_ticket", "arguments": arguments},
            tools_called=["create_ticket"],
        )
