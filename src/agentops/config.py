"""Application settings, read from environment variables (and `.env` locally)."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Async SQLAlchemy URL. The `+psycopg` part selects the psycopg 3 driver,
    # the same driver the LangGraph Postgres checkpointer uses.
    database_url: str = "postgresql+psycopg://agentops:agentops@localhost:5440/agentops"

    # Seconds to wait for a DB connection before /readyz reports "not ready".
    db_connect_timeout: int = 2

    # Declarative per-agent tool permissions.
    policy_path: str = "policies.yaml"

    # MCP server: where it listens (server side) and where agents reach it (client side).
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8081
    mcp_url: str = "http://localhost:8081/mcp"

    # LLMs. The primary model is used first; the fallback only when the primary
    # still fails after retries (see llm/resilience.py).
    anthropic_api_key: str | None = None
    primary_model: str = "claude-sonnet-5-5"
    fallback_model: str = "claude-haiku-5-5"
    llm_effort: Literal["low", "medium", "high"] = "medium"
    llm_timeout_s: float = 60.0
    llm_max_tokens: int = 8000
    # Retries on transient errors only (429, 5xx/529, timeouts), per model.
    llm_max_attempts: int = 3
    llm_retry_base_s: float = 1.0  # exponential backoff: 1s, 2s, 4s... (capped at 20s)

    # Max model <-> tool round trips of the knowledge agent for one step.
    knowledge_max_iterations: int = 6

    # Ops agent (Claude Agent SDK): hard limits for one run of the agent.
    ops_max_turns: int = 8
    ops_max_budget_usd: float = 0.50

    # Langfuse tracing: optional, enabled only when both keys are set.
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    @property
    def psycopg_url(self) -> str:
        """Plain libpq URL for psycopg (LangGraph checkpointer and store).

        SQLAlchemy needs the `+psycopg` driver suffix, psycopg itself does not.
        """
        return self.database_url.replace("postgresql+psycopg://", "postgresql://", 1)


@lru_cache
def get_settings() -> Settings:
    """Settings are read once and cached for the lifetime of the process."""
    return Settings()
