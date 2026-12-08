"""Ops agent built on the Claude Agent SDK, connected to our MCP server.

What the SDK brings here, compared to calling the Messages API ourselves:
the agent loop (model -> tool call -> tool result -> model...), the MCP client
(it connects to our server and exposes its tools to Claude), permission
handling (allowed tools, a `can_use_tool` callback), turn and budget limits,
and cost accounting (`ResultMessage.total_cost_usd`). We write no loop.

Permissions, three layers:
1. Agent SDK: `tools=[]` removes every built-in Claude Code tool (shell, files,
   web); `allowed_tools` auto-approves only the read-only MCP tools of the
   policy; any other call reaches `can_use_tool` (OpsPermissionGate below).
2. Our policy (policies.yaml), checked in OpsPermissionGate (client side).
3. The MCP server checks the policy again, and refuses create_ticket without
   a human approval of the exact same arguments (server side).

Human-in-the-loop: the agent never executes create_ticket. The gate captures
the proposed arguments and answers "held for human approval" to the model.
The LangGraph graph then pauses (interrupt) until a human decides.
"""

import logging
import uuid
import warnings
from typing import Any, Literal

from claude_agent_sdk import (
    AssistantMessage,
    CanUseToolShadowedWarning,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    TextBlock,
    ToolPermissionContext,
    ToolUseBlock,
)
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.agents.ops import OpsResult, OpsTask
from agentops.config import Settings
from agentops.graph import prompts
from agentops.mcp_client.client import identity_headers
from agentops.mcp_server.tools import TOOLS
from agentops.security.audit import record_tool_call
from agentops.security.policy import Policy

logger = logging.getLogger(__name__)

# The SDK warns that allowed_tools "shadows" can_use_tool for the read-only
# tools. That is the intent: reads are auto-approved, and only the other calls
# (create_ticket, anything unexpected) reach the gate.
warnings.filterwarnings("ignore", category=CanUseToolShadowedWarning)

AGENT = "ops_agent"
SERVER = "agentops"  # name of our MCP server in the SDK config
PREFIX = f"mcp__{SERVER}__"  # the SDK names MCP tools mcp__<server>__<tool>

TokenKey = Literal[
    "inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens"
]

HELD_FOR_APPROVAL = (
    "Held for human approval: the ticket will be created only after a human approves "
    "it. Do not call create_ticket again. Answer with a one-line summary of the ticket."
)


class OpsPermissionGate:
    """The `can_use_tool` callback: decides on every tool call that is not auto-approved."""

    def __init__(
        self,
        policy: Policy,
        run_id: uuid.UUID,
        sessionmaker: async_sessionmaker[AsyncSession],
    ) -> None:
        self.policy = policy
        self.run_id = run_id
        self.sessionmaker = sessionmaker
        self.proposed_action: dict[str, Any] | None = None

    async def _deny(
        self, tool: str, arguments: dict[str, Any], code: str, message: str
    ) -> PermissionResultDeny:
        await record_tool_call(
            self.sessionmaker,
            run_id=self.run_id,
            agent=AGENT,
            tool=tool,
            arguments=arguments,
            status="denied",
            side="client",
            duration_ms=0,
            error={"code": code, "message": message, "retryable": False},
        )
        # interrupt=False: the agent keeps going and can answer with a summary.
        return PermissionResultDeny(message=message, interrupt=False)

    async def __call__(
        self, tool_name: str, tool_input: dict[str, Any], context: ToolPermissionContext
    ) -> PermissionResultAllow | PermissionResultDeny:
        if not tool_name.startswith(PREFIX):
            return await self._deny(
                tool_name, tool_input, "permission_denied", "only the agentops tools are available"
            )
        tool = tool_name.removeprefix(PREFIX)
        if not self.policy.is_allowed(AGENT, tool):
            msg = f"agent '{AGENT}' is not allowed to call '{tool}'"
            return await self._deny(tool, tool_input, "permission_denied", msg)

        if not self.policy.is_sensitive(tool):
            return PermissionResultAllow()

        # Sensitive tool: validate the proposal now, so the model can fix it.
        spec = TOOLS[tool]
        try:
            arguments = spec.input_model.model_validate(tool_input).model_dump(exclude_none=True)
        except ValidationError as exc:
            return await self._deny(tool, tool_input, "invalid_input", f"invalid arguments: {exc}")
        if self.proposed_action is None:  # keep the first valid proposal
            self.proposed_action = {"tool": tool, "arguments": arguments}
        return await self._deny(tool, tool_input, "approval_required", HELD_FOR_APPROVAL)


