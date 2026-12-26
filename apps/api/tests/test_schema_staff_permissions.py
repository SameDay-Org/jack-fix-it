"""Schema of the agent permissions (#723): staff_permissions, its constraints, and the migration
(the backfill of every existing agent, and the round trip) on the test session's rolled-back
transaction."""

import importlib.util
import uuid
from pathlib import Path
from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.staff.models import StaffPermission
from app.modules.staff.types import DEFAULT_AGENT_PERMISSIONS, Permission
from app.modules.users.types import UserRole, UserStatus
from tests.audit_helpers import make_staff

MIGRATION = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "20261223_c5e8a1b94d27_staff_permissions.py"
)
TABLE = "staff_permissions"


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("staff_permissions_migration", MIGRATION)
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


async def refused(session: AsyncSession, *rows: StaffPermission) -> str:
    """The message of the constraint that refuses the rows, each insert in a savepoint."""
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


async def agent(session: AsyncSession, name: str = "agent") -> uuid.UUID:
    return await make_staff(
        session,
        email=f"{name}.schema723@example.com",
        role=UserRole.AGENT,
        permissions=(),
    )


async def test_a_permission_is_held_once(db_session: AsyncSession) -> None:
    agent_id = await agent(db_session)

    message = await refused(
        db_session,
        StaffPermission(user_id=agent_id, permission=Permission.SUPPORT_CHAT),
        StaffPermission(user_id=agent_id, permission=Permission.SUPPORT_CHAT),
    )

    assert "uq_staff_permissions_user_id" in message


async def test_two_agents_can_hold_the_same_permission(db_session: AsyncSession) -> None:
    for name in ("one", "two"):
        agent_id = await agent(db_session, name)
        db_session.add(StaffPermission(user_id=agent_id, permission=Permission.SUPPORT_CHAT))

    await db_session.flush()


async def test_only_the_seven_permissions_are_stored(db_session: AsyncSession) -> None:
    agent_id = await agent(db_session)
    await db_session.execute(text("SELECT 1"))

    async def insert(value: str) -> str:
        savepoint = await db_session.begin_nested()
        try:
            await db_session.execute(
                text("INSERT INTO staff_permissions (user_id, permission) VALUES (:u, :p)"),
                {"u": agent_id, "p": value},
            )
        except IntegrityError as error:
            await savepoint.rollback()
            return str(error.orig)
        await savepoint.rollback()
        return ""

    assert "ck_staff_permissions_permission" in await insert("launch_rockets")
    assert "ck_staff_permissions_permission" in await insert("SUPPORT_CHAT")
    assert await insert("support_chat") == ""


async def test_a_permission_needs_its_accounts(db_session: AsyncSession) -> None:
    agent_id = await agent(db_session)

    unknown_user = await refused(
        db_session, StaffPermission(user_id=uuid.uuid4(), permission=Permission.SUPPORT_CHAT)
    )
    unknown_granter = await refused(
        db_session,
        StaffPermission(
            user_id=agent_id, permission=Permission.SUPPORT_CHAT, granted_by=uuid.uuid4()
        ),
    )

    assert "fk_staff_permissions_user_id_users" in unknown_user
    assert "fk_staff_permissions_granted_by_users" in unknown_granter


async def test_the_migrations_lists_are_the_apps(db_session: AsyncSession) -> None:
    """The migration carries its own copy of the enum and of the defaults (a migration never
    imports app code): they must not drift from the code's."""
    module = migration()

    assert sorted(module.PERMISSIONS) == sorted(p.value for p in Permission)
    assert sorted(module.DEFAULTS) == sorted(p.value for p in DEFAULT_AGENT_PERMISSIONS)
    assert module.down_revision == "a8d4f27c9e13"


async def held(session: AsyncSession) -> dict[uuid.UUID, set[str]]:
    rows = await session.execute(text("SELECT user_id, permission FROM staff_permissions"))
    found: dict[uuid.UUID, set[str]] = {}
    for user_id, permission in rows.all():
        found.setdefault(user_id, set()).add(permission)
    return found


async def test_the_migration_gives_every_existing_agent_the_defaults(
    db_session: AsyncSession,
) -> None:
    """The table is dropped, accounts of every kind are made, and the upgrade backfills: each
    agent (any status) gets the five defaults, nobody else gets a row."""
    await step(db_session, "downgrade")
    agents = {
        status: await make_staff(
            db_session,
            email=f"{status.value}.agent.schema723@example.com",
            role=UserRole.AGENT,
            status=status,
            permissions=(),
        )
        # A deleted account is anonymised and never an agent (#97): the other three are.
        for status in UserStatus
        if status is not UserStatus.DELETED
    }
    others = [
        await make_staff(db_session, email=f"{role.value}.other.schema723@example.com", role=role)
        for role in (UserRole.ADMIN, UserRole.CUSTOMER, UserRole.PRO)
    ]

    await step(db_session, "upgrade")

    found = await held(db_session)
    expected = {p.value for p in DEFAULT_AGENT_PERMISSIONS}
    assert {agent_id: found.get(agent_id) for agent_id in agents.values()} == {
        agent_id: expected for agent_id in agents.values()
    }
    assert not any(other in found for other in others)
    granted_by = await db_session.scalars(
        select(StaffPermission.granted_by).execution_options(populate_existing=True)
    )
    assert set(granted_by.all()) == {None}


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
    assert "ix_staff_permissions_user_id" in at_head[1]
    for name in ("downgrade", "upgrade", "downgrade", "upgrade"):
        await step(db_session, name)
        has_table, indexes = await connection.run_sync(shape)
        assert has_table is (name == "upgrade")
        assert indexes == (at_head[1] if name == "upgrade" else set())
    agent_id = await agent(db_session)
    db_session.add(StaffPermission(user_id=agent_id, permission=Permission.EDIT_PRO_FEE))
    await db_session.flush()


@pytest.mark.parametrize("name", ["upgrade", "downgrade"])
def test_the_migration_has_both_directions(name: str) -> None:
    assert callable(getattr(migration(), name))
