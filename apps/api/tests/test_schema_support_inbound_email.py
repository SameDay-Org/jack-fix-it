"""Schema of a person's email answers (#878): support_ticket_inbound_messages, the ticket's reply
token and the audit row with no actor; their CHECKs and unique indexes, and the migration round
trip. Expand only: Railway migrates while the previous API still serves, and all it writes (a
ticket with no token, an audit row with an actor) still goes in."""

import uuid
from typing import Any

import pytest
from sqlalchemy import CheckConstraint, Connection, Table, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import violated_constraint
from app.modules.audit.service import AuditService
from app.modules.audit.types import (
    SYSTEM_ACTIONS,
    AuditAction,
    AuditEntity,
    AuditEntityType,
)
from app.modules.support.models import SupportTicketInboundMessage
from tests.audit_helpers import audit_rows, make_staff
from tests.job_world import build_world
from tests.test_schema_support_ticket_replies import ticket_id_of
from tests.test_schema_support_tickets import (
    INBOUND_MIGRATION,
    READ_POSITION_MIGRATION,
    UNREAD_MIGRATION,
    migration,
    schema,
    step,
)

TABLE = "support_ticket_inbound_messages"
INSERT = text(
    "INSERT INTO support_ticket_inbound_messages (ticket_id, provider_email_id, sender_email, "
    "body, truncated, attachment_count, received_at) "
    "VALUES (:ticket_id, :email_id, :sender, :body, :truncated, :attachments, now())"
)
NAMES = {
    "pk_support_ticket_inbound_messages",
    "fk_support_ticket_inbound_messages_ticket_id_support_tickets",
    "ck_support_ticket_inbound_messages_body_length",
    "ck_support_ticket_inbound_messages_body_not_blank",
    "ck_support_ticket_inbound_messages_sender_email_not_empty",
    "ck_support_ticket_inbound_messages_provider_email_id_not_empty",
    "ck_support_ticket_inbound_messages_attachment_count_range",
    "ck_support_ticket_inbound_messages_text_or_attachment",
    "ix_support_ticket_inbound_messages_ticket_id_created_at",
    "uq_support_ticket_inbound_messages_provider_email_id",
}
TOKEN = "0123456789abcdef0123456789abcdef"


def values(ticket_id: uuid.UUID, **changes: Any) -> dict[str, Any]:
    good: dict[str, Any] = {
        "ticket_id": ticket_id,
        "email_id": "email-1",
        "sender": "person@example.com",
        "body": "It still closes.",
        "truncated": False,
        "attachments": 0,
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

    assert await (await db_session.connection()).run_sync(names) == NAMES


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"body": ""}, "ck_support_ticket_inbound_messages_body_length"),
        ({"body": "x" * 10_001}, "ck_support_ticket_inbound_messages_body_length"),
        ({"body": " \n\t "}, "ck_support_ticket_inbound_messages_body_not_blank"),
        ({"sender": ""}, "ck_support_ticket_inbound_messages_sender_email_not_empty"),
        ({"email_id": ""}, "ck_support_ticket_inbound_messages_provider_email_id_not_empty"),
        ({"attachments": -1}, "ck_support_ticket_inbound_messages_attachment_count_range"),
        ({"body": None}, "ck_support_ticket_inbound_messages_text_or_attachment"),
        (
            {"ticket_id": uuid.UUID(int=1)},
            "fk_support_ticket_inbound_messages_ticket_id_support_tickets",
        ),
    ],
    ids=[
        "empty",
        "too_long",
        "blank",
        "no_sender",
        "no_email_id",
        "negative",
        "no_text_and_no_file",
        "no_ticket",
    ],
)
async def test_an_answer_the_table_refuses(
    db_session: AsyncSession, changes: dict[str, Any], constraint: str
) -> None:
    ticket_id = await ticket_id_of(db_session)

    with pytest.raises(IntegrityError) as refused:
        await db_session.execute(INSERT, values(ticket_id) | changes)

    assert violated_constraint(refused.value) == constraint


async def test_an_answer_at_the_cap_goes_in_whole_and_one_email_is_stored_once(
    db_session: AsyncSession,
) -> None:
    first, second = await ticket_id_of(db_session), await ticket_id_of(db_session)
    await db_session.execute(INSERT, values(first, body="y" * 10_000, attachments=999))
    stored = (
        await db_session.execute(
            text("SELECT truncated, attachment_count FROM support_ticket_inbound_messages")
        )
    ).one()
    assert tuple(stored) == (False, 999)

    # A photo sent alone: no text, and how many files came.
    await db_session.execute(INSERT, values(first, email_id="email-2", body=None, attachments=1))
    # A mail cut before anything in it showed: no text either, with a file or without.
    for email_id, files in (("email-3", 0), ("email-4", 1)):
        cut = values(first, email_id=email_id, body=None, truncated=True, attachments=files)
        await db_session.execute(INSERT, cut)

    # On the same ticket or another: the email's id is unique on its own.
    for ticket_id in (first, second):
        with pytest.raises(IntegrityError) as refused:
            async with db_session.begin_nested():
                await db_session.execute(INSERT, values(ticket_id))
        assert violated_constraint(refused.value) == (
            "uq_support_ticket_inbound_messages_provider_email_id"
        )


