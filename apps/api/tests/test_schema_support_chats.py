"""Schema of the live support chat (#732): support_chats, support_chat_messages and
support_chat_reads, their constraints and indexes, and the migration round trip. Expand only:
Railway migrates while the previous API version still serves, so the upgrade may add these
tables and change nothing that version knows."""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import violated_constraint
from app.modules.support_chat.models import (
    ACTIVE_CHAT_INDEX,
    ACTIVE_STATUSES,
    LAST_READ_MESSAGE_FK,
    MESSAGE_MAX_LENGTH,
    SUBJECT_MAX_LENGTH,
    SupportChat,
    SupportChatStatus,
)
from tests.job_world import JobWorld, build_world
from tests.test_schema_support_tickets import migration, schema, step

MIGRATION = (
    Path(__file__).parents[1] / "alembic" / "versions" / "20261220_dfcae630c074_support_chats.py"
)
CHATS, MESSAGES, READS = "support_chats", "support_chat_messages", "support_chat_reads"
TABLES = (CHATS, MESSAGES, READS)
AT = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)

INSERT_CHAT = text(
    "INSERT INTO support_chats (pro_user_id, subject, status, assigned_agent_id, accepted_at, "
    "last_message_at, closed_at, closed_by_id) VALUES (:pro_user_id, :subject, :status, "
    ":assigned_agent_id, :accepted_at, :last_message_at, :closed_at, :closed_by_id) RETURNING id"
)
INSERT_MESSAGE = text(
    "INSERT INTO support_chat_messages (chat_id, sender_id, from_staff, body) "
    "VALUES (:chat_id, :sender_id, :from_staff, :body) RETURNING id"
)
INSERT_READ = text(
    "INSERT INTO support_chat_reads (chat_id, user_id, last_read_message_id, "
    "last_read_message_at) VALUES (:chat_id, :user_id, :message_id, :at)"
)

# Every name the three tables have in the database, as the models and ADR 0007 name them.
NAMES = {
    CHATS: {
        "pk_support_chats",
        "fk_support_chats_pro_user_id_users",
        "fk_support_chats_assigned_agent_id_users",
        "fk_support_chats_closed_by_id_users",
        "ck_support_chats_status",
        "ck_support_chats_subject_length",
        "ck_support_chats_subject_not_blank",
        "ck_support_chats_assignment_complete",
        "ck_support_chats_requested_unaccepted",
        "ck_support_chats_open_accepted",
        "ck_support_chats_accepted_has_message",
        "ck_support_chats_closed_at_matches_status",
        "ck_support_chats_closed_by_only_closed",
        "ix_support_chats_pro_user_id_created_at",
        "uq_support_chats_pro_user_id_active",
        "ix_support_chats_status_created_at",
        "ix_support_chats_status_last_message_at",
        "ix_support_chats_status_closed_at",
        "ix_support_chats_assigned_agent_id",
        "ix_support_chats_closed_by_id",
    },
    MESSAGES: {
        "pk_support_chat_messages",
        "fk_support_chat_messages_chat_id_support_chats",
        "fk_support_chat_messages_sender_id_users",
        "ck_support_chat_messages_body_length",
        "ck_support_chat_messages_body_not_blank",
        "ix_support_chat_messages_chat_id_created_at",
        "ix_support_chat_messages_sender_id",
    },
    READS: {
        "pk_support_chat_reads",
        "fk_support_chat_reads_chat_id_support_chats",
        "fk_support_chat_reads_user_id_users",
        # Named by hand: the convention's name is one character too long for Postgres.
        "fk_support_chat_reads_last_read_message_id_messages",
        "uq_support_chat_reads_chat_id",
        "ix_support_chat_reads_user_id",
        "ix_support_chat_reads_last_read_message_id",
    },
}
# (name, columns, unique) of every index, a unique constraint's included.
INDEXES = {
    CHATS: [
        ("ix_support_chats_assigned_agent_id", ("assigned_agent_id",), False),
        ("ix_support_chats_closed_by_id", ("closed_by_id",), False),
        ("ix_support_chats_pro_user_id_created_at", ("pro_user_id", "created_at", "id"), False),
        ("ix_support_chats_status_closed_at", ("status", "closed_at", "id"), False),
        ("ix_support_chats_status_created_at", ("status", "created_at", "id"), False),
        ("ix_support_chats_status_last_message_at", ("status", "last_message_at", "id"), False),
        ("uq_support_chats_pro_user_id_active", ("pro_user_id",), True),
    ],
    MESSAGES: [
        ("ix_support_chat_messages_chat_id_created_at", ("chat_id", "created_at", "id"), False),
        ("ix_support_chat_messages_sender_id", ("sender_id",), False),
    ],
    READS: [
        ("ix_support_chat_reads_last_read_message_id", ("last_read_message_id",), False),
        ("ix_support_chat_reads_user_id", ("user_id",), False),
        ("uq_support_chat_reads_chat_id", ("chat_id", "user_id"), True),
    ],
}
ID = ("id", "UUID", False, "gen_random_uuid()")
STAMPS = [
    ("created_at", "TIMESTAMP", False, "now()"),
    ("updated_at", "TIMESTAMP", False, "now()"),
]
# (name, type, nullable, default) of every column.
COLUMNS = {
    CHATS: [
        ID,
        ("pro_user_id", "UUID", False, None),
        ("subject", "VARCHAR(80)", False, None),
        ("status", "VARCHAR(32)", False, "'requested'::character varying"),
        ("assigned_agent_id", "UUID", True, None),
        ("accepted_at", "TIMESTAMP", True, None),
        ("last_message_at", "TIMESTAMP", True, None),
        ("closed_at", "TIMESTAMP", True, None),
        ("closed_by_id", "UUID", True, None),
        *STAMPS,
    ],
    MESSAGES: [
        ID,
        ("chat_id", "UUID", False, None),
        ("sender_id", "UUID", False, None),
        ("from_staff", "BOOLEAN", False, None),
        ("body", "TEXT", False, None),
        *STAMPS,
    ],
    READS: [
        ID,
        ("chat_id", "UUID", False, None),
        ("user_id", "UUID", False, None),
        ("last_read_message_id", "UUID", False, None),
        ("last_read_message_at", "TIMESTAMP", False, None),
        *STAMPS,
    ],
}