def _task_prompt(task: OpsTask) -> str:
    findings = "\n".join(f"- {f}" for f in task.findings) or "- none"
    return (
        f"User request: {task.request}\n\nYour step: {task.instruction}\n\n"
        f"Findings from previous steps:\n{findings}"
    )


def _call_record(result: ResultMessage, primary_model: str) -> dict[str, Any]:
    """Summarize the SDK run as one `llm_calls` entry.

    `model_usage` lists every model the CLI used. Besides the main conversation,
    Claude Code makes small auxiliary calls on a cheap model (seen live: ~1k
    tokens on Haiku), so the presence of another model is NOT a fallback. It is
    a fallback only if the primary model did not run at all.
    """
    per_model = result.model_usage or {}

    def total(key: TokenKey) -> int:
        return sum(usage.get(key, 0) for usage in per_model.values())

    fallback_used = bool(per_model) and primary_model not in per_model
    main_model = (
        primary_model
        if not fallback_used
        else max(per_model, key=lambda m: per_model[m].get("outputTokens", 0))
    )
    return {
        "node": AGENT,
        "model": main_model,
        "fallback_used": fallback_used,
        "attempts": result.num_turns,  # agent turns (model calls) in the SDK loop
        "latency_ms": result.duration_ms,
        "primary_error": None,
        "input_tokens": total("inputTokens"),
        "output_tokens": total("outputTokens"),
        "cache_read_tokens": total("cacheReadInputTokens"),
        "cache_creation_tokens": total("cacheCreationInputTokens"),
        # Computed by the SDK from its own price table, all models included.
        "cost_usd": result.total_cost_usd,
        "cost_by_model": {m: u.get("costUSD") for m, u in per_model.items()},
    }


class ClaudeSDKOpsAgent:
    def __init__(
        self,
        settings: Settings,
        policy: Policy,
        sessionmaker: async_sessionmaker[AsyncSession],
    ) -> None:
        self.settings = settings
        self.policy = policy
        self.sessionmaker = sessionmaker

    def options(self, run_id: uuid.UUID, gate: OpsPermissionGate) -> ClaudeAgentOptions:
        s = self.settings
        auto_approved = [
            PREFIX + t for t in self.policy.allowed_tools(AGENT) if not self.policy.is_sensitive(t)
        ]
        return ClaudeAgentOptions(
            model=s.primary_model,
            fallback_model=s.fallback_model,
            effort=s.llm_effort,
            # Our own system prompt replaces Claude Code's (this is not a coding agent).
            system_prompt=prompts.OPS_AGENT,
            tools=[],  # no built-in tool at all: no shell, no file system, no web
            mcp_servers={
                SERVER: {
                    "type": "http",
                    "url": s.mcp_url,
                    "headers": identity_headers(AGENT, run_id),
                }
            },
            strict_mcp_config=True,  # ignore any other MCP config found on the machine
            setting_sources=[],  # ignore ~/.claude and project settings (isolation)
            allowed_tools=auto_approved,
            can_use_tool=gate,
            max_turns=s.ops_max_turns,
            max_budget_usd=s.ops_max_budget_usd,
            # The CLI subprocess reads the key from its environment.
            env={"ANTHROPIC_API_KEY": s.anthropic_api_key} if s.anthropic_api_key else {},
        )

    async def run(self, task: OpsTask) -> OpsResult:
        gate = OpsPermissionGate(self.policy, task.run_id, self.sessionmaker)
        tools_called: list[str] = []
        last_text = ""
        result: ResultMessage | None = None

        async with ClaudeSDKClient(options=self.options(task.run_id, gate)) as client:
            await client.query(_task_prompt(task))
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, ToolUseBlock):
                            tools_called.append(block.name.removeprefix(PREFIX))
                        elif isinstance(block, TextBlock) and block.text.strip():
                            last_text = block.text.strip()
                elif isinstance(message, ResultMessage):
                    result = message

        if result is None:
            raise RuntimeError("the Agent SDK ended without a result message")
        if result.is_error:
            raise RuntimeError(f"ops agent failed ({result.subtype}): {result.errors}")

        summary = (result.result or last_text or "no summary").strip()
        return OpsResult(
            summary=summary,
            proposed_action=gate.proposed_action,
            tools_called=tools_called,
            llm_calls=[_call_record(result, self.settings.primary_model)],
        )
