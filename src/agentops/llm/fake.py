"""A scripted chat model: deterministic, free, offline. Used by tests and offline evals.

It plays back a list of scripted outputs, one per call, through the same
LangChain API the real ChatAnthropic exposes (`ainvoke`, `bind_tools`,
`with_structured_output`), so the production code runs unchanged.

Script items:
- an `AIMessage`: returned as is (it may contain tool calls);
- a `BaseModel` or a `dict`: the parsed result of `with_structured_output`
  (an `AIMessage` there is returned as the raw response, with nothing parsed);
- an exception: raised (to test retries and fallback).
"""

from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

DEFAULT_USAGE: UsageMetadata = {"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200}


class ScriptExhausted(RuntimeError):
    pass


class ScriptedChatModel(BaseChatModel):
    script: list[Any] = Field(default_factory=list)
    # Every prompt received, in order: lets tests assert what the model saw.
    received: list[list[BaseMessage]] = Field(default_factory=list)
    bound_tools: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _next(self, messages: Sequence[BaseMessage]) -> Any:
        self.received.append(list(messages))
        if not self.script:
            raise ScriptExhausted("the scripted model has no response left")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def _as_message(self, item: Any) -> AIMessage:
        if not isinstance(item, AIMessage):
            raise TypeError(f"expected an AIMessage in the script, got {type(item).__name__}")
        if item.usage_metadata is None:
            return AIMessage(
                content=item.content,
                tool_calls=item.tool_calls,
                usage_metadata=DEFAULT_USAGE,
            )
        return item

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        message = self._as_message(self._next(messages))
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._generate(messages, stop, **kwargs)

    def bind_tools(  # type: ignore[override]
        self, tools: Sequence[BaseTool], **kwargs: Any
    ) -> Runnable[LanguageModelInput, AIMessage]:
        self.bound_tools = [t.name for t in tools]
        return self

    def with_structured_output(  # type: ignore[override]
        self, schema: type[BaseModel], *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        async def run(messages: list[BaseMessage]) -> Any:
            item = self._next(messages)
            if isinstance(item, AIMessage):  # e.g. a refusal: no parsable output
                error = ValueError("no structured output in the response")
                return {"raw": item, "parsed": None, "parsing_error": error}
            parsed = item if isinstance(item, schema) else schema.model_validate(item)
            if not include_raw:
                return parsed
            raw = AIMessage(content="", usage_metadata=DEFAULT_USAGE)
            return {"raw": raw, "parsed": parsed, "parsing_error": None}

        return RunnableLambda(run)
