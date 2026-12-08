"""Cassettes: stable keys, exact replay, and a loud failure when stale."""

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agentops.llm.cassette import Cassette, CassetteChatAnthropic, CassetteMiss, request_key

MESSAGES = [SystemMessage("You are helpful."), HumanMessage("Find the payments runbook")]
TOOLS = {"tools": [{"name": "search_docs", "input_schema": {"type": "object"}}]}


def test_key_depends_on_model_messages_and_tools_only() -> None:
    key = request_key("claude-sonnet-5-5", MESSAGES, TOOLS)
    assert key == request_key("claude-sonnet-5-5", list(MESSAGES), dict(TOOLS))
    assert key != request_key("claude-haiku-5-5", MESSAGES, TOOLS)
    assert key != request_key("claude-sonnet-5-5", [*MESSAGES[:1], HumanMessage("other")], TOOLS)
    assert key != request_key("claude-sonnet-5-5", MESSAGES, {"tools": []})


def test_key_ignores_random_langchain_ids() -> None:
    def tool_result(block_id: str) -> ToolMessage:
        return ToolMessage(
            content=[{"type": "text", "text": "ok", "id": block_id}], tool_call_id="toolu_1"
        )

    a = request_key("m", [*MESSAGES, tool_result("lc_aaa")], {})
    b = request_key("m", [*MESSAGES, tool_result("lc_bbb")], {})
    assert a == b


def test_record_then_replay_returns_the_same_message(tmp_path: Path) -> None:
    path = tmp_path / "task.json"
    recorder = Cassette(path, "record")
    message = AIMessage(
        content="The runbook is runbook-payments-5xx.",
        usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    )
    recorder.record("k1", ChatResult(generations=[ChatGeneration(message=message)]))
    recorder.save()

    replayed = Cassette(path, "replay").replay("k1").generations[0].message

    assert replayed.content == message.content
    assert isinstance(replayed, AIMessage)
    assert replayed.usage_metadata == message.usage_metadata  # cost survives the replay


def test_replay_of_an_unrecorded_request_fails(tmp_path: Path) -> None:
    path = tmp_path / "task.json"
    Cassette(path, "record").save()
    with pytest.raises(CassetteMiss, match="never recorded"):
        Cassette(path, "replay").replay("unknown")
    with pytest.raises(CassetteMiss, match="no cassette"):
        Cassette(tmp_path / "missing.json", "replay")


async def test_replaying_model_makes_no_network_call(tmp_path: Path) -> None:
    path = tmp_path / "task.json"
    model = CassetteChatAnthropic(model="claude-sonnet-5-5", api_key="not-a-real-key")
    recorder = Cassette(path, "record")
    key = request_key("claude-sonnet-5-5", MESSAGES, {})
    recorder.record(key, ChatResult(generations=[ChatGeneration(message=AIMessage("hi"))]))
    recorder.save()
    model.cassette = Cassette(path, "replay")

    answer = await model.ainvoke(MESSAGES)  # a real call would fail: the key is fake

    assert answer.content == "hi"
