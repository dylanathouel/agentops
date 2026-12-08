"""Load the demo data into PostgreSQL.

Idempotent: every insert uses ON CONFLICT DO NOTHING on a natural key (service
name, doc slug, ticket key), so running it twice changes nothing.

Usage:  uv run python -m agentops.db.seed
"""

import asyncio
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from agentops.config import get_settings
from agentops.db.engine import create_engine, create_sessionmaker
from agentops.db.models import Doc, Service, Ticket
from agentops.db.seed_data import DOCS, SERVICES, TICKETS


async def seed(session: AsyncSession) -> dict[str, int]:
    """Insert missing demo rows. Returns how many rows were inserted per table."""
    inserted: dict[str, int] = {}

    # RETURNING only yields the rows actually inserted (not the skipped ones).
    result = await session.execute(
        insert(Service)
        .values(SERVICES)
        .on_conflict_do_nothing(index_elements=["name"])
        .returning(Service.id)
    )
    inserted["services"] = len(result.all())

    # Docs and tickets reference services by id: resolve names -> ids.
    rows = await session.execute(select(Service.name, Service.id))
    service_ids = {name: id_ for name, id_ in rows.all()}

    docs = [
        {
            "slug": d["slug"],
            "title": d["title"],
            "body": d["body"],
            "service_id": service_ids[d["service"]] if d["service"] else None,
        }
        for d in DOCS
    ]
    result = await session.execute(
        insert(Doc).values(docs).on_conflict_do_nothing(index_elements=["slug"]).returning(Doc.id)
    )
    inserted["docs"] = len(result.all())

    tickets = [
        {
            "key": t["key"],
            "title": t["title"],
            "description": t["description"],
            "priority": t["priority"],
            "team": t["team"],
            "status": t["status"],
            "created_at": datetime.fromisoformat(t["opened"]),
            "service_id": service_ids[t["service"]] if t["service"] else None,
        }
        for t in TICKETS
    ]
    result = await session.execute(
        insert(Ticket)
        .values(tickets)
        .on_conflict_do_nothing(index_elements=["key"])
        .returning(Ticket.id)
    )
    inserted["tickets"] = len(result.all())

    await session.commit()
    return inserted


async def main() -> None:
    engine = create_engine(get_settings())
    try:
        async with create_sessionmaker(engine)() as session:
            print("inserted:", await seed(session))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
