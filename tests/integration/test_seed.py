from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from agentops.db.models import Doc, Service, Ticket
from agentops.db.seed import seed
from agentops.db.seed_data import DOCS, SERVICES, TICKETS


async def test_seed_inserts_all_demo_rows(db_session: AsyncSession) -> None:
    inserted = await seed(db_session)
    assert inserted == {"services": len(SERVICES), "docs": len(DOCS), "tickets": len(TICKETS)}


async def test_seed_is_idempotent(db_session: AsyncSession) -> None:
    await seed(db_session)
    second = await seed(db_session)
    assert second == {"services": 0, "docs": 0, "tickets": 0}
    for model, expected in ((Service, SERVICES), (Doc, DOCS), (Ticket, TICKETS)):
        count = await db_session.scalar(select(func.count()).select_from(model))
        assert count == len(expected)


async def test_docs_are_full_text_searchable(db_session: AsyncSession) -> None:
    await seed(db_session)
    slugs = (
        await db_session.scalars(
            text(
                "SELECT slug FROM docs WHERE search_vector @@ websearch_to_tsquery('english', :q)"
            ),
            {"q": "payments 500"},
        )
    ).all()
    assert "runbook-payments-5xx" in slugs


async def test_new_tickets_get_a_key_from_the_sequence(db_session: AsyncSession) -> None:
    ticket = Ticket(title="t", description="d", priority="P3", team="backend")
    db_session.add(ticket)
    await db_session.commit()
    assert ticket.key.startswith("OPS-")
    assert int(ticket.key.removeprefix("OPS-")) >= 2000
