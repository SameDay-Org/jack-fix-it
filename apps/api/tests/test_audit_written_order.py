"""The order the audit log was written in (#981): a number the database gives each row, which the
admins' two lists sort by. Its migration, the rows from before it, the two cases a clock gets wrong,
the pages across the two kinds of rows, and the plans of the lists."""

import asyncio
import base64
import importlib.util
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, Final

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, event, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.modules.audit.models import AuditLog
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction, AuditEntity, AuditEntityType, AuditRows
from app.modules.users.types import UserRole
from tests.activity_rows import NOON, ZONE, build_staffed_world, read, read_all, wrote
from tests.audit_helpers import make_staff
from tests.conftest import Committed, backend_pid, make_settings, wait_until_blocked
from tests.job_world import JobWorld

MIGRATION: Final = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "20261231_c2f7a90d5e18_audit_log_written_order.py"
)
CLAIM: Final = AuditAction.REQUEST_CLAIM
SECOND: Final = timedelta(seconds=1)
TICKET: Final = AuditEntity(AuditEntityType.SUPPORT_TICKET, uuid.uuid4())
LOW, HIGH = uuid.UUID(int=1), uuid.UUID(int=2)
EACH_LIST: Final = pytest.mark.parametrize("name", ["activity", "search"])


@pytest.fixture
def settings() -> Settings:
    return make_settings(
        business_time_zone=ZONE, request_list_default_limit=4, request_list_max_limit=30
    )


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_staffed_world(db_session)


def the_list(name: str, person_id: uuid.UUID) -> str:
    """One of the two lists that answer this person's rows."""
    return {
        "activity": f"/v1/admin/agents/{person_id}/activity",
        "search": "/v1/admin/audit",
    }[name]


def ids(items: list[dict[str, Any]]) -> list[str]:
    return [item["id"] for item in items]


# --- The order ---


@EACH_LIST
@pytest.mark.parametrize("row_ids", [(LOW, HIGH), (HIGH, LOW)], ids=["ids up", "ids down"])
@pytest.mark.parametrize("step", [timedelta(0), -SECOND], ids=["one time", "the clock went back"])
async def test_the_change_made_last_is_listed_first_whatever_the_clock_said(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    name: str,
    row_ids: tuple[uuid.UUID, uuid.UUID],
    step: timedelta,
) -> None:
    """Equal times and a clock set back, each with the ids both ways: neither the time nor the id
    places a row that has a number."""
    first, last = [
        await wrote(db_session, world.agent, CLAIM, at=NOON + n * step, row_id=row_id)
        for n, row_id in enumerate(row_ids)
    ]
    path = the_list(name, world.agent.id)

    whole = await read(db_client, world.admin, path)
    paged = await read_all(db_client, world.admin, path, limit=1)

    assert ids(whole["items"]) == [last, first]
    assert ids(paged) == [last, first]


async def test_a_change_that_waited_for_anothers_lock_has_the_higher_number(
    committed: Committed,
) -> None:
    """Its transaction began first and its row is written last. Two real transactions on one lock,
    neither committed: a row of the log could never be deleted."""
    lock = select(func.pg_advisory_xact_lock(981))

    async def number(session: AsyncSession) -> int:
        await AuditService(session).record_system_event(
            AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE, TICKET, {}, {}
        )
        statement = select(AuditLog.written_order).where(AuditLog.entity_id == TICKET.id)
        written = (await session.scalars(statement)).one()
        assert written is not None
        return written

    async with committed.sessions() as waits, committed.sessions() as holds:
        waiter, holder = await backend_pid(waits), await backend_pid(holds)
        await holds.execute(lock)
        waiting = asyncio.create_task(waits.execute(lock))
        await wait_until_blocked(committed.sessions, waiter=waiter, holder=holder)
        first = await number(holds)
        await holds.rollback()
        await waiting
        last = await number(waits)

    assert first < last


# --- The rows from before, and the pages ---


