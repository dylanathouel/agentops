"""Turn one LLM call into a plain dict stored in the run state (`llm_calls`)."""

from typing import Any

from langchain_core.messages import AIMessage

from agentops.llm.resilience import CallInfo


def call_record(node: str, info: CallInfo, message: AIMessage | None) -> dict[str, Any]:
    usage = message.usage_metadata if message is not None else None
    details = usage.get("input_token_details", {}) if usage else {}
    return {
        "node": node,
        "model": info.model,
        "fallback_used": info.fallback_used,
        "attempts": info.attempts,
        "latency_ms": info.latency_ms,
        "primary_error": info.primary_error,
        # input_tokens includes the cached tokens; the details split them out.
        "input_tokens": usage["input_tokens"] if usage else 0,
        "output_tokens": usage["output_tokens"] if usage else 0,
        "cache_read_tokens": details.get("cache_read", 0),
        "cache_creation_tokens": details.get("cache_creation", 0),
    }
