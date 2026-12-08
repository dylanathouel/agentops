"""Request and response bodies of the runs API."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

# User and reviewer ids end up in logs, prompts and the store namespace: keep them plain.
ID_PATTERN = r"^[A-Za-z0-9_.@-]{1,64}$"


class RunCreate(BaseModel):
    request: str = Field(min_length=1, max_length=2000)
    user_id: str = Field(default="anonymous", pattern=ID_PATTERN)


class RunCreated(BaseModel):
    run_id: uuid.UUID
    status: str


class Decision(BaseModel):
    reviewer: str = Field(pattern=ID_PATTERN)
    comment: str | None = Field(default=None, max_length=500)


class RunOut(BaseModel):
    run_id: uuid.UUID
    user_id: str
    request: str
    status: str  # pending | running | awaiting_approval | completed | rejected | failed
    pending_action: dict[str, Any] | None
    approval_status: str | None
    steps: list[dict[str, Any]]
    result: str | None
    model_used: str | None
    fallback_used: bool
    input_tokens: int
    output_tokens: int
    cost_usd: float
    error: str | None
    created_at: datetime
    updated_at: datetime


class RunSummary(BaseModel):
    """One line of the runs list (GET /runs)."""

    run_id: uuid.UUID
    user_id: str
    request: str
    status: str
    cost_usd: float
    created_at: datetime


class AuditEntry(BaseModel):
    id: int
    agent: str
    tool: str
    status: str
    side: str
    arguments: dict[str, Any]
    result: dict[str, Any] | None
    error: dict[str, Any] | None
    duration_ms: int
    created_at: datetime


class Preferences(BaseModel):
    """Free-form user preferences, read by the planner (e.g. {"default_team": "backend"})."""

    preferences: dict[str, str] = Field(max_length=20)