@EACH_LIST
async def test_the_rows_from_before_the_numbers_are_the_oldest(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, name: str
) -> None:
    """By their time, then by their id, also when a numbered row has an older time than theirs. The
    pages cross from one kind to the other, from any row on, and none is skipped or repeated."""
    agent = world.agent
    numbered = [await wrote(db_session, agent, CLAIM, at=NOON - n * SECOND) for n in range(3)]
    before = {
        await wrote(db_session, agent, CLAIM, at=at, row_id=row_id, numbered=False): (at, row_id)
        for at, row_id in (
            (NOON - SECOND, HIGH),
            (NOON + SECOND, uuid.UUID(int=3)),
            (NOON - SECOND, LOW),
        )
    }
    expected = [*reversed(numbered), *sorted(before, key=lambda row: before[row], reverse=True)]
    path = the_list(name, agent.id)

    assert ids((await read(db_client, world.admin, path, limit=30))["items"]) == expected
    for size in (1, 2, 3, 4):
        assert ids(await read_all(db_client, world.admin, path, limit=size)) == expected, size


@EACH_LIST
async def test_a_cursor_of_the_api_before_the_numbers_goes_on_from_its_row(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, name: str
) -> None:
    """The two APIs run side by side while one is deployed: a cursor is still a row's time and id,
    so each reads the other's."""
    agent, path = world.agent, the_list(name, world.agent.id)
    times = {
        await wrote(db_session, agent, CLAIM, at=at, numbered=numbered): at
        for at, numbered in (
            (NOON, False),
            (NOON + SECOND, False),
            (NOON + 3 * SECOND, True),
            (NOON + 2 * SECOND, True),
        )
    }
    listed = list(reversed(times))

    for place, row in enumerate(listed):
        raw = f"{times[row].isoformat()}|{row}"
        cursor = base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")
        rest = await read(db_client, world.admin, path, cursor=cursor)
        assert ids(rest["items"]) == listed[place + 1 :], place
        if place + 1 < len(listed):
            page = await read(db_client, world.admin, path, limit=place + 1)
            assert page["next_cursor"] == cursor


# --- The number ---


async def test_the_database_numbers_every_row_whoever_writes_it(db_session: AsyncSession) -> None:
    """Through the service, as the API before the numbers did (which does not know the column) and
    by hand (docs/stripe-money.md): one after the other, all from the same sequence."""
    admin = await make_staff(db_session)
    by_hand = (
        "INSERT INTO audit_log (actor_user_id, action, entity_type, entity_id, before, after)"
        " VALUES (:admin, 'dispute.refund_reconciled', 'dispute', gen_random_uuid(), '{}', '{}')"
    )
    await AuditService(db_session).record_outcome(admin, CLAIM, TICKET, {}, {})
    await db_session.execute(text(by_hand), {"admin": admin})
    await AuditService(db_session).record_outcome(admin, CLAIM, TICKET, {}, {})

    actions = (
        await db_session.scalars(select(AuditLog.action).order_by(AuditLog.written_order))
    ).all()
    numbers = (await db_session.scalars(select(AuditLog.written_order))).all()

    assert actions == [CLAIM.value, "dispute.refund_reconciled", CLAIM.value]
    assert None not in numbers
    assert len(set(numbers)) == 3


# --- The migration ---


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("audit_written_order_migration", MIGRATION)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def migrate(session: AsyncSession, name: str) -> None:
    def run(connection: Connection) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration(), name)()

    await (await session.connection()).run_sync(run)


async def shape(session: AsyncSession) -> list[tuple[str, ...]]:
    """What the migration adds: the column, its sequence and its indexes, as Postgres has them."""
    rows = await session.execute(
        text(
            "SELECT 'column', data_type, is_nullable, column_default"
            " FROM information_schema.columns"
            " WHERE table_name = 'audit_log' AND column_name = 'written_order'"
            " UNION ALL SELECT 'sequence', data_type::text, cycle::text, cache_size::text"
            " FROM pg_sequences WHERE sequencename = 'audit_log_written_order_seq'"
            " UNION ALL SELECT 'index', indexname, '', '' FROM pg_indexes"
            " WHERE tablename = 'audit_log' AND indexname LIKE '%written_order'"
            " ORDER BY 1, 2"
        )
    )
    return [tuple(row) for row in rows]


