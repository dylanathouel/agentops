"""Per-agent tool permissions, loaded from `policies.yaml`."""

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict


class Policy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    agents: dict[str, list[str]]
    sensitive_tools: list[str] = []

    def is_allowed(self, agent: str, tool: str) -> bool:
        """Deny by default: unknown agents and unlisted tools are refused."""
        return tool in self.agents.get(agent, [])

    def is_sensitive(self, tool: str) -> bool:
        return tool in self.sensitive_tools

    def allowed_tools(self, agent: str) -> list[str]:
        return list(self.agents.get(agent, []))


def load_policy(path: str | Path) -> Policy:
    with Path(path).open() as f:
        return Policy.model_validate(yaml.safe_load(f))


@lru_cache
def get_policy(path: str = "policies.yaml") -> Policy:
    return load_policy(path)