def requested(world: JobWorld, **changes: Any) -> dict[str, Any]:
    """A chat as the pro's create makes it: waiting for the team, nothing else set."""
    row: dict[str, Any] = {
        "pro_user_id": world.pro.id,
        "subject": "Where is my payout?",
        "status": "requested",
        "assigned_agent_id": None,
        "accepted_at": None,
        "last_message_at": None,
        "closed_at": None,
        "closed_by_id": None,
    }
    return row | changes


def opened(world: JobWorld, **changes: Any) -> dict[str, Any]:
    """A chat an agent accepted with the first message."""
    accepted = {"assigned_agent_id": world.agent.id, "accepted_at": AT, "last_message_at": AT}
    return requested(world, status="open") | accepted | changes


def closed(world: JobWorld, **changes: Any) -> dict[str, Any]:
    """A chat the agent who worked it closed."""
    return opened(world, status="closed", closed_at=AT, closed_by_id=world.agent.id) | changes


SHAPES = {"requested": requested, "open": opened, "closed": closed}


async def add_chat(session: AsyncSession, row: dict[str, Any]) -> uuid.UUID:
    chat_id: uuid.UUID = (await session.execute(INSERT_CHAT, row)).scalar_one()
    return chat_id


async def add_message(
    session: AsyncSession, chat_id: uuid.UUID, sender_id: uuid.UUID, **changes: Any
) -> uuid.UUID:
    row = {"chat_id": chat_id, "sender_id": sender_id, "from_staff": False, "body": "Hello"}
    message_id: uuid.UUID = (await session.execute(INSERT_MESSAGE, row | changes)).scalar_one()
    return message_id


async def refused(session: AsyncSession, statement: Any, row: dict[str, Any]) -> str | None:
    """The constraint that refuses the row; the session stays usable."""
    with pytest.raises(IntegrityError) as error:
        async with session.begin_nested():
            await session.execute(statement, row)
    return violated_constraint(error.value)


