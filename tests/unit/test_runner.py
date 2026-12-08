"""How the graph state is mirrored into the `runs` row."""

from agentops.api.runner import final_fields, progress_fields


def call(model: str, fallback: bool = False, **usage: int) -> dict[str, object]:
    return {"model": model, "fallback_used": fallback, **usage}


def test_progress_sums_tokens_and_cost_and_lists_models() -> None:
    values = {
        "steps": [{"node": "planner"}],
        "llm_calls": [
            call("claude-sonnet-5-5", input_tokens=1_000_000, output_tokens=0),
            call("claude-haiku-5-5", True, input_tokens=0, output_tokens=1_000_000),
        ],
    }

    fields = progress_fields(values)

    assert fields["input_tokens"] == 1_000_000
    assert fields["output_tokens"] == 1_000_000
    assert fields["cost_usd"] == 2.00 + 0.50
    assert fields["model_used"] == "claude-haiku-5-5,claude-sonnet-5-5"
    assert fields["fallback_used"] is True
    assert fields["steps"] == [{"node": "planner"}]


def test_progress_of_a_run_without_llm_call() -> None:
    fields = progress_fields({})
    assert (fields["cost_usd"], fields["model_used"], fields["fallback_used"]) == (0, None, False)


def test_final_status() -> None:
    action = {"tool": "create_ticket", "arguments": {}}
    assert final_fields({"proposed_action": action}, interrupted=True) == {
        "status": "awaiting_approval",
        "pending_action": action,
    }
    assert final_fields({"result": "ok"}, interrupted=False)["status"] == "completed"
    rejected = {"approval": {"approved": False}, "result": "r"}
    assert final_fields(rejected, interrupted=False)["status"] == "rejected"
    failed = {
        "approval": {"approved": True},
        "action_result": {"ok": False, "error": {"code": "unavailable"}},
    }
    fields = final_fields(failed, interrupted=False)
    assert fields["status"] == "failed" and "unavailable" in fields["error"]
