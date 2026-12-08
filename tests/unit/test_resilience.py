import anthropic
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

from agentops.llm.fake import ScriptedChatModel
from agentops.llm.resilience import CallInfo, ModelPair, invoke_with_fallback, is_transient
from tests.llm_errors import bad_request, overloaded, rate_limited, status_error, timeout


@pytest.mark.parametrize(
    "exc",
    [
        rate_limited(),
        overloaded(),
        status_error(anthropic.InternalServerError, 500),
        status_error(anthropic.InternalServerError, 503),
        timeout(),
    ],
)
def test_transient_errors(exc: BaseException) -> None:
    assert is_transient(exc)


@pytest.mark.parametrize(
    "exc",
    [
        bad_request(),
        status_error(anthropic.AuthenticationError, 401),
        status_error(anthropic.NotFoundError, 404),
        ValueError("a bug in our code"),
    ],
)
def test_permanent_errors(exc: BaseException) -> None:
    assert not is_transient(exc)


def pair(
    primary: list[object], fallback: list[object]
) -> tuple[ModelPair, ScriptedChatModel, ScriptedChatModel]:
    p, f = ScriptedChatModel(script=primary), ScriptedChatModel(script=fallback)
    return ModelPair(primary_name="primary", primary=p, fallback_name="fallback", fallback=f), p, f


async def call(model: BaseChatModel) -> AIMessage:
    response = await model.ainvoke("hello")
    assert isinstance(response, AIMessage)
    return response


async def invoke(models: ModelPair) -> tuple[AIMessage, CallInfo]:
    return await invoke_with_fallback(models, call, max_attempts=3, retry_base_s=0)


async def test_transient_error_is_retried_on_the_same_model() -> None:
    models, primary, fallback = pair([rate_limited(), timeout(), AIMessage("ok")], [])
    message, info = await invoke(models)
    assert message.content == "ok"
    assert (info.model, info.fallback_used, info.attempts) == ("primary", False, 3)


async def test_permanent_error_is_not_retried_but_falls_back() -> None:
    models, primary, fallback = pair(
        [bad_request(), AIMessage("never used")], [AIMessage("from fallback")]
    )
    message, info = await invoke(models)
    assert message.content == "from fallback"
    assert info.fallback_used and info.attempts == 2
    # The primary was called once: no retry on a 400.
    assert len(primary.received) == 1


async def test_fallback_after_retries_are_exhausted() -> None:
    models, primary, fallback = pair(
        [overloaded(), overloaded(), overloaded()], [AIMessage("from fallback")]
    )
    message, info = await invoke(models)
    assert message.content == "from fallback"
    assert info.model == "fallback"
    assert info.attempts == 4
    assert "OverloadedError" in info.primary_error


async def test_authentication_error_does_not_fall_back() -> None:
    auth_error = status_error(anthropic.AuthenticationError, 401)
    models, primary, fallback = pair([auth_error], [AIMessage("unused")])
    with pytest.raises(anthropic.AuthenticationError):
        await invoke(models)
    assert fallback.received == []


async def test_error_is_raised_when_both_models_fail() -> None:
    models, primary, fallback = pair([overloaded()] * 3, [overloaded()] * 3)
    with pytest.raises(anthropic.OverloadedError):
        await invoke(models)


async def test_bugs_in_our_code_are_neither_retried_nor_hidden() -> None:
    models, primary, fallback = pair([ValueError("bug")], [AIMessage("unused")])
    with pytest.raises(ValueError, match="bug"):
        await invoke(models)
