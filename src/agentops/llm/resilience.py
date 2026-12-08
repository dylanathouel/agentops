"""Retries and model fallback for LLM calls.

Two different mechanisms, for two different failures:

- Retry (same model): only for *transient* errors, where waiting can help:
  rate limit (429), server errors and overload (5xx, 529), timeouts, network
  errors. Exponential backoff between attempts. Permanent errors (400 bad
  request, 401 bad key, 404 unknown model...) are never retried: the same
  request would fail the same way.
- Fallback (other model): when the primary model still fails after its
  retries, the call is re-run on the fallback model. Which model answered is
  returned to the caller, which writes it to the graph state and the trace.

The Anthropic SDK has its own retries: they are disabled (`max_retries=0` in
llm/models.py) so that this module is the only retry layer and is testable.
"""

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import anthropic
from langchain_core.language_models import BaseChatModel
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)


def is_transient(exc: BaseException) -> bool:
    """True if retrying the same request later can succeed."""
    if isinstance(exc, anthropic.APITimeoutError | anthropic.APIConnectionError):
        return True  # APITimeoutError is a subclass of APIConnectionError
    if isinstance(exc, anthropic.RateLimitError):
        return True  # 429
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code >= 500  # 500, 502, 503, 504, 529 overloaded
    return isinstance(exc, TimeoutError | ConnectionError)


def should_fall_back(exc: BaseException) -> bool:
    """True if trying another model can help.

    Not for authentication/permission errors: the fallback model uses the same
    API key and would fail the same way. Not for our own bugs (non-API errors).
    """
    if isinstance(exc, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
        return False
    return isinstance(exc, anthropic.APIError) or is_transient(exc)


@dataclass(frozen=True)
class ModelPair:
    primary_name: str
    primary: BaseChatModel
    fallback_name: str
    fallback: BaseChatModel


@dataclass(frozen=True)
class CallInfo:
    """What happened during one logical LLM call (written to state and traces)."""

    model: str
    fallback_used: bool
    attempts: int  # total attempts across both models
    latency_ms: int
    primary_error: str | None = None  # why we fell back, if we did


async def invoke_with_fallback[T](
    models: ModelPair,
    call: Callable[[BaseChatModel], Awaitable[T]],
    *,
    max_attempts: int = 3,
    retry_base_s: float = 1.0,
) -> tuple[T, CallInfo]:
    """Run `call(model)` on the primary model, with retries, then on the fallback."""
    start = time.perf_counter()
    attempts = 0
    primary_error: str | None = None

    for name, model, is_fallback in (
        (models.primary_name, models.primary, False),
        (models.fallback_name, models.fallback, True),
    ):
        retrying = AsyncRetrying(
            retry=retry_if_exception(is_transient),
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=retry_base_s, max=20),
            reraise=True,  # after the last attempt, raise the real error (not RetryError)
        )
        try:
            async for attempt in retrying:
                with attempt:
                    attempts += 1
                    result = await call(model)
        except Exception as exc:
            if not is_fallback and should_fall_back(exc):
                primary_error = f"{type(exc).__name__}: {exc}"
                logger.warning("model %s failed (%s), falling back", name, primary_error)
                continue
            raise
        info = CallInfo(
            model=name,
            fallback_used=is_fallback,
            attempts=attempts,
            latency_ms=int((time.perf_counter() - start) * 1000),
            primary_error=primary_error,
        )
        return result, info

    raise AssertionError("unreachable: the fallback either returns or raises")
