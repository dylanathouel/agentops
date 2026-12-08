"""The four MCP tools: plain async functions over the database.

Each handler receives an open DB session, its already-validated input model and
the caller's identity, and returns its output model. Handlers know nothing
about MCP, policies or auditing: the pipeline in `pipeline.py` does that, the
same way for every tool.
"""

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agentops.db.models import Doc, Service, Ticket
from agentops.mcp_server.errors import ErrorCode, ToolFailure
from agentops.mcp_server.schemas import (
    CreateTicketInput,
    CreateTicketOutput,
    DocHit,
    GetTicketInput,
    GetTicketOutput,
    ListServicesInput,
    ListServicesOutput,
    SearchDocsInput,
    SearchDocsOutput,
    SearchTicketsInput,
    SearchTicketsOutput,
    ServiceOut,
    TicketOut,
)

# Long enough to hold a whole runbook of the demo data (all under 800 chars):
# a cut-off runbook made the agent spend extra tool calls looking for the rest.
SNIPPET_CHARS = 800


@dataclass(frozen=True)
class Caller:
    """Who is calling: the agent name and the run it belongs to (from HTTP headers)."""

    agent: str
    run_id: uuid.UUID | None = None


Handler = Callable[[AsyncSession, Any, Caller], Awaitable[BaseModel]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Handler


def _or_tsquery(text: str) -> Any:
    """'payments 500 runbook' -> to_tsquery('payments | 500 | runbook').

    Only [A-Za-z0-9] words reach to_tsquery, so the query syntax can't be abused.
    """
    words = re.findall(r"[A-Za-z0-9]+", text)
    if not words:
        raise ToolFailure(ErrorCode.INVALID_INPUT, "query must contain at least one word")
    return func.to_tsquery("english", " | ".join(words))


async def search_docs(session: AsyncSession, args: SearchDocsInput, caller: Caller) -> BaseModel:
    # Docs containing any of the words, best matches first (ts_rank).
    tsquery = _or_tsquery(args.query)
    rank = func.ts_rank(Doc.search_vector, tsquery)

    stmt = (
        select(Doc.slug, Doc.title, Doc.body, Service.name, rank.label("score"))
        .outerjoin(Service, Doc.service_id == Service.id)
        .where(Doc.search_vector.op("@@")(tsquery))
        .order_by(rank.desc(), Doc.slug)
        .limit(args.limit)
    )
    if args.service:
        stmt = stmt.where(Service.name == args.service)

    rows = (await session.execute(stmt)).all()
    return SearchDocsOutput(
        results=[
            DocHit(
                slug=slug,
                title=title,
                service=service,
                snippet=body[:SNIPPET_CHARS],
                score=round(float(score), 4),
            )
            for slug, title, body, service, score in rows
        ]
    )


def _ticket_out(ticket: Ticket, service_name: str | None) -> TicketOut:
    # Building the output model validates it: a ticket with a priority or status
    # outside the schema raises a ValidationError -> INVALID_OUTPUT error.
    return TicketOut(
        key=ticket.key,
        title=ticket.title,
        description=ticket.description,
        priority=ticket.priority,  # validated by Pydantic
        team=ticket.team,
        service=service_name,
        status=ticket.status,  # validated by Pydantic
        created_at=ticket.created_at.isoformat(),
    )


async def get_ticket(session: AsyncSession, args: GetTicketInput, caller: Caller) -> BaseModel:
    stmt = (
        select(Ticket, Service.name)
        .outerjoin(Service, Ticket.service_id == Service.id)
        .where(Ticket.key == args.key)
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise ToolFailure(ErrorCode.NOT_FOUND, f"ticket {args.key} does not exist")
    ticket, service_name = row
    return GetTicketOutput(ticket=_ticket_out(ticket, service_name))


async def search_tickets(
    session: AsyncSession, args: SearchTicketsInput, caller: Caller
) -> BaseModel:
    stmt = select(Ticket, Service.name).outerjoin(Service, Ticket.service_id == Service.id)
    if args.query:
        # Computed on the fly (no index): fine for a few thousand tickets. With
        # more, add a generated tsvector column + GIN index, as on docs.
        vector = func.to_tsvector("english", Ticket.title + " " + Ticket.description)
        tsquery = _or_tsquery(args.query)
        stmt = stmt.where(vector.op("@@")(tsquery)).order_by(
            func.ts_rank(vector, tsquery).desc(), Ticket.created_at.desc()
        )
    else:
        stmt = stmt.order_by(Ticket.created_at.desc(), Ticket.key)
    if args.service:
        stmt = stmt.where(Service.name == args.service)
    if args.status:
        stmt = stmt.where(Ticket.status == args.status)
    if args.priority:
        stmt = stmt.where(Ticket.priority == args.priority)
    rows = (await session.execute(stmt.limit(args.limit))).all()
    return SearchTicketsOutput(tickets=[_ticket_out(t, name) for t, name in rows])


async def list_services(
    session: AsyncSession, args: ListServicesInput, caller: Caller
) -> BaseModel:
    stmt = select(Service).order_by(Service.tier, Service.name)
    if args.team:
        stmt = stmt.where(Service.team == args.team)
    services = (await session.scalars(stmt)).all()
    return ListServicesOutput(
        services=[
            ServiceOut(
                name=s.name,
                team=s.team,
                tier=s.tier,
                owner_email=s.owner_email,
                runbook_url=s.runbook_url,
            )
            for s in services
        ]
    )


async def create_ticket(
    session: AsyncSession, args: CreateTicketInput, caller: Caller
) -> BaseModel:
    # The pipeline only gets here for an approved run, so run_id is set.
    if caller.run_id is None:
        raise ToolFailure(ErrorCode.APPROVAL_REQUIRED, "create_ticket requires a run id")

    # Idempotency: a run creates at most one ticket. If the call is replayed
    # (retry, graph resumed twice), return the existing ticket instead of a duplicate.
    existing = (
        await session.execute(
            select(Ticket, Service.name)
            .outerjoin(Service, Ticket.service_id == Service.id)
            .where(Ticket.created_by_run == caller.run_id)
        )
    ).first()
    if existing is not None:
        return CreateTicketOutput(ticket=_ticket_out(*existing), created=False)

    service_id = None
    if args.service:
        service_id = await session.scalar(select(Service.id).where(Service.name == args.service))
        if service_id is None:
            raise ToolFailure(ErrorCode.NOT_FOUND, f"service {args.service} does not exist")

    ticket = Ticket(
        title=args.title,
        description=args.description,
        priority=args.priority,
        team=args.team,
        service_id=service_id,
        created_by_run=caller.run_id,
    )
    session.add(ticket)
    await session.flush()
    await session.refresh(ticket)  # load DB-generated key and created_at
    output = CreateTicketOutput(ticket=_ticket_out(ticket, args.service), created=True)
    await session.commit()
    return output


TOOLS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in [
        ToolSpec(
            name="search_docs",
            description=(
                "Full-text search in the internal documentation (runbooks, postmortems, "
                "guides). Returns the best matching documents with a snippet."
            ),
            input_model=SearchDocsInput,
            output_model=SearchDocsOutput,
            handler=search_docs,
        ),
        ToolSpec(
            name="get_ticket",
            description="Get one ticket by its key (e.g. OPS-1001).",
            input_model=GetTicketInput,
            output_model=GetTicketOutput,
            handler=get_ticket,
        ),
        ToolSpec(
            name="search_tickets",
            description=(
                "Search existing tickets by keywords and/or filters (service, status, "
                "priority). Use it to find related or duplicate incidents."
            ),
            input_model=SearchTicketsInput,
            output_model=SearchTicketsOutput,
            handler=search_tickets,
        ),
        ToolSpec(
            name="list_services",
            description=(
                "List the services with their owning team, tier (1 = critical) and runbook."
            ),
            input_model=ListServicesInput,
            output_model=ListServicesOutput,
            handler=list_services,
        ),
        ToolSpec(
            name="create_ticket",
            description=(
                "Create an incident ticket. SENSITIVE: only executed after a human approved "
                "this exact action for the current run."
            ),
            input_model=CreateTicketInput,
            output_model=CreateTicketOutput,
            handler=create_ticket,
        ),
    ]
}
