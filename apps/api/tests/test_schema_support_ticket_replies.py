"""Schema of support_ticket_replies and support_tickets.contact_locale (#775): the CHECKs, the
unique key per staff member, and the migration round trip. Expand only: Railway migrates while
the previous API still serves, and its inserts into support_tickets (no contact_locale) still go
in."""

import uuid
from typing import Any

import pytest
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import violated_constraint
from tests.job_world import JobWorld, build_world
from tests.test_schema_support_tickets import (
    INBOUND_MIGRATION,
    READ_POSITION_MIGRATION,
    UNREAD_MIGRATION,
    VERSIONS,
    migration,
    schema,
    step,
)

MIGRATION = VERSIONS / "20261220_5b2e9c71a4d8_support_ticket_replies.py"
TABLE = "support_ticket_replies"
INSERT = text(
    "INSERT INTO support_ticket_replies (ticket_id, staff_user_id, body, email_status, "
    "idempotency_key) VALUES (:ticket_id, :staff_user_id, :body, :email_status, :key)"
)
NAMES = {
    "pk_support_ticket_replies",
    "fk_support_ticket_replies_ticket_id_support_tickets",
    "fk_support_ticket_replies_staff_user_id_users",
    "ck_support_ticket_replies_body_length",
    "ck_support_ticket_replies_body_not_blank",
    "ck_support_ticket_replies_email_status",
    "ck_support_ticket_replies_send_attempts_positive",
    "ck_support_ticket_replies_claim_seq_positive",
    "ix_support_ticket_replies_ticket_id_created_at",
    "ix_support_ticket_replies_staff_user_id_created_at",
    "uq_support_ticket_replies_staff_user_id_idempotency_key",
}


async def ticket_id_of(session: AsyncSession) -> uuid.UUID:
    return uuid.UUID(
        str(
            await session.scalar(
                text(
                    "INSERT INTO support_tickets (user_id, role, topic, message, contact_name, "
                    "contact_email) VALUES (NULL, 'visitor', 'other', 'Hello', 'Ana', "
                    "'ana@example.com') RETURNING id"
                )
            )
        )
    )


def values(world: JobWorld, ticket_id: uuid.UUID, **changes: Any) -> dict[str, Any]:
    good: dict[str, Any] = {
        "ticket_id": ticket_id,
        "staff_user_id": world.agent.id,
        "body": "We reset your sign-in.",
        "email_status": "sent",
        "key": None,
    }
    return good | changes


async def test_the_table_has_its_named_constraints_and_indexes(db_session: AsyncSession) -> None:
    def names(connection: Connection) -> set[str | None]:
        table = schema(connection)[TABLE]
        return {
            table["primary_key"],
            *table["foreign_keys"],
            *(name for name, _ in table["checks"]),
            *(name for name, _, _ in table["indexes"]),
        }

    found = await (await db_session.connection()).run_sync(names)

    assert found == NAMES


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"body": ""}, "ck_support_ticket_replies_body_length"),
        ({"body": "x" * 2001}, "ck_support_ticket_replies_body_length"),
        ({"body": " \n\t "}, "ck_support_ticket_replies_body_not_blank"),
        ({"email_status": "pending"}, "ck_support_ticket_replies_email_status"),
    ],
    ids=["empty", "too_long", "blank", "unknown_status"],
)
async def test_a_reply_the_checks_refuse(
    db_session: AsyncSession, changes: dict[str, Any], constraint: str
) -> None:
    world = await build_world(db_session)
    ticket_id = await ticket_id_of(db_session)

    with pytest.raises(IntegrityError) as refused:
        await db_session.execute(INSERT, values(world, ticket_id, **changes))

    assert violated_constraint(refused.value) == constraint


@pytest.mark.parametrize("status", ["sending", "sent", "failed", "unconfirmed"])
async def test_the_three_email_statuses_are_accepted(db_session: AsyncSession, status: str) -> None:
    world = await build_world(db_session)
    ticket_id = await ticket_id_of(db_session)

    await db_session.execute(INSERT, values(world, ticket_id, email_status=status))


async def test_a_reply_of_2000_characters_goes_in_and_attempts_start_at_one(
    db_session: AsyncSession,
) -> None:
    world = await build_world(db_session)
    ticket_id = await ticket_id_of(db_session)

    await db_session.execute(INSERT, values(world, ticket_id, body="y" * 2000))

    attempts = await db_session.scalar(text("SELECT send_attempts FROM support_ticket_replies"))
    assert attempts == 1
    # The claim's time is stamped by the database at the statement that writes the row (its
    # `clock_timestamp()`, never earlier than the transaction's `now()` that stamps created_at).
    assert await db_session.scalar(
        text(
            "SELECT claimed_at >= created_at AND claimed_at < created_at + interval '1 minute' "
            "FROM support_ticket_replies"
        )
    )
    # The claim token starts at one too (the first send is claim 1).
    assert await db_session.scalar(text("SELECT claim_seq FROM support_ticket_replies")) == 1
    with pytest.raises(IntegrityError) as refused:
        await db_session.execute(text("UPDATE support_ticket_replies SET send_attempts = 0"))
    assert violated_constraint(refused.value) == "ck_support_ticket_replies_send_attempts_positive"


