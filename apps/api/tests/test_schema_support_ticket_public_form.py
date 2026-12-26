"""Schema of a visitor's support ticket from the public form (#643): no user, the role visitor,
and a contact name and email; the CHECKs that keep those together, and the migration round trip.
Expand only: Railway migrates while the previous API still serves, and its inserts (a user, the
role customer or pro, no contact) still go in."""

from typing import Any

import pytest
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tests.job_world import build_world
from tests.test_schema_support_tickets import (
    INBOUND_MIGRATION,
    READ_POSITION_MIGRATION,
    UNREAD_MIGRATION,
    VERSIONS,
    migration,
    schema,
    step,
)

MIGRATION = VERSIONS / "20261217_ef346a743863_support_tickets_public_form.py"
# Later ones (#775, then #878) add tables that point at the tickets and columns after the
# contact's: off first, the last one before the other, and on again in order.
REPLIES_MIGRATION = VERSIONS / "20261220_5b2e9c71a4d8_support_ticket_replies.py"
TABLE = "support_tickets"
INSERT = text(
    "INSERT INTO support_tickets (user_id, role, topic, message, contact_name, contact_email) "
    "VALUES (:user_id, :role, 'other', 'Hello', :contact_name, :contact_email)"
)
# What the API before #643 writes: it names no contact column.
INSERT_AS_BEFORE = text(
    "INSERT INTO support_tickets (user_id, role, topic, message) "
    "VALUES (:user_id, 'customer', 'other', 'Old')"
)
VISITOR: dict[str, Any] = {
    "user_id": None,
    "role": "visitor",
    "contact_name": "Ana Lima",
    "contact_email": "ana@example.com",
}


async def count(session: AsyncSession) -> int:
    return int(await session.scalar(text("SELECT count(*) FROM support_tickets")) or 0)


async def test_a_visitors_ticket_has_no_user_and_a_contact(db_session: AsyncSession) -> None:
    await db_session.execute(INSERT, VISITOR)

    stored = (
        await db_session.execute(
            text("SELECT user_id, role, contact_name, contact_email FROM support_tickets")
        )
    ).one()
    assert tuple(stored) == (None, "visitor", "Ana Lima", "ana@example.com")


async def test_the_previous_api_still_writes_its_tickets(db_session: AsyncSession) -> None:
    world = await build_world(db_session)

    await db_session.execute(INSERT_AS_BEFORE, {"user_id": world.customer.id})

    assert await count(db_session) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"user_id": "customer"},  # a visitor with a user
        {"role": "customer"},  # no user, yet an app user's role
        {"role": "pro"},
        {"contact_name": None, "contact_email": None},  # a visitor with no contact
        {"contact_name": None},
        {"contact_email": None},
        {"contact_name": ""},
        {"contact_name": " \t"},
        {"contact_name": "x" * 81},
        {"contact_email": "Ana@Example.com"},  # stored lowercased only
        {"contact_email": "a@"},
        {"contact_email": "a" * 243 + "@example.com"},  # 255 characters
        {"user_id": "customer", "role": "customer"},  # an app user's ticket with a contact
    ],
    ids=lambda bad: "+".join(f"{key}={str(value)[:12]!r}" for key, value in bad.items()),
)
async def test_a_contact_and_no_user_go_together_with_the_visitor_role(
    db_session: AsyncSession, bad: dict[str, Any]
) -> None:
    world = await build_world(db_session)
    changes = dict(bad)
    if changes.get("user_id") == "customer":
        changes["user_id"] = world.customer.id

    # DBAPIError: a value longer than its varchar is refused before the CHECK.
    with pytest.raises((IntegrityError, DBAPIError)):
        async with db_session.begin_nested():
            await db_session.execute(INSERT, VISITOR | changes)

    assert await count(db_session) == 0


async def test_downgrade_restores_the_previous_table_and_upgrade_this_one(
    db_session: AsyncSession,
) -> None:
    # On the test session's transaction, which is rolled back: Postgres DDL is transactional,
    # so the shared test database keeps its head.
    world = await build_world(db_session)
    await db_session.execute(INSERT_AS_BEFORE, {"user_id": world.customer.id})
    connection = await db_session.connection()
    at_head = await connection.run_sync(schema)
    await step(db_session, "downgrade", UNREAD_MIGRATION)
    await step(db_session, "downgrade", READ_POSITION_MIGRATION)
    await step(db_session, "downgrade", INBOUND_MIGRATION)
    await step(db_session, "downgrade", REPLIES_MIGRATION)

    def shape(connection: Connection) -> tuple[bool, bool, str]:
        table = schema(connection)[TABLE]
        columns = {name: nullable for name, _, nullable, _ in table["columns"]}
        role_check = dict(table["checks"])["ck_support_tickets_role"]
        return "contact_email" in columns, columns["user_id"], role_check

    assert migration(MIGRATION).down_revision == "43c2072b6e45"
    for name in ("downgrade", "upgrade", "downgrade", "upgrade"):
        await step(db_session, name, MIGRATION)
        has_contact, user_id_nullable, role_check = await connection.run_sync(shape)
        assert has_contact is user_id_nullable is (name == "upgrade")
        assert ("visitor" in role_check) is (name == "upgrade"), role_check
        # The previous API's tickets stay, on both sides.
        assert await count(db_session) == 1
    await step(db_session, "upgrade", REPLIES_MIGRATION)
    await step(db_session, "upgrade", INBOUND_MIGRATION)
    await step(db_session, "upgrade", READ_POSITION_MIGRATION)
    await step(db_session, "upgrade", UNREAD_MIGRATION)
    assert await connection.run_sync(schema) == at_head


async def test_downgrade_is_refused_while_a_visitors_ticket_is_stored(
    db_session: AsyncSession,
) -> None:
    """The previous table cannot hold a ticket without a user, and dropping one would lose a
    message the team still has to answer: nothing changes."""
    await db_session.execute(INSERT, VISITOR)
    connection = await db_session.connection()
    before = await connection.run_sync(schema)

    with pytest.raises(RuntimeError, match="support tickets from the public form exist"):
        await step(db_session, "downgrade", MIGRATION)

    assert await connection.run_sync(schema) == before
    assert await count(db_session) == 1
