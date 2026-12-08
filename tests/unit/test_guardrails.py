import pytest

from agentops.security.guardrails import MAX_ARGUMENTS_BYTES, GuardrailViolation, check_arguments


def test_normal_arguments_pass() -> None:
    check_arguments({"query": "payments 500\nrunbook", "limit": 5})


def test_oversized_arguments_are_rejected() -> None:
    with pytest.raises(GuardrailViolation, match="too large"):
        check_arguments({"description": "x" * (MAX_ARGUMENTS_BYTES + 1)})


def test_control_characters_are_rejected() -> None:
    with pytest.raises(GuardrailViolation, match="control characters"):
        check_arguments({"title": "hidden\x1b[8mtext"})