@pytest.mark.parametrize(
    "token", ["", TOKEN[:-1], TOKEN.upper(), TOKEN[:-1] + "g", TOKEN[:-1] + "\n", TOKEN + "0"]
)
async def test_a_token_that_is_not_32_hex_characters_is_refused(
    db_session: AsyncSession, token: str
) -> None:
    await ticket_id_of(db_session)
    # DBAPIError: a longer one is refused by its varchar(32) before the CHECK.
    with pytest.raises((IntegrityError, DBAPIError)):
        await db_session.execute(
            text("UPDATE support_tickets SET reply_token = :token"), {"token": token}
        )


async def test_no_two_tickets_have_one_token_and_many_have_none(db_session: AsyncSession) -> None:
    first, second, _ = [await ticket_id_of(db_session) for _ in range(3)]
    give = text("UPDATE support_tickets SET reply_token = :token WHERE id = :id")
    await db_session.execute(give, {"token": TOKEN, "id": first})

    with pytest.raises(IntegrityError) as refused:
        await db_session.execute(give, {"token": TOKEN, "id": second})

    assert violated_constraint(refused.value) == "uq_support_tickets_reply_token"


# --- The audit row with no actor --------------------------------------------------------------


AUDIT_INSERT = text(
    "INSERT INTO audit_log (actor_user_id, action, entity_type, entity_id, before, after) "
    "VALUES (:actor, :action, 'support_ticket', gen_random_uuid(), '{}', '{}')"
)


async def test_only_a_system_action_goes_in_without_an_actor(db_session: AsyncSession) -> None:
    """Every action the code knows, one by one: a person's action always names the person."""
    for action in AuditAction:
        if action in SYSTEM_ACTIONS:
            await db_session.execute(AUDIT_INSERT, {"actor": None, "action": action.value})
            continue
        with pytest.raises(IntegrityError) as refused:
            async with db_session.begin_nested():
                await db_session.execute(AUDIT_INSERT, {"actor": None, "action": action.value})
        assert violated_constraint(refused.value) == "ck_audit_log_actor_or_system_action"

    assert {row.action for row in await audit_rows(db_session)} == {
        "support_ticket.inbound_message"
    }


async def test_record_system_event_writes_only_a_system_action(db_session: AsyncSession) -> None:
    ticket = AuditEntity(AuditEntityType.SUPPORT_TICKET, uuid.uuid4())
    audit = AuditService(db_session)

    with pytest.raises(ValueError, match="not a system action"):
        await audit.record_system_event(AuditAction.SUPPORT_TICKET_SET_STATUS, ticket, {}, {})
    assert await audit_rows(db_session) == []

    await audit.record_system_event(
        AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE, ticket, {"status": "closed"}, {"status": "open"}
    )
    [row] = await audit_rows(db_session)
    assert (row.actor_user_id, row.entity_id, row.reason) == (None, ticket.id, None)


# What the previous API writes: a text, cut or not, and a photo sent alone.
PREVIOUS = (
    {"email_id": "text"},
    {"email_id": "text-cut", "truncated": True, "attachments": 2},
    {"email_id": "photo", "body": None, "attachments": 1},
)
# A mail that a limit cut before anything in it showed (#916): no text, with files or without.
CUT_UNSEEN = (
    {"email_id": "cut", "body": None, "truncated": True},
    {"email_id": "cut-photo", "body": None, "truncated": True, "attachments": 1},
)


def test_the_model_has_the_check_as_the_migration_leaves_it() -> None:
    table = SupportTicketInboundMessage.__table__
    assert isinstance(table, Table)
    [check] = [c for c in table.constraints if "text_or_attachment" in str(c.name)]
    assert isinstance(check, CheckConstraint)
    assert str(check.sqltext) == migration(UNREAD_MIGRATION).AFTER


