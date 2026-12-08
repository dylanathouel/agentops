"""Langfuse tracing (optional): one trace per run, every LLM call and tool call in it.

Langfuse v5 is built on OpenTelemetry: an observation opened with
`start_as_current_observation` becomes the parent of everything created inside
it, including the LLM and tool calls that the LangChain `CallbackHandler`
reports (prompts, outputs, latency, tokens).

One run = one trace, whose id is derived from the run id: the first execution
(until the approval pause) and the resumed one land in the same trace.

Without the LANGFUSE_* keys, `Tracer` does nothing at all: no client, no
network, no callbacks.
"""

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain_core.callbacks import BaseCallbackHandler

from agentops.config import Settings

logger = logging.getLogger(__name__)

# The Anthropic SDK emits its own OpenTelemetry span for every API call. The
# LangChain handler already reports each call as a generation, with the same
# tokens and cost: exporting both would count every call twice in Langfuse.
ANTHROPIC_SDK_SCOPE = "com.anthropic.sdk.python"


def should_export_span(span: Any) -> bool:
    from langfuse import is_default_export_span

    scope = span.instrumentation_scope
    return bool(is_default_export_span(span)) and (
        scope is None or scope.name != ANTHROPIC_SDK_SCOPE
    )


class Observation:
    """What the code can do with an open observation; the no-op version ignores all."""

    def update(self, **fields: Any) -> None:
        pass


class _LangfuseObservation(Observation):
    def __init__(self, span: Any) -> None:
        self.span = span

    def update(self, **fields: Any) -> None:
        self.span.update(**fields)


@dataclass
class RunTrace:
    callbacks: list[BaseCallbackHandler] = field(default_factory=list)
    observation: Observation = field(default_factory=Observation)
    trace_id: str | None = None


class Tracer:
    def __init__(self, settings: Settings | None = None) -> None:
        """Disabled when `settings` is None or has no Langfuse keys."""
        self.client: Any = None
        if settings is None or not settings.langfuse_enabled:
            return
        from langfuse import Langfuse  # imported only when tracing is on

        self.public_key = settings.langfuse_public_key
        self.client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            base_url=settings.langfuse_base_url,
            should_export_span=should_export_span,
        )

    @property
    def enabled(self) -> bool:
        return self.client is not None

    def trace_id(self, run_id: uuid.UUID) -> str | None:
        if self.client is None:
            return None
        from langfuse import Langfuse

        trace_id: str = Langfuse.create_trace_id(seed=str(run_id))
        return trace_id

    @contextmanager
    def run(self, run_id: uuid.UUID, user_id: str, name: str, input: Any) -> Iterator[RunTrace]:
        """Open the root observation of one execution of a run (start or resume)."""
        if self.client is None:
            yield RunTrace()
            return
        from langfuse import propagate_attributes
        from langfuse.langchain import CallbackHandler

        trace_id = self.trace_id(run_id)
        assert trace_id is not None  # noqa: S101
        with (
            self.client.start_as_current_observation(
                trace_context={"trace_id": trace_id}, name=name, as_type="agent", input=input
            ) as span,
            # Trace-level attributes, propagated to every observation of the run.
            propagate_attributes(
                user_id=user_id,
                session_id=str(run_id),
                trace_name="agentops-run",
                metadata={"run_id": str(run_id)},
            ),
        ):
            yield RunTrace(
                callbacks=[CallbackHandler(public_key=self.public_key)],
                observation=_LangfuseObservation(span),
                trace_id=trace_id,
            )

    @contextmanager
    def observe(
        self, name: str, as_type: Literal["generation", "tool"], input: Any
    ) -> Iterator[Observation]:
        """Work done outside LangChain: the Agent SDK run (a generation, with its
        usage and cost) and the executor's approved tool call."""
        if self.client is None:
            yield Observation()
            return
        with self.client.start_as_current_observation(
            name=name, as_type=as_type, input=input
        ) as observation:
            yield _LangfuseObservation(observation)

    def flush(self) -> None:
        if self.client is not None:
            self.client.flush()

    def shutdown(self) -> None:
        if self.client is not None:
            self.client.shutdown()
