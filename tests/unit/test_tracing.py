"""Langfuse is optional: without keys, tracing is a silent no-op."""

import uuid

from agentops.config import Settings
from agentops.observability.tracing import Tracer


def test_tracer_without_keys_does_nothing() -> None:
    tracer = Tracer(Settings(langfuse_public_key=None, langfuse_secret_key=None))

    assert not tracer.enabled
    assert tracer.client is None  # no Langfuse client, so no network at all
    with tracer.run(uuid.uuid4(), "alice", "run", {"request": "x"}) as trace:
        assert trace.callbacks == []  # nothing is added to the LangChain config
        assert trace.trace_id is None
        trace.observation.update(output="ignored")
    with tracer.observe("ops_agent", "generation", "x") as obs:
        obs.update(model="m", cost_details={"total": 1.0})
    tracer.flush()
    tracer.shutdown()


def test_tracer_is_disabled_by_default_and_with_one_key_only() -> None:
    assert not Tracer().enabled
    assert not Tracer(Settings(langfuse_public_key="pk-lf-x", langfuse_secret_key=None)).enabled


def test_one_trace_per_run_id() -> None:
    settings = Settings(langfuse_public_key="pk-lf-test", langfuse_secret_key="sk-lf-test")  # noqa: S106  # fake key
    tracer = Tracer(settings)
    try:
        run_id = uuid.uuid4()
        # The start and the resume of a run share the same, deterministic trace id.
        assert tracer.trace_id(run_id) == tracer.trace_id(run_id)
        assert tracer.trace_id(run_id) != tracer.trace_id(uuid.uuid4())
    finally:
        tracer.shutdown()


class _Scope:
    def __init__(self, name: str) -> None:
        self.name = name


class _Span:
    def __init__(self, scope: str) -> None:
        self.instrumentation_scope = _Scope(scope)
        self.attributes = {"gen_ai.system": "anthropic"}


def test_anthropic_sdk_spans_are_not_exported_twice() -> None:
    from agentops.observability.tracing import should_export_span

    assert should_export_span(_Span("com.anthropic.sdk.python")) is False
    assert should_export_span(_Span("langfuse-sdk")) is True
