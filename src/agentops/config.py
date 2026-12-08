"""Application settings, read from environment variables (and `.env` locally)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Async SQLAlchemy URL. The `+psycopg` part selects the psycopg 3 driver,
    # the same driver the LangGraph Postgres checkpointer uses.
    database_url: str = "postgresql+psycopg://agentops:agentops@localhost:5440/agentops"

    # Seconds to wait for a DB connection before /readyz reports "not ready".
    db_connect_timeout: int = 2


@lru_cache
def get_settings() -> Settings:
    """Settings are read once and cached for the lifetime of the process."""
    return Settings()
