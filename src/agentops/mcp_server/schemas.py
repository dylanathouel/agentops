"""Typed input and output schemas of the MCP tools.

These Pydantic models are the single source of truth: their JSON schemas are
advertised to clients (`inputSchema` / `outputSchema`), and the server
validates every input and every output against them.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Priority = Literal["P1", "P2", "P3", "P4"]
TicketStatus = Literal["open", "in_progress", "closed"]
# Lowercase slug, e.g. "payments" or "backend".
Slug = Annotated[str, Field(pattern=r"^[a-z0-9-]{1,64}$")]


class StrictInput(BaseModel):
    # Unknown arguments are an error, not silently ignored.
    model_config = ConfigDict(extra="forbid")


# --- search_docs -----------------------------------------------------------
class SearchDocsInput(StrictInput):
    query: str = Field(min_length=2, max_length=200, description="Keywords to search for.")
    service: Slug | None = Field(default=None, description="Restrict to one service.")
    limit: int = Field(default=5, ge=1, le=10)


class DocHit(BaseModel):
    slug: str
    title: str
    service: str | None
    snippet: str
    score: float


class SearchDocsOutput(BaseModel):
    results: list[DocHit]


# --- get_ticket ------------------------------------------------------------
class GetTicketInput(StrictInput):
    key: str = Field(pattern=r"^OPS-\d{1,8}$", description="Ticket key, e.g. OPS-1001.")


class TicketOut(BaseModel):
    key: str
    title: str
    description: str
    priority: Priority
    team: str
    service: str | None
    status: TicketStatus
    created_at: str


class GetTicketOutput(BaseModel):
    ticket: TicketOut


# --- search_tickets --------------------------------------------------------
class SearchTicketsInput(StrictInput):
    query: str | None = Field(
        default=None, min_length=2, max_length=200, description="Keywords; omit to list."
    )
    service: Slug | None = None
    status: TicketStatus | None = None
    priority: Priority | None = None
    limit: int = Field(default=5, ge=1, le=10)


class SearchTicketsOutput(BaseModel):
    tickets: list[TicketOut]


# --- list_services ---------------------------------------------------------
class ListServicesInput(StrictInput):
    team: Slug | None = Field(default=None, description="Only services owned by this team.")


class ServiceOut(BaseModel):
    name: str
    team: str
    tier: int = Field(ge=1, le=3)
    owner_email: str
    runbook_url: str


class ListServicesOutput(BaseModel):
    services: list[ServiceOut]


# --- create_ticket (sensitive) ---------------------------------------------
class CreateTicketInput(StrictInput):
    title: str = Field(min_length=5, max_length=200)
    description: str = Field(min_length=10, max_length=4000)
    priority: Priority
    team: Slug
    service: Slug | None = None


class CreateTicketOutput(BaseModel):
    ticket: TicketOut
    # False when the run had already created its ticket (idempotent retry).
    created: bool
