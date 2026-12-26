"""The audit log's indexes by actor and time, and by time (#727, #795): their columns, the
migration's round trip on the test session's rolled-back transaction, the bound that lets a
count of the day read only the day's rows, and the plan of one person's page."""

import importlib.util
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, event, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction, AuditMatch, AuditRows
from app.modules.users.types import UserRole
from tests.audit_helpers import make_staff

MIGRATION = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "20261223_175a34e684e9_audit_log_by_actor_and_time.py"
)
ADDED = {
    "ix_audit_log_actor_user_id_created_at": "(actor_user_id, created_at)",
    "ix_audit_log_created_at": "(created_at)",
}


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("audit_log_by_time_migration", MIGRATION)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def step(session: AsyncSession, name: str) -> None:
    def run(connection: Connection) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration(), name)()

    await (await session.connection()).run_sync(run)


async def indexes(session: AsyncSession) -> dict[str, str]:
    """The table's indexes: each one's name and what it covers."""
    rows = await session.execute(
        text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'audit_log'")
    )
    return {name: definition.split(" USING btree ")[1] for name, definition in rows}


async def test_the_log_is_indexed_by_actor_and_time_and_by_time(db_session: AsyncSession) -> None:
    assert await indexes(db_session) == {
        **ADDED,
        "pk_audit_log": "(id)",
        "ix_audit_log_entity": "(entity_type, entity_id)",
        "ix_audit_log_actor_user_id": "(actor_user_id)",
    }


async def test_the_round_trip_touches_only_the_two_new_indexes(db_session: AsyncSession) -> None:
    at_head = await indexes(db_session)
    before = {name: covers for name, covers in at_head.items() if name not in ADDED}

    for name in ("downgrade", "upgrade", "downgrade", "upgrade"):
        await step(db_session, name)
        assert await indexes(db_session) == (at_head if name == "upgrade" else before)


def test_a_count_of_the_day_is_bounded_by_the_day() -> None:
    """The panel home's `resolved_today` (#795): the actor and the start of the day are both in
    the statement, the two columns of the index, so no older row is read."""
    actor_id, midnight = uuid.uuid4(), datetime(2031, 4, 20, 4, tzinfo=UTC)

    statement = AuditService.count_since(
        actor_id, midnight, [AuditMatch(AuditAction.REQUEST_FOLLOWUP_DONE)]
    ).compile()

    where = str(statement).split("WHERE ")[1]
    assert where.startswith("audit_log.actor_user_id = ")
    assert " AND audit_log.created_at >= " in where
    assert {actor_id, midnight} <= set(statement.params.values())


@pytest.mark.parametrize("before", [None, (datetime(2031, 4, 20, tzinfo=UTC), uuid.UUID(int=0))])
async def test_the_page_of_someone_who_left_reads_only_their_own_rows(
    db_session: AsyncSession, before: tuple[datetime, uuid.UUID] | None
) -> None:
    """Everyone else's rows are newer than all of theirs: read by time alone, the page would walk
    every one of those first."""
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
    connection = await db_session.connection()
    sent: list[tuple[str, Any]] = []

    def record(*args: Any) -> None:
        sent.append((args[2], args[3]))

    event.listen(connection.sync_connection, "before_cursor_execute", record)
    try:
        page = await AuditService(db_session).entries(
            AuditRows(actor_user_id=left), limit=21, before=before
        )
    finally:
        event.remove(connection.sync_connection, "before_cursor_execute", record)

    assert len(page) == 21
    ((statement, values),) = sent
    plan = "\n".join((await connection.exec_driver_sql(f"EXPLAIN {statement}", values)).scalars())
    assert "ix_audit_log_actor_user_id_created_at" in plan, plan
