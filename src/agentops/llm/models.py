"""Build the real Claude chat models (langchain-anthropic)."""

from langchain_anthropic import ChatAnthropic
from pydantic import SecretStr

from agentops.config import Settings
from agentops.llm.resilience import ModelPair


def build_chat_model(
    model: str, settings: Settings, chat_class: type[ChatAnthropic] = ChatAnthropic
) -> ChatAnthropic:
    """`chat_class` lets the evals plug in a recording/replaying subclass."""
    # Without an explicit key, langchain-anthropic reads ANTHROPIC_API_KEY itself.
    key = {"api_key": SecretStr(settings.anthropic_api_key)} if settings.anthropic_api_key else {}
    return chat_class(
        model=model,
        # Our own retry layer (llm/resilience.py) is the only one: the SDK's
        # built-in retries would multiply attempts and hide them from us.
        max_retries=0,
        timeout=settings.llm_timeout_s,
        max_tokens=settings.llm_max_tokens,
        effort=settings.llm_effort,
        **key,
    )


def build_model_pair(
    settings: Settings, chat_class: type[ChatAnthropic] = ChatAnthropic
) -> ModelPair:
    return ModelPair(
        primary_name=settings.primary_model,
        primary=build_chat_model(settings.primary_model, settings, chat_class),
        fallback_name=settings.fallback_model,
        fallback=build_chat_model(settings.fallback_model, settings, chat_class),
    )