async def test_the_claim_token_never_drops_below_one(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    ticket_id = await ticket_id_of(db_session)
    await db_session.execute(INSERT, values(world, ticket_id))

    with pytest.raises(IntegrityError) as refused:
        await db_session.execute(text("UPDATE support_ticket_replies SET claim_seq = 0"))
    assert violated_constraint(refused.value) == "ck_support_ticket_replies_claim_seq_positive"


async def test_one_reply_per_staff_member_and_key(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    ticket_id = await ticket_id_of(db_session)
    key = uuid.uuid4()
    # Without a key, as many as wanted; the same key for two staff members; one per staff member.
    for staff, reply_key in (
        (world.agent.id, None),
        (world.agent.id, None),
        (world.agent.id, key),
        (world.admin.id, key),
    ):
        await db_session.execute(
            INSERT, values(world, ticket_id, staff_user_id=staff, key=reply_key)
        )

    savepoint = await db_session.begin_nested()
    with pytest.raises(IntegrityError) as refused:
        await db_session.execute(INSERT, values(world, ticket_id, key=key))
    await savepoint.rollback()

    assert (
        violated_constraint(refused.value)
        == "uq_support_ticket_replies_staff_user_id_idempotency_key"
    )


async def test_a_reply_needs_its_ticket_and_its_author(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    ticket_id = await ticket_id_of(db_session)

    savepoint = await db_session.begin_nested()
    with pytest.raises(IntegrityError) as no_ticket:
        await db_session.execute(INSERT, values(world, uuid.uuid4()))
    await savepoint.rollback()
    with pytest.raises(IntegrityError) as no_author:
        await db_session.execute(INSERT, values(world, ticket_id, staff_user_id=uuid.uuid4()))

    assert violated_constraint(no_ticket.value) == (
        "fk_support_ticket_replies_ticket_id_support_tickets"
    )
    assert violated_constraint(no_author.value) == "fk_support_ticket_replies_staff_user_id_users"


async def test_the_previous_api_still_writes_its_tickets(db_session: AsyncSession) -> None:
    world = await build_world(db_session)

    await db_session.execute(
        text(
            "INSERT INTO support_tickets (user_id, role, topic, message) "
            "VALUES (:user_id, 'customer', 'other', 'Old')"
        ),
        {"user_id": world.customer.id},
    )

    locale = await db_session.scalar(text("SELECT contact_locale FROM support_tickets"))
    assert locale is None


async def test_the_round_trip_touches_only_what_it_adds(db_session: AsyncSession) -> None:
    # On the test session's transaction, which is rolled back: Postgres DDL is transactional.
    connection = await db_session.connection()
    # Later ones (#878, #783) add a column after this one's: off first, on last.
    whole = await connection.run_sync(schema)
    await step(db_session, "downgrade", UNREAD_MIGRATION)
    await step(db_session, "downgrade", READ_POSITION_MIGRATION)
    await step(db_session, "downgrade", INBOUND_MIGRATION)
    at_head = await connection.run_sync(schema)

    def without_new(tables: dict[str, Any]) -> dict[str, Any]:
        stripped = {name: shape for name, shape in tables.items() if name != TABLE}
        tickets = dict(stripped["support_tickets"])
        tickets["columns"] = [c for c in tickets["columns"] if c[0] != "contact_locale"]
        stripped["support_tickets"] = tickets
        return stripped

    assert migration(MIGRATION).down_revision == "dfcae630c074"
    for name in ("downgrade", "upgrade", "downgrade", "upgrade"):
        await step(db_session, name, MIGRATION)
        now = await connection.run_sync(schema)
        assert (TABLE in now) is (name == "upgrade")
        assert ("contact_locale" in [c[0] for c in now["support_tickets"]["columns"]]) is (
            name == "upgrade"
        )
        # Every other table, and every other column, is the same on both sides.
        assert without_new(now) == without_new(at_head)
    assert await connection.run_sync(schema) == at_head
    await step(db_session, "upgrade", INBOUND_MIGRATION)
    await step(db_session, "upgrade", READ_POSITION_MIGRATION)
    await step(db_session, "upgrade", UNREAD_MIGRATION)
    assert await connection.run_sync(schema) == whole