async def count(session: AsyncSession, table: str) -> int:
    return int(await session.scalar(text(f"SELECT count(*) FROM {table}")) or 0)  # noqa: S608 - fixed names


async def test_the_tables_have_their_named_constraints_and_indexes(
    db_session: AsyncSession,
) -> None:
    def shapes(connection: Connection) -> dict[str, Any]:
        at_head = schema(connection)
        return {table: at_head[table] for table in TABLES}

    def predicate(connection: Connection) -> str:
        found = connection.execute(
            text(
                "SELECT pg_get_expr(indpred, indrelid) FROM pg_index "
                "WHERE indexrelid = CAST(:name AS regclass)"
            ),
            {"name": ACTIVE_CHAT_INDEX},
        ).scalar_one()
        return str(found)

    connection = await db_session.connection()
    tables = await connection.run_sync(shapes)

    for table, shape in tables.items():
        names = {
            shape["primary_key"],
            *shape["foreign_keys"],
            *shape["uniques"],
            *(name for name, _ in shape["checks"]),
            *(name for name, _, _ in shape["indexes"]),
        }
        assert names == NAMES[table], table
        assert shape["indexes"] == INDEXES[table], table
        assert shape["columns"] == COLUMNS[table], table
    assert LAST_READ_MESSAGE_FK in NAMES[READS]
    assert all(len(name) <= 63 for names in NAMES.values() for name in names)
    # The one-active index covers exactly the active statuses.
    active = await connection.run_sync(predicate)
    covered = {status for status in SupportChatStatus if f"'{status.value}'" in active}
    assert covered == set(ACTIVE_STATUSES) == {SupportChatStatus.REQUESTED, SupportChatStatus.OPEN}


