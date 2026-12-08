"""ORM models. Alembic migrations are generated from these classes.

Tables:
- services, docs, tickets: the demo "internal" data the agents work on.
- runs: one row per agent run (status, pending approval, cost).
- tool_calls: the audit log, one row per MCP tool call (including refusals).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# New tickets get keys like OPS-2000, OPS-2001... from the `ticket_key_seq`
# sequence (created in the initial migration). Seeded tickets use lower numbers.


class Base(DeclarativeBase):
    pass


class Service(Base):
    __tablename__ = "services"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    team: Mapped[str] = mapped_column(String(64))
    tier: Mapped[int] = mapped_column(Integer)  # 1 = most critical
    owner_email: Mapped[str] = mapped_column(String(255))
    runbook_url: Mapped[str] = mapped_column(String(255))


class Doc(Base):
    __tablename__ = "docs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(128), unique=True)
    title: Mapped[str] = mapped_column(String(255))
    service_id: Mapped[int | None] = mapped_column(ForeignKey("services.id"))
    body: Mapped[str] = mapped_column(Text)
    # Full-text search vector, computed by Postgres itself on insert/update.
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english', title || ' ' || body)", persisted=True),
    )

    __table_args__ = (Index("ix_docs_search_vector", "search_vector", postgresql_using="gin"),)


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(
        String(32),
        unique=True,
        server_default=text("'OPS-' || nextval('ticket_key_seq')"),
    )
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(2))  # P1..P4
    team: Mapped[str] = mapped_column(String(64))
    service_id: Mapped[int | None] = mapped_column(ForeignKey("services.id"))
    status: Mapped[str] = mapped_column(String(32), server_default="open")
    created_by_run: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(64))
    request: Mapped[str] = mapped_column(Text)
    # pending | running | awaiting_approval | completed | rejected | failed
    status: Mapped[str] = mapped_column(String(32), server_default="pending")
    pending_action: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # None until a human decides; then "approved" or "rejected".
    approval_status: Mapped[str | None] = mapped_column(String(16))
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    result: Mapped[str | None] = mapped_column(Text)
    model_used: Mapped[str | None] = mapped_column(String(64))
    fallback_used: Mapped[bool] = mapped_column(server_default="false")
    input_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    cost_usd: Mapped[float] = mapped_column(Numeric(12, 6, asdecimal=False), server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ToolCall(Base):
    """Audit log: every MCP tool call, successful, failed or denied."""

    __tablename__ = "tool_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Not a foreign key on purpose: the audit log must accept calls made
    # outside of a run (e.g. a manual MCP client) and must never block a call.
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    agent: Mapped[str] = mapped_column(String(64))
    tool: Mapped[str] = mapped_column(String(64))
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16))  # ok | error | denied
    side: Mapped[str] = mapped_column(String(16))  # client | server: who wrote the row
    duration_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
