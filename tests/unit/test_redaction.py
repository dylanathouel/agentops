import pytest

from agentops.security.redaction import EMAIL_MASK, SECRET_MASK, redact, redact_text


def test_emails_are_masked() -> None:
    assert redact_text("page payments-oncall@example.com now") == f"page {EMAIL_MASK} now"


@pytest.mark.parametrize(
    "text",
    [
        "smtp_password=hunter2-demo",
        "password: Sup3rS3cret!",
        "api_key=demo-0000-not-a-real-key",
        "Token = abc123",
    ],
)
def test_key_value_secrets_are_masked(text: str) -> None:
    redacted = redact_text(text)
    assert SECRET_MASK in redacted
    assert text.split("=")[-1].split(":")[-1].strip() not in redacted


def test_known_token_formats_are_masked() -> None:
    text = "key sk-ant-abcdefghijklmnopqrstuvwx and AKIAABCDEFGHIJKLMNOP"
    assert redact_text(text) == f"key {SECRET_MASK} and {SECRET_MASK}"


def test_plain_text_is_unchanged() -> None:
    text = "Check the payments dashboard for error rate."
    assert redact_text(text) == text


def test_redact_walks_nested_structures() -> None:
    data = {"a": ["x@y.com", {"b": "password=1"}], "n": 3, "none": None}
    assert redact(data) == {
        "a": [EMAIL_MASK, {"b": f"password={SECRET_MASK}"}],
        "n": 3,
        "none": None,
    }