async def test_a_cut_mail_with_no_text_goes_in_and_stays_through_the_round_trip(
    db_session: AsyncSession,
) -> None:
    """Up, a mail may have no text and be cut. Down, the ones that are stored stay, and the old
    rule holds for new rows only. On both sides, all that the previous API writes goes in."""
    # On the test session's transaction, which is rolled back: Postgres DDL is transactional.
    ticket_id = await ticket_id_of(db_session)
    count = text("SELECT count(*) FROM support_ticket_inbound_messages")
    connection = await db_session.connection()
    whole = await connection.run_sync(schema)

    async def add(turn: str, mails: tuple[dict[str, Any], ...]) -> None:
        for mail in mails:
            await db_session.execute(
                INSERT, values(ticket_id) | mail | {"email_id": f"{turn}-{mail['email_id']}"}
            )

    await add("head", PREVIOUS + CUT_UNSEEN)
    stored = 5

    assert migration(UNREAD_MIGRATION).down_revision == "175a34e684e9"
    for turn in ("first", "second"):
        await step(db_session, "downgrade", UNREAD_MIGRATION)
        assert await db_session.scalar(count) == stored
        for mail in CUT_UNSEEN:
            with pytest.raises(IntegrityError) as refused:
                async with db_session.begin_nested():
                    await add(f"{turn}-down", (mail,))
            assert violated_constraint(refused.value) == (
                "ck_support_ticket_inbound_messages_text_or_attachment"
            )
        await add(f"{turn}-down", PREVIOUS)
        await step(db_session, "upgrade", UNREAD_MIGRATION)
        await add(f"{turn}-up", PREVIOUS + CUT_UNSEEN)
        stored += 8
        assert await db_session.scalar(count) == stored
    assert await connection.run_sync(schema) == whole
    served = text(
        "SELECT count(*) FROM support_ticket_inbound_messages WHERE body IS NULL AND truncated"
    )
    assert await db_session.scalar(served) == 6


# --- The migration ----------------------------------------------------------------------------


async def test_the_previous_api_still_writes_its_tickets_and_audit_rows(
    db_session: AsyncSession,
) -> None:
    world = await build_world(db_session)

    await ticket_id_of(db_session)
    await db_session.execute(
        AUDIT_INSERT, {"actor": world.agent.id, "action": "support_ticket.set_status"}
    )

    assert await db_session.scalar(text("SELECT reply_token FROM support_tickets")) is None
    [row] = await audit_rows(db_session)
    assert row.actor_user_id == world.agent.id


async def test_the_round_trip_touches_only_what_it_adds(db_session: AsyncSession) -> None:
    """Down, the answers, the tokens and the audit rows with no actor are gone, and nothing
    else is: not a ticket, not a staff member's audit row. The log is append-only on both
    sides."""
    # On the test session's transaction, which is rolled back: Postgres DDL is transactional.
    staff_id = await make_staff(db_session)
    ticket_id = await ticket_id_of(db_session)
    await db_session.execute(INSERT, values(ticket_id))
    await db_session.execute(
        text("UPDATE support_tickets SET reply_token = :token"), {"token": TOKEN}
    )
    await db_session.execute(
        AUDIT_INSERT, {"actor": staff_id, "action": "support_ticket.set_status"}
    )
    kept = await audit_rows(db_session)
    await db_session.execute(
        AUDIT_INSERT, {"actor": None, "action": "support_ticket.inbound_message"}
    )
    connection = await db_session.connection()
    # Later ones add a column after this one's (#783) and loosen a CHECK of its table (#916): off
    # first, on last.
    whole = await connection.run_sync(schema)
    await step(db_session, "downgrade", UNREAD_MIGRATION)
    await step(db_session, "downgrade", READ_POSITION_MIGRATION)
    at_head = await connection.run_sync(schema)

    def without_new(tables: dict[str, Any]) -> dict[str, Any]:
        stripped = {name: dict(shape) for name, shape in tables.items() if name != TABLE}
        tickets, audit = stripped["support_tickets"], stripped["audit_log"]
        tickets["columns"] = [c for c in tickets["columns"] if c[0] != "reply_token"]
        tickets["checks"] = [c for c in tickets["checks"] if "reply_token" not in c[0]]
        tickets["indexes"] = [i for i in tickets["indexes"] if "reply_token" not in i[0]]
        audit["columns"] = [c for c in audit["columns"] if c[0] != "actor_user_id"]
        audit["checks"] = [c for c in audit["checks"] if "actor_or_system" not in c[0]]
        return stripped

    def actor_nullable(tables: dict[str, Any]) -> bool:
        [column] = [c for c in tables["audit_log"]["columns"] if c[0] == "actor_user_id"]
        return bool(column[2])

    assert migration(INBOUND_MIGRATION).revision == "e4b7a92d6c15"
    for name in ("downgrade", "upgrade", "downgrade", "upgrade"):
        await step(db_session, name, INBOUND_MIGRATION)
        now = await connection.run_sync(schema)
        assert (TABLE in now) is actor_nullable(now) is (name == "upgrade")
        assert without_new(now) == without_new(at_head)
        assert await audit_rows(db_session) == kept
        assert await db_session.scalar(text("SELECT count(*) FROM support_tickets")) == 1
        with pytest.raises(DBAPIError, match="audit_log is append-only"):
            async with db_session.begin_nested():
                await db_session.execute(text("DELETE FROM audit_log"))
    assert await connection.run_sync(schema) == at_head
    await step(db_session, "upgrade", READ_POSITION_MIGRATION)
    await step(db_session, "upgrade", UNREAD_MIGRATION)
    assert await connection.run_sync(schema) == whole
    assert await db_session.scalar(text(f"SELECT count(*) FROM {TABLE}")) == 0  # noqa: S608 - fixed
