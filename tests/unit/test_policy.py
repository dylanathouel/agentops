from pathlib import Path

import pytest

from agentops.security.policy import Policy, load_policy

REPO_POLICY = Path(__file__).parents[2] / "policies.yaml"


@pytest.fixture
def policy() -> Policy:
    return load_policy(REPO_POLICY)


def test_knowledge_agent_can_read_but_not_create_tickets(policy: Policy) -> None:
    assert policy.is_allowed("knowledge_agent", "search_docs")
    assert policy.is_allowed("knowledge_agent", "get_ticket")
    assert policy.is_allowed("knowledge_agent", "search_tickets")
    assert not policy.is_allowed("knowledge_agent", "create_ticket")


def test_ops_agent_cannot_search_docs(policy: Policy) -> None:
    assert policy.is_allowed("ops_agent", "create_ticket")
    assert not policy.is_allowed("ops_agent", "search_docs")


def test_unknown_agent_and_unknown_tool_are_denied(policy: Policy) -> None:
    assert not policy.is_allowed("anonymous", "search_docs")
    assert not policy.is_allowed("knowledge_agent", "delete_database")


def test_create_ticket_is_the_only_sensitive_tool(policy: Policy) -> None:
    assert policy.is_sensitive("create_ticket")
    assert not policy.is_sensitive("search_docs")


def test_policy_file_rejects_unknown_keys(tmp_path: Path) -> None:
    bad = tmp_path / "p.yaml"
    bad.write_text("agents: {}\nallow_everything: true\n")
    with pytest.raises(ValueError, match="allow_everything"):
        load_policy(bad)
