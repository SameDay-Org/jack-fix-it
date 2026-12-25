"""Schema of support_tickets.user_last_read_reply_at (#783): how far a ticket's writer has read
the team's answers, and the migration round trip. Expand only: Railway migrates while the previous
API still serves, and a ticket it writes, which never names the column, still goes in."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.test_schema_support_ticket_replies import ticket_id_of
from tests.test_schema_support_tickets import (
    READ_POSITION_MIGRATION,
    TABLE,
    migration,
    schema,
    step,
)

COLUMN = "user_last_read_reply_at"
TICKET = text(
    "SELECT id, message, contact_email, status, created_at, updated_at FROM support_tickets"
)
POSITION = text("SELECT user_last_read_reply_at FROM support_tickets")


async def test_the_column_is_a_time_with_its_zone_empty_on_a_ticket_of_the_previous_api(
    db_session: AsyncSession,
) -> None:
    await ticket_id_of(db_session)  # its INSERT names none of the later columns

    shape = await db_session.execute(
        text(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns"
            " WHERE table_name = :table AND column_name = :column"
        ),
        {"table": TABLE, "column": COLUMN},
    )
    assert [tuple(row) for row in shape] == [("timestamp with time zone", "YES", None)]
    assert await db_session.scalar(POSITION) is None


async def test_the_round_trip_touches_only_the_column(db_session: AsyncSession) -> None:
    """Down, the read positions are gone, so every answer is unread again; the tickets stay."""
    # On the test session's transaction, which is rolled back: Postgres DDL is transactional.
    await ticket_id_of(db_session)
    await db_session.execute(text("UPDATE support_tickets SET user_last_read_reply_at = now()"))
    ticket = (await db_session.execute(TICKET)).one()
    connection = await db_session.connection()
    at_head = await connection.run_sync(schema)

    def without_new(tables: dict[str, Any]) -> dict[str, Any]:
        columns = [c for c in tables[TABLE]["columns"] if c[0] != COLUMN]
        return tables | {TABLE: tables[TABLE] | {"columns": columns}}

    assert migration(READ_POSITION_MIGRATION).down_revision == "175a34e684e9"
    for name in ("downgrade", "upgrade", "downgrade", "upgrade"):
        await step(db_session, name, READ_POSITION_MIGRATION)
        now = await connection.run_sync(schema)
        assert (COLUMN in [c[0] for c in now[TABLE]["columns"]]) is (name == "upgrade")
        assert without_new(now) == without_new(at_head)
        assert (await db_session.execute(TICKET)).one() == ticket
    assert await connection.run_sync(schema) == at_head
    assert await db_session.scalar(POSITION) is None