async def test_the_rows_already_there_get_no_number_and_are_not_rewritten(
    db_session: AsyncSession,
) -> None:
    """Down and up again, on the test's rolled-back transaction: the old rows keep their place on
    disk and have no number, and the next one has. The log is still append-only."""
    at_head = await shape(db_session)
    admin = await make_staff(db_session)
    audit = AuditService(db_session)
    await migrate(db_session, "downgrade")
    assert await shape(db_session) == []
    by_hand = text(
        "INSERT INTO audit_log (actor_user_id, action, entity_type, entity_id, before, after)"
        " SELECT :admin, 'made.up', 'dispute', gen_random_uuid(), '{}', '{}'"
        " FROM generate_series(1, 3)"
    )
    await db_session.execute(by_hand, {"admin": admin})
    where = text("SELECT ctid::text, xmin::text, id FROM audit_log ORDER BY id")
    there = (await db_session.execute(where)).all()

    await migrate(db_session, "upgrade")

    assert await shape(db_session) == at_head
    assert at_head == [
        ("column", "bigint", "YES", "nextval('audit_log_written_order_seq'::regclass)"),
        ("index", "ix_audit_log_actor_user_id_written_order", "", ""),
        ("index", "ix_audit_log_written_order", "", ""),
        ("sequence", "bigint", "false", "1"),
    ]
    assert (await db_session.execute(where)).all() == there
    await audit.record_outcome(admin, CLAIM, TICKET, {}, {})
    numbers = select(AuditLog.action, AuditLog.written_order).order_by(AuditLog.action)
    assert [tuple(row) for row in await db_session.execute(numbers)] == [
        *[("made.up", None)] * 3,
        (CLAIM.value, 1),
    ]
    with pytest.raises(DBAPIError, match="audit_log is append-only"):
        await db_session.execute(text("UPDATE audit_log SET written_order = 1"))


# --- The plans ---


@pytest.mark.parametrize("next_page", [False, True], ids=["first page", "next page"])
@pytest.mark.parametrize(
    ("whose", "index"),
    [
        ("theirs", "ix_audit_log_actor_user_id_written_order"),
        ("everyone's", "ix_audit_log_written_order"),
    ],
)
async def test_a_page_runs_on_the_lists_index(
    db_session: AsyncSession, whose: str, index: str, next_page: bool
) -> None:
    """One person's page reads their rows only, though everyone else's are all newer: by place
    alone, it would walk every one of those first (#727)."""
    left = await make_staff(db_session, email="left@audit.example", role=UserRole.AGENT)
    here = await make_staff(db_session, email="here@audit.example", role=UserRole.AGENT)
    await db_session.execute(
        text(
            "INSERT INTO audit_log"
            " (id, actor_user_id, action, entity_type, entity_id, before, after, created_at)"
            " SELECT gen_random_uuid(), CASE WHEN n > 500 THEN CAST(:here AS uuid)"
            " ELSE CAST(:left AS uuid) END, 'service_request.claim', 'service_request',"
            " gen_random_uuid(), '{}', '{}', now() + n * interval '1 minute'"
            " FROM generate_series(1, 1000) n"
        ),
        {"left": left, "here": here},
    )
    await db_session.execute(text("ANALYZE audit_log"))
    rows = AuditRows(actor_user_id=left if whose == "theirs" else None)
    audit = AuditService(db_session)
    before: tuple[datetime, uuid.UUID] | None = None
    if next_page:
        last = (await audit.entries(rows, limit=21, before=None))[-1]
        before = (last.created_at, last.id)
    connection = await db_session.connection()
    sent: list[tuple[str, Any]] = []

    def record(*args: Any) -> None:
        sent.append((args[2], args[3]))

    event.listen(connection.sync_connection, "before_cursor_execute", record)
    try:
        page = await audit.entries(rows, limit=21, before=before)
    finally:
        event.remove(connection.sync_connection, "before_cursor_execute", record)

    assert len(page) == 21
    ((statement, values),) = sent
    plan = "\n".join((await connection.exec_driver_sql(f"EXPLAIN {statement}", values)).scalars())
    assert f"using {index} on" in plan, plan
