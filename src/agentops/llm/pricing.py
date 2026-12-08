"""Cost of LLM calls, in USD.

Prices per million tokens, from Anthropic's model table (checked 2026-12-08).
Cache writes (5-minute TTL) cost 1.25x the input price.
Calls made through the Claude Agent SDK already carry their cost (computed by
the SDK), which is used as is.
"""

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    cache_write: float


PRICES_PER_MTOK: dict[str, Price] = {
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_read=0.20, cache_write=5.00),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_read=0.10, cache_write=2.50),
    "claude-haiku-5-5": Price(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
}


def call_cost(call: dict[str, Any]) -> float:
    """Cost of one `llm_calls` entry."""
    if call.get("cost_usd") is not None:
        return float(call["cost_usd"])
    price = PRICES_PER_MTOK.get(call["model"])
    if price is None:
        logger.warning("no price for model %s: cost counted as 0", call["model"])
        return 0.0
    cache_read = call.get("cache_read_tokens", 0)
    cache_write = call.get("cache_creation_tokens", 0)
    # LangChain's input_tokens include the cached tokens: remove them first.
    uncached = max(call.get("input_tokens", 0) - cache_read - cache_write, 0)
    return (
        float(
            uncached * price.input
            + cache_read * price.cache_read
            + cache_write * price.cache_write
            + call.get("output_tokens", 0) * price.output
        )
        / 1_000_000
    )


def run_cost(calls: list[dict[str, Any]]) -> float:
    return round(sum(call_cost(c) for c in calls), 6)
