import uuid
from typing import Any

from claude_agent_sdk import ResultMessage

from agentops.agents.ops_agent_sdk import ClaudeSDKOpsAgent, OpsPermissionGate, _call_record
from agentops.config import Settings
from agentops.security.policy import load_policy

POLICY = load_policy("policies.yaml")


def result(model_usage: dict[str, Any]) -> ResultMessage:
    return ResultMessage(
        subtype="success",
        duration_ms=4000,
        duration_api_ms=3500,
        is_error=False,
        num_turns=2,
        session_id="s",
        total_cost_usd=0.0114,
        model_usage=model_usage,  # type: ignore[arg-type]
    )


def usage(inp: int, out: int, cost: float) -> dict[str, Any]:
    return {"inputTokens": inp, "outputTokens": out, "costUSD": cost}


def test_auxiliary_calls_on_another_model_are_not_a_fallback() -> None:
    # Seen live: the CLI makes a small side call on Haiku next to the main model.
    record = _call_record(
        result(
            {
                "claude-sonnet-5-5": usage(4, 417, 0.0112),
                "claude-haiku-5-5": usage(1179, 14, 0.0001),
            }
        ),
        "claude-sonnet-5-5",
    )
    assert record["model"] == "claude-sonnet-5-5"
    assert record["fallback_used"] is False
    assert (record["input_tokens"], record["output_tokens"]) == (1183, 431)
    assert record["cost_usd"] == 0.0114


def test_fallback_when_the_primary_model_did_not_run() -> None:
    record = _call_record(
        result({"claude-haiku-5-5": usage(900, 300, 0.0002)}), "claude-sonnet-5-5"
    )
    assert record["model"] == "claude-haiku-5-5"
    assert record["fallback_used"] is True


def test_options_lock_the_agent_down() -> None:
    settings = Settings(anthropic_api_key="sk-ant-test", mcp_url="http://mcp:8081/mcp")
    run_id = uuid.uuid4()
    agent = ClaudeSDKOpsAgent(settings, POLICY, sessionmaker=None)  # type: ignore[arg-type]
    options = agent.options(run_id, OpsPermissionGate(POLICY, run_id, None))  # type: ignore[arg-type]

    assert options.tools == []  # no built-in Claude Code tool
    assert options.setting_sources == []  # no settings read from the machine
    assert options.strict_mcp_config is True
    # Read-only tools are auto-approved; create_ticket is not (it reaches the gate).
    assert sorted(options.allowed_tools) == [
        "mcp__agentops__get_ticket",
        "mcp__agentops__list_services",
        "mcp__agentops__search_tickets",
    ]
    server = options.mcp_servers["agentops"]  # type: ignore[index]
    assert server["headers"] == {"X-Agent-Id": "ops_agent", "X-Run-Id": str(run_id)}
    assert options.max_budget_usd == settings.ops_max_budget_usd
    assert options.env == {"ANTHROPIC_API_KEY": "sk-ant-test"}
