import pytest
from pydantic import ValidationError

from agentops.mcp_server.schemas import CreateTicketInput, GetTicketInput, SearchDocsInput

VALID_TICKET = {
    "title": "Payments 500 errors",
    "description": "Error rate above 10 percent since 9am.",
    "priority": "P1",
    "team": "backend",
}


def test_valid_ticket_input() -> None:
    assert CreateTicketInput.model_validate(VALID_TICKET).priority == "P1"


@pytest.mark.parametrize(
    "override",
    [
        {"priority": "P0"},  # not in the enum
        {"team": "Backend Team"},  # not a slug
        {"title": "x"},  # too short
        {"description": "y" * 4001},  # too long
        {"assignee": "bob"},  # unknown field
    ],
)
def test_invalid_ticket_inputs_are_rejected(override: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        CreateTicketInput.model_validate(VALID_TICKET | override)


def test_ticket_key_format() -> None:
    GetTicketInput(key="OPS-1001")
    with pytest.raises(ValidationError):
        GetTicketInput(key="1001; DROP TABLE tickets")


def test_search_limits() -> None:
    with pytest.raises(ValidationError):
        SearchDocsInput(query="a" * 201)
    with pytest.raises(ValidationError):
        SearchDocsInput(query="payments", limit=50)
