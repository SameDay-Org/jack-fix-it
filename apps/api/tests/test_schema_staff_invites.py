"""Schema of the staff invites (#721): staff_invites, its constraints, and the migration round
trip (upgrade, downgrade, upgrade) on the test session's rolled-back transaction."""

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.staff.models import StaffInvite
from app.modules.users.types import UserRole
from tests.audit_helpers import make_staff

MIGRATION = (
    Path(__file__).parents[1] / "alembic" / "versions" / "20261217_a7c41e9b5d20_staff_invites.py"
)
TABLE = "staff_invites"


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("staff_invites_migration", MIGRATION)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def step(session: AsyncSession, name: str) -> None:
    """Runs the migration's upgrade or downgrade on the test session's transaction, which is
    rolled back: Postgres DDL is transactional, so the shared test database keeps its head."""
    module = migration()

    def run(connection: Connection) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(module, name)()

    await (await session.connection()).run_sync(run)


async def agent_and_admin(session: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    admin = await make_staff(session, email="admin.schema721@example.com")
    agent = await make_staff(session, email="agent.schema721@example.com", role=UserRole.AGENT)
    return agent, admin


def invite(agent: uuid.UUID, admin: uuid.UUID, **overrides: object) -> StaffInvite:
    now = datetime.now(UTC)
    values: dict[str, object] = {
        "user_id": agent,
        "created_by": admin,
        "token_hash": uuid.uuid4().hex + uuid.uuid4().hex,
        "created_at": now,
        "expires_at": now + timedelta(hours=72),
    }
    values.update(overrides)
    return StaffInvite(**values)


async def refused(session: AsyncSession, *rows: StaffInvite) -> str:
    """The name of the constraint that refuses the rows, each insert in its own savepoint."""
    savepoint = await session.begin_nested()
    try:
        for row in rows:
            session.add(row)
            await session.flush()
    except IntegrityError as error:
        await savepoint.rollback()
        return str(error.orig)
    await savepoint.rollback()
    raise AssertionError("the rows were accepted")


async def test_one_open_invite_per_agent(db_session: AsyncSession) -> None:
    agent, admin = await agent_and_admin(db_session)

    message = await refused(db_session, invite(agent, admin), invite(agent, admin))

    assert "uq_staff_invites_open_user" in message


async def test_a_spent_invite_leaves_room_for_the_next(db_session: AsyncSession) -> None:
    agent, admin = await agent_and_admin(db_session)
    now = datetime.now(UTC)
    db_session.add_all(
        [
            invite(agent, admin, revoked_at=now),
            invite(agent, admin, accepted_at=now),
            invite(agent, admin),
        ]
    )

    await db_session.flush()


async def test_an_invite_cannot_be_accepted_and_revoked(db_session: AsyncSession) -> None:
    agent, admin = await agent_and_admin(db_session)
    now = datetime.now(UTC)

    message = await refused(db_session, invite(agent, admin, accepted_at=now, revoked_at=now))

    assert "ck_staff_invites_one_end" in message


async def test_the_token_digest_is_unique(db_session: AsyncSession) -> None:
    agent, admin = await agent_and_admin(db_session)
    other = await make_staff(db_session, email="other.schema721@example.com", role=UserRole.AGENT)
    digest = "a" * 64

    message = await refused(
        db_session,
        invite(agent, admin, token_hash=digest),
        invite(other, admin, token_hash=digest),
    )

    assert "uq_staff_invites_token_hash" in message


async def test_expiry_after_creation(db_session: AsyncSession) -> None:
    agent, admin = await agent_and_admin(db_session)
    now = datetime.now(UTC)

    message = await refused(db_session, invite(agent, admin, created_at=now, expires_at=now))

    assert "ck_staff_invites_expires_after_creation" in message


async def test_an_invite_needs_its_accounts(db_session: AsyncSession) -> None:
    _, admin = await agent_and_admin(db_session)

    message = await refused(db_session, invite(uuid.uuid4(), admin))

    assert "fk_staff_invites_user_id_users" in message


async def test_the_round_trip(db_session: AsyncSession) -> None:
    def shape(connection: Connection) -> tuple[bool, set[str]]:
        inspector = inspect(connection)
        indexes = (
            {index["name"] for index in inspector.get_indexes(TABLE)}
            if inspector.has_table(TABLE)
            else set()
        )
        return inspector.has_table(TABLE), {name for name in indexes if name}

    connection = await db_session.connection()
    at_head = await connection.run_sync(shape)
    assert at_head[0]
    assert migration().down_revision == "ef346a743863"
    for name in ("downgrade", "upgrade", "downgrade", "upgrade"):
        await step(db_session, name)
        has_table, indexes = await connection.run_sync(shape)
        assert has_table is (name == "upgrade")
        assert indexes == (at_head[1] if name == "upgrade" else set())
    assert {"uq_staff_invites_open_user", "ix_staff_invites_user_id"} <= at_head[1]
    agent, admin = await agent_and_admin(db_session)
    db_session.add(invite(agent, admin))
    await db_session.flush()


@pytest.mark.parametrize("name", ["upgrade", "downgrade"])
def test_the_migration_has_both_directions(name: str) -> None:
    assert callable(getattr(migration(), name))
