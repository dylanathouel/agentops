import pytest

from agentops.llm.pricing import call_cost, run_cost


def test_sonnet_cost_without_cache() -> None:
    call = {"model": "claude-sonnet-5-5", "input_tokens": 1_000_000, "output_tokens": 100_000}
    assert call_cost(call) == pytest.approx(2.00 + 1.00)


def test_cached_tokens_are_priced_separately() -> None:
    # 10k input tokens of which 8k read from cache and 1k written to cache.
    call = {
        "model": "claude-sonnet-5-5",
        "input_tokens": 10_000,
        "cache_read_tokens": 8_000,
        "cache_creation_tokens": 1_000,
        "output_tokens": 0,
    }
    expected = (1_000 * 2.00 + 8_000 * 0.10 + 1_000 * 2.50) / 1e6
    assert call_cost(call) == pytest.approx(expected)


def test_sdk_cost_is_used_as_is() -> None:
    call = {"model": "claude-sonnet-5-5", "input_tokens": 999, "cost_usd": 0.0137}
    assert call_cost(call) == 0.0137


def test_unknown_model_costs_zero_and_run_cost_sums() -> None:
    calls = [
        {"model": "some-future-model", "input_tokens": 1000},
        {"model": "claude-haiku-5-5", "input_tokens": 1_000_000, "output_tokens": 0},
    ]
    assert run_cost(calls) == pytest.approx(0.10)
