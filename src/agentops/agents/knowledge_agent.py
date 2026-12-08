"""Knowledge agent: Claude (langchain-anthropic) + MCP tools, in a small ReAct loop.

The loop is written by hand (about 30 lines) instead of using a prebuilt agent,
so that every model call goes through our retry/fallback layer and every
unknown tool name is refused and audited on the client side.
"""

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops.graph import prompts
from agentops.llm.resilience import ModelPair, invoke_with_fallback
from agentops.llm.usage import call_record
from agentops.security.audit import record_tool_call

AGENT = "knowledge_agent"


@dataclass
class KnowledgeResult:
    answer: str
    tools_called: list[str] = field(default_factory=list)
    llm_calls: list[dict[str, Any]] = field(default_factory=list)


def _task_message(request: str, instruction: str, findings: list[str]) -> str:
    previous = "\n".join(f"- {f}" for f in findings) or "- none"
    return f"User request: {request}\n\nYour step: {instruction}\n\nFindings so far:\n{previous}"


async def run_knowledge_agent(
    *,
    models: ModelPair,
    tools: list[BaseTool],
    request: str,
    instruction: str,
    findings: list[str],
    run_id: uuid.UUID,
    sessionmaker: async_sessionmaker[AsyncSession],
    max_iterations: int = 6,
    max_attempts: int = 3,
    retry_base_s: float = 1.0,
) -> KnowledgeResult:
    tools_by_name = {t.name: t for t in tools}
    messages: list[BaseMessage] = [
        SystemMessage(prompts.KNOWLEDGE_AGENT),
        HumanMessage(_task_message(request, instruction, findings)),
    ]
    result = KnowledgeResult(answer="")

    async def call(model: BaseChatModel) -> AIMessage:
        response = await model.bind_tools(tools).ainvoke(messages)
        assert isinstance(response, AIMessage)  # noqa: S101  # chat models return AIMessage
        return response

    for _ in range(max_iterations):
        ai, info = await invoke_with_fallback(
            models, call, max_attempts=max_attempts, retry_base_s=retry_base_s
        )
        result.llm_calls.append(call_record(AGENT, info, ai))
        messages.append(ai)
        if not ai.tool_calls:
            result.answer = ai.text.strip()
            return result

        for tool_call in ai.tool_calls:
            result.tools_called.append(tool_call["name"])
            tool = tools_by_name.get(tool_call["name"])
            if tool is None:
                # The model asked for a tool it was not given: refuse locally.
                error = {
                    "code": "permission_denied",
                    "message": f"tool '{tool_call['name']}' is not available to {AGENT}",
                    "retryable": False,
                }
                await record_tool_call(
                    sessionmaker,
                    run_id=run_id,
                    agent=AGENT,
                    tool=tool_call["name"],
                    arguments=tool_call["args"],
                    status="denied",
                    side="client",
                    duration_ms=0,
                    error=error,
                )
                messages.append(
                    ToolMessage(json.dumps({"error": error}), tool_call_id=tool_call["id"] or "")
                )
                continue
            # Invoked with the full tool call, a tool returns a ToolMessage.
            messages.append(await tool.ainvoke(tool_call))

    result.answer = f"(stopped after {max_iterations} iterations without a final answer)"
    return result