async def test_a_new_chat_is_requested_with_nothing_set(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    chat = SupportChat(pro_user_id=world.pro.id, subject="Where is my payout?")
    db_session.add(chat)
    await db_session.flush()
    await db_session.refresh(chat)

    assert chat.status is SupportChatStatus.REQUESTED
    assert (chat.assigned_agent_id, chat.accepted_at, chat.last_message_at) == (None, None, None)
    assert (chat.closed_at, chat.closed_by_id) == (None, None)
    assert chat.created_at == chat.updated_at


async def test_one_active_chat_per_pro(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    first = await add_chat(db_session, requested(world))

    # While the first waits, and once it is open, the pro cannot hold another active chat.
    for row in (requested(world), opened(world)):
        assert await refused(db_session, INSERT_CHAT, row) == ACTIVE_CHAT_INDEX
    await db_session.execute(
        text(
            "UPDATE support_chats SET status = 'open', assigned_agent_id = :agent, "
            "accepted_at = :at, last_message_at = :at WHERE id = :id"
        ),
        {"agent": world.agent.id, "at": AT, "id": first},
    )
    for row in (requested(world), opened(world)):
        assert await refused(db_session, INSERT_CHAT, row) == ACTIVE_CHAT_INDEX
    # Another pro's active chat never collides, and a closed chat of this pro is no obstacle.
    await add_chat(db_session, requested(world, pro_user_id=world.other_pro.id))
    await add_chat(db_session, closed(world))
    assert await count(db_session, CHATS) == 3

    # Once the first is closed, a new one inserts; the pro then holds two closed chats.
    await db_session.execute(
        text(
            "UPDATE support_chats SET status = 'closed', closed_at = :at, closed_by_id = :agent "
            "WHERE id = :id"
        ),
        {"agent": world.agent.id, "at": AT, "id": first},
    )
    second = await add_chat(db_session, requested(world))
    assert await refused(db_session, INSERT_CHAT, requested(world)) == ACTIVE_CHAT_INDEX
    # A closed chat cannot come back while another is active.
    with pytest.raises(IntegrityError) as error:
        async with db_session.begin_nested():
            await db_session.execute(
                text(
                    "UPDATE support_chats SET status = 'open', closed_at = NULL, "
                    "closed_by_id = NULL WHERE id = :id"
                ),
                {"id": first},
            )
    assert violated_constraint(error.value) == ACTIVE_CHAT_INDEX
    statuses = await db_session.execute(
        text("SELECT id, status FROM support_chats WHERE pro_user_id = :pro"),
        {"pro": world.pro.id},
    )
    assert sorted(status for _, status in statuses) == ["closed", "closed", "requested"]
    assert second != first


@pytest.mark.parametrize(
    ("shape", "bad", "constraint"),
    [
        # closed without closed_at
        ("requested", {"status": "closed"}, "ck_support_chats_closed_at_matches_status"),
        # closed_at set while open, or while requested
        ("open", {"closed_at": AT}, "ck_support_chats_closed_at_matches_status"),
        ("requested", {"closed_at": AT}, "ck_support_chats_closed_at_matches_status"),
        # requested, yet accepted or written in
        ("open", {"status": "requested"}, "ck_support_chats_requested_unaccepted"),
        ("requested", {"last_message_at": AT}, "ck_support_chats_requested_unaccepted"),
        # open without accepted_at
        ("requested", {"status": "open"}, "ck_support_chats_open_accepted"),
        # an agent without accepted_at, and the reverse
        ("requested", {"assigned_agent_id": "agent"}, "ck_support_chats_assignment_complete"),
        ("open", {"assigned_agent_id": None}, "ck_support_chats_assignment_complete"),
        ("closed", {"assigned_agent_id": None}, "ck_support_chats_assignment_complete"),
        # accepted_at without the first message
        ("open", {"last_message_at": None}, "ck_support_chats_accepted_has_message"),
        ("closed", {"last_message_at": None}, "ck_support_chats_accepted_has_message"),
        # closed_by_id while open, or while requested
        ("open", {"closed_by_id": "agent"}, "ck_support_chats_closed_by_only_closed"),
        ("requested", {"closed_by_id": "agent"}, "ck_support_chats_closed_by_only_closed"),
        # an unknown status
        ("requested", {"status": "archived"}, "ck_support_chats_status"),
        ("requested", {"status": "in_progress"}, "ck_support_chats_status"),
        # rows that point nowhere
        ("requested", {"pro_user_id": "nobody"}, "fk_support_chats_pro_user_id_users"),
        ("open", {"assigned_agent_id": "nobody"}, "fk_support_chats_assigned_agent_id_users"),
        ("closed", {"closed_by_id": "nobody"}, "fk_support_chats_closed_by_id_users"),
    ],
    ids=lambda value: (
        "+".join(f"{key}={str(item)[:10]}" for key, item in value.items())
        if isinstance(value, dict)
        else str(value).removeprefix("ck_support_chats_").removeprefix("fk_support_chats_")
    ),
)
async def test_chats_refuse_bad_rows(
    db_session: AsyncSession, shape: str, bad: dict[str, Any], constraint: str
) -> None:
    world = await build_world(db_session)
    stand_ins = {"agent": world.agent.id, "nobody": uuid.uuid4()}
    changes = {
        key: stand_ins.get(value, value) if isinstance(value, str) else value
        for key, value in bad.items()
    }

    # Each row breaks exactly one rule, so the name is the rule that refused it.
    assert await refused(db_session, INSERT_CHAT, SHAPES[shape](world, **changes)) == constraint
    assert await count(db_session, CHATS) == 0


@pytest.mark.parametrize("column", ["pro_user_id", "subject", "status"])
async def test_chats_refuse_a_missing_value(db_session: AsyncSession, column: str) -> None:
    world = await build_world(db_session)

    # NOT NULL names no constraint.
    assert await refused(db_session, INSERT_CHAT, requested(world, **{column: None})) is None


async def test_chats_accept_the_edge_rows(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    rows = [
        # closed by the account deletion: nobody closed it, accepted before or never
        closed(world, closed_by_id=None),
        requested(world, status="closed", closed_at=AT),
        # closed by the team without ever being accepted
        requested(world, status="closed", closed_at=AT, closed_by_id=world.agent.id),
        # closed by another staff member than the one assigned
        closed(world, closed_by_id=world.admin.id),
        # open with everything set
        opened(world),
    ]

    for row in rows:
        await add_chat(db_session, row)

    assert await count(db_session, CHATS) == len(rows)


async def test_subject_bounds(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    length, blank = "ck_support_chats_subject_length", "ck_support_chats_subject_not_blank"

    assert await refused(db_session, INSERT_CHAT, requested(world, subject="")) in {length, blank}
    for subject in (" ", " \n\t"):
        assert await refused(db_session, INSERT_CHAT, requested(world, subject=subject)) == blank
    # One over: the varchar(80) refuses it before the CHECK does.
    with pytest.raises((IntegrityError, DBAPIError)):
        async with db_session.begin_nested():
            await db_session.execute(
                INSERT_CHAT, requested(world, subject="s" * (SUBJECT_MAX_LENGTH + 1))
            )
    assert await count(db_session, CHATS) == 0

    await add_chat(db_session, requested(world, subject="s" * SUBJECT_MAX_LENGTH))
    await add_chat(db_session, requested(world, pro_user_id=world.other_pro.id, subject="s"))
    assert (SUBJECT_MAX_LENGTH, await count(db_session, CHATS)) == (80, 2)


async def test_message_body_bounds(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    chat_id = await add_chat(db_session, opened(world))
    length = "ck_support_chat_messages_body_length"
    blank = "ck_support_chat_messages_body_not_blank"

    def message(**changes: Any) -> dict[str, Any]:
        row = {"chat_id": chat_id, "sender_id": world.pro.id, "from_staff": False, "body": "Hi"}
        return row | changes

    assert await refused(db_session, INSERT_MESSAGE, message(body="")) in {length, blank}
    for body in (" ", " \n\t"):
        assert await refused(db_session, INSERT_MESSAGE, message(body=body)) == blank
    too_long = message(body="b" * (MESSAGE_MAX_LENGTH + 1))
    assert await refused(db_session, INSERT_MESSAGE, too_long) == length
    # NOT NULL names no constraint.
    for column in ("body", "from_staff", "chat_id", "sender_id"):
        assert await refused(db_session, INSERT_MESSAGE, message(**{column: None})) is None
    nowhere = {
        "chat_id": "fk_support_chat_messages_chat_id_support_chats",
        "sender_id": "fk_support_chat_messages_sender_id_users",
    }
    for column, constraint in nowhere.items():
        row = message(**{column: uuid.uuid4()})
        assert await refused(db_session, INSERT_MESSAGE, row) == constraint
    assert await count(db_session, MESSAGES) == 0

    await add_message(db_session, chat_id, world.pro.id, body="b" * MESSAGE_MAX_LENGTH)
    await add_message(db_session, chat_id, world.agent.id, from_staff=True, body="b")
    assert (MESSAGE_MAX_LENGTH, await count(db_session, MESSAGES)) == (2000, 2)


async def test_one_read_marker_per_user_per_chat(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    chat_id = await add_chat(db_session, opened(world))
    message_id = await add_message(db_session, chat_id, world.agent.id, from_staff=True)
    marker = {"chat_id": chat_id, "user_id": world.pro.id, "message_id": message_id, "at": AT}
    await db_session.execute(INSERT_READ, marker)

    assert await refused(db_session, INSERT_READ, marker) == "uq_support_chat_reads_chat_id"
    nowhere = {
        "chat_id": "fk_support_chat_reads_chat_id_support_chats",
        "user_id": "fk_support_chat_reads_user_id_users",
        "message_id": LAST_READ_MESSAGE_FK,
    }
    for column, constraint in nowhere.items():
        row = marker | {"user_id": world.agent.id, column: uuid.uuid4()}
        assert await refused(db_session, INSERT_READ, row) == constraint
    for column in ("chat_id", "user_id", "message_id", "at"):
        row = marker | {"user_id": world.agent.id, column: None}
        assert await refused(db_session, INSERT_READ, row) is None

    # Each staff member has their own marker in the chat, and the pro one in each chat.
    for reader in (world.agent.id, world.admin.id):
        await db_session.execute(INSERT_READ, marker | {"user_id": reader})
    other = await add_chat(db_session, closed(world))
    message_id = await add_message(db_session, other, world.agent.id, from_staff=True)
    await db_session.execute(INSERT_READ, marker | {"chat_id": other, "message_id": message_id})
    assert await count(db_session, READS) == 4


async def test_every_foreign_key_is_indexed_and_none_cascades(db_session: AsyncSession) -> None:
    def foreign_keys(connection: Connection) -> dict[tuple[str, str], tuple[bool, Any]]:
        inspector = inspect(connection)
        found: dict[tuple[str, str], tuple[bool, Any]] = {}
        for table in TABLES:
            # A whole btree: a partial index serves no foreign key.
            whole = [
                tuple(index["column_names"])
                for index in inspector.get_indexes(table)
                if not {"postgresql_where", "postgresql_using"} & set(index["dialect_options"])
            ]
            for key in inspector.get_foreign_keys(table):
                columns = tuple(key["constrained_columns"])
                indexed = any(index[: len(columns)] == columns for index in whole)
                found[table, ",".join(columns)] = (indexed, key["options"])
        return found

    keys = await (await db_session.connection()).run_sync(foreign_keys)

    assert set(keys) == {
        (CHATS, "pro_user_id"),
        (CHATS, "assigned_agent_id"),
        (CHATS, "closed_by_id"),
        (MESSAGES, "chat_id"),
        (MESSAGES, "sender_id"),
        (READS, "chat_id"),
        (READS, "user_id"),
        (READS, "last_read_message_id"),
    }
    # No ON DELETE or ON UPDATE action anywhere: a parent row with history cannot go.
    assert list(keys.values()) == [(True, {})] * len(keys)


async def test_a_parent_row_cannot_be_deleted_under_its_children(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    chat_id = await add_chat(db_session, opened(world))
    message_id = await add_message(db_session, chat_id, world.agent.id, from_staff=True)
    await db_session.execute(
        INSERT_READ,
        {"chat_id": chat_id, "user_id": world.pro.id, "message_id": message_id, "at": AT},
    )

    for table, row_id in ((MESSAGES, message_id), (CHATS, chat_id)):
        statement = text(f"DELETE FROM {table} WHERE id = :id")  # noqa: S608 - fixed names
        assert await refused(db_session, statement, {"id": row_id}) is not None
    assert [await count(db_session, table) for table in TABLES] == [1, 1, 1]


async def test_the_round_trip_touches_only_the_new_tables(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    chat_id = await add_chat(db_session, opened(world))
    message_id = await add_message(db_session, chat_id, world.agent.id, from_staff=True)
    await db_session.execute(
        INSERT_READ,
        {"chat_id": chat_id, "user_id": world.pro.id, "message_id": message_id, "at": AT},
    )
    connection = await db_session.connection()
    at_head = await connection.run_sync(schema)
    others = {name: shape for name, shape in at_head.items() if name not in TABLES}
    # Everything the migration names: tables, indexes and constraints.
    left = text(
        "SELECT (SELECT count(*) FROM pg_class WHERE relname LIKE '%support\\_chat%') + "
        "(SELECT count(*) FROM pg_constraint WHERE conname LIKE '%support\\_chat%')"
    )
    named = sum(len(names) for names in NAMES.values()) + len(TABLES)

    assert migration(MIGRATION).revision == "dfcae630c074"
    assert migration(MIGRATION).down_revision == "a7c41e9b5d20"
    # Every index is a pg_class row, and the pk and uq constraints are both.
    assert await db_session.scalar(left) > named
    for name in ("downgrade", "upgrade", "downgrade", "upgrade"):
        # Down with rows in all three: the children go first.
        await step(db_session, name, MIGRATION)
        now = await connection.run_sync(schema)
        # Every table the previous version knows is the same on both sides.
        assert {table: shape for table, shape in now.items() if table not in TABLES} == others
        assert [table in now for table in TABLES] == [name == "upgrade"] * 3
        if name == "downgrade":
            assert await db_session.scalar(left) == 0
    # Up again, the tables are exactly the ones it made, and empty.
    assert await connection.run_sync(schema) == at_head
    assert [await count(db_session, table) for table in TABLES] == [0, 0, 0]
