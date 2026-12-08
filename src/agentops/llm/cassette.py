"""Record and replay Claude responses ("cassettes") for offline evals.

Live evals call Claude and record every response, keyed by a hash of what was
sent: model, messages, tools and output format. Offline evals replay them: no
network, no cost, same answers every time, so CI catches regressions in our
code (routing, policies, guardrails, approval flow) deterministically.

If the code sends something that was never recorded (a prompt, a tool schema
or the model changed), the replay fails with `CassetteMiss`: the recording is
stale and a live run is needed to measure the new behavior. That is on
purpose: an offline eval must never pretend to know how Claude would answer
a prompt it never saw.
"""

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Literal

from langchain_anthropic import ChatAnthropic
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.messages import AIMessage, BaseMessage, message_to_dict, messages_from_dict
from langchain_core.outputs import ChatGeneration, ChatResult

CassetteMode = Literal["record", "replay"]


class CassetteMiss(LookupError):
    """No recorded response for this request: the cassette is stale."""


def _canonical(value: Any) -> Any:
    """Drop the ids LangChain generates at random (lc_...), which change every run."""
    if isinstance(value, dict):
        return {
            k: _canonical(v)
            for k, v in value.items()
            if not (k == "id" and isinstance(v, str) and v.startswith("lc_"))
        }
    if isinstance(value, list):
        return [_canonical(v) for v in value]
    return value


def request_key(model: str, messages: list[BaseMessage], kwargs: dict[str, Any]) -> str:
    """Hash of everything that determines Claude's answer."""
    payload = {
        "model": model,
        "messages": [
            {
                "type": m.type,
                "content": _canonical(m.content),
                "tool_calls": [
                    {"name": c["name"], "args": c["args"], "id": c["id"]}
                    for c in getattr(m, "tool_calls", [])
                ],
                "tool_call_id": getattr(m, "tool_call_id", None),
            }
            for m in messages
        ],
        "kwargs": kwargs,
    }
    text = json.dumps(_canonical(payload), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:24]


class Cassette:
    """The recorded responses of one eval task, stored as one JSON file."""

    def __init__(self, path: Path, mode: CassetteMode) -> None:
        self.path = path
        self.mode = mode
        self.entries: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._replayed: dict[str, int] = defaultdict(int)
        if mode == "replay":
            if not path.exists():
                raise CassetteMiss(f"no cassette {path}: record it with a live eval run")
            self.entries.update(json.loads(path.read_text()))

    def record(self, key: str, result: ChatResult) -> None:
        message = result.generations[0].message
        self.entries[key].append(
            {"message": message_to_dict(message), "llm_output": result.llm_output}
        )

    def replay(self, key: str) -> ChatResult:
        # The same request can legitimately be sent twice: answers are replayed in order.
        recorded = self.entries.get(key, [])
        index = self._replayed[key]
        if index >= len(recorded):
            raise CassetteMiss(f"request {key} was never recorded in {self.path.name}")
        self._replayed[key] += 1
        entry = recorded[index]
        (message,) = messages_from_dict([entry["message"]])
        assert isinstance(message, AIMessage)  # noqa: S101
        return ChatResult(
            generations=[ChatGeneration(message=message)], llm_output=entry["llm_output"]
        )

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.entries, indent=1, sort_keys=True, ensure_ascii=False, default=str)
        self.path.write_text(text + "\n")


class CassetteChatAnthropic(ChatAnthropic):
    """ChatAnthropic that records (live) or replays (offline) its responses.

    Only `_agenerate` is overridden: `bind_tools`, `with_structured_output`
    and response parsing are the real ones, so the code under test is unchanged.
    """

    cassette: Cassette | None = None

    model_config = {"arbitrary_types_allowed": True}

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if self.cassette is None:
            return await super()._agenerate(messages, stop, run_manager, **kwargs)
        key = request_key(self.model, messages, kwargs)
        if self.cassette.mode == "replay":
            return self.cassette.replay(key)
        result = await super()._agenerate(messages, stop, run_manager, **kwargs)
        self.cassette.record(key, result)
        return result
