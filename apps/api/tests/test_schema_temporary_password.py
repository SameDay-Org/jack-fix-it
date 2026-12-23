"""Schema of the temporary password (#856): users.must_change_password and
users.temp_password_expires_at, their CHECK, and the migration (existing accounts, the old
API's writes, the round trip) on the test session's rolled-back transaction."""

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.users.types import UserRole, UserStatus
from tests.audit_helpers import make_staff

MIGRATION = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "20261223_9f48f8ee71d3_users_temporary_password.py"
)
COLUMNS = ("must_change_password", "temp_password_expires_at")
CHECK = "ck_users_temp_password_together"
# What the API that does not know the columns writes: an account, then a new hash.
OLD_INSERT = "INSERT INTO users (email, password_hash, role, public_code) VALUES (:e, 'x', :r, :c)"
OLD_PASSWORD_WRITE = "UPDATE users SET password_hash = 'y' WHERE id = :id"


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("temporary_password_migration", MIGRATION)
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


async def columns(session: AsyncSession) -> dict[str, dict[str, object]]:
    def read(connection: Connection) -> dict[str, dict[str, object]]:
        return {
            column["name"]: {
                "type": str(column["type"]),
                "nullable": column["nullable"],
                "default": column["default"],
            }
            for column in inspect(connection).get_columns("users")
            if column["name"] in COLUMNS
        }

    return await (await session.connection()).run_sync(read)


async def checks(session: AsyncSession) -> set[str]:
    def read(connection: Connection) -> set[str]:
        return {str(c["name"]) for c in inspect(connection).get_check_constraints("users")}

    return await (await session.connection()).run_sync(read)


async def accounts(session: AsyncSession) -> list[tuple[str, bool, datetime | None]]:
    rows = await session.execute(
        text(
            "SELECT email, must_change_password, temp_password_expires_at FROM users ORDER BY email"
        )
    )
    return [(email, flag, expires) for email, flag, expires in rows]


async def refused(session: AsyncSession, statement: str, **values: object) -> str:
    """The message of the constraint that refuses the statement, run in a savepoint."""
    savepoint = await session.begin_nested()
    try:
        await session.execute(text(statement), values)
    except IntegrityError as error:
        await savepoint.rollback()
        return str(error.orig)
    await savepoint.rollback()
    return ""


async def existing_accounts(session: AsyncSession) -> dict[str, uuid.UUID]:
    """One account of each kind the migration must leave alone."""
    made = {}
    for name, role, status in (
        ("admin", UserRole.ADMIN, UserStatus.ACTIVE),
        ("agent", UserRole.AGENT, UserStatus.ACTIVE),
        ("off", UserRole.AGENT, UserStatus.SUSPENDED),
        ("customer", UserRole.CUSTOMER, UserStatus.ACTIVE),
        ("pro", UserRole.PRO, UserStatus.ACTIVE),
    ):
        made[name] = await make_staff(
            session, email=f"{name}.schema856@example.com", role=role, status=status
        )
    return made


async def test_the_two_columns_as_the_issue_asks(db_session: AsyncSession) -> None:
    assert await columns(db_session) == {
        "must_change_password": {"type": "BOOLEAN", "nullable": False, "default": "false"},
        "temp_password_expires_at": {"type": "TIMESTAMP", "nullable": True, "default": None},
    }
    timezone = await db_session.scalar(
        text(
            "SELECT data_type FROM information_schema.columns WHERE table_name = 'users' "
            "AND column_name = 'temp_password_expires_at'"
        )
    )
    assert timezone == "timestamp with time zone"
    assert CHECK in await checks(db_session)


async def test_a_temporary_password_always_has_its_expiry(db_session: AsyncSession) -> None:
    ids = await existing_accounts(db_session)
    soon = datetime.now(UTC) + timedelta(days=7)

    flag_alone = await refused(
        db_session, "UPDATE users SET must_change_password = true WHERE id = :id", id=ids["agent"]
    )
    expiry_alone = await refused(
        db_session,
        "UPDATE users SET temp_password_expires_at = :at WHERE id = :id",
        id=ids["agent"],
        at=soon,
    )
    both = await refused(
        db_session,
        "UPDATE users SET must_change_password = true, temp_password_expires_at = :at "
        "WHERE id = :id",
        id=ids["agent"],
        at=soon,
    )

    assert CHECK in flag_alone
    assert CHECK in expiry_alone
    assert both == ""


async def test_the_upgrade_leaves_every_existing_account_with_its_own_password(
    db_session: AsyncSession,
) -> None:
    await existing_accounts(db_session)
    await step(db_session, "downgrade")
    assert await columns(db_session) == {}
    assert CHECK not in await checks(db_session)

    await step(db_session, "upgrade")

    rows = await accounts(db_session)
    assert [email for email, _, _ in rows] == sorted(
        f"{name}.schema856@example.com" for name in ("admin", "agent", "off", "customer", "pro")
    )
    assert [(flag, expires) for _, flag, expires in rows] == [(False, None)] * 5
    assert set(await columns(db_session)) == set(COLUMNS)
    assert CHECK in await checks(db_session)


async def test_the_old_api_keeps_writing_after_the_upgrade(db_session: AsyncSession) -> None:
    """Expand-only: the API that does not know the columns inserts an account and replaces a
    password, and the new CHECK accepts both."""
    ids = await existing_accounts(db_session)

    inserted = await refused(
        db_session, OLD_INSERT, e="old.writer.856@example.com", r="agent", c="W0RKS856"
    )
    rewritten = await refused(db_session, OLD_PASSWORD_WRITE, id=ids["agent"])

    assert (inserted, rewritten) == ("", "")
    await db_session.execute(
        text(OLD_INSERT), {"e": "old.writer.856@example.com", "r": "agent", "c": "W0RKS856"}
    )
    assert ("old.writer.856@example.com", False, None) in await accounts(db_session)


async def test_the_downgrade_drops_the_state_and_keeps_every_account(
    db_session: AsyncSession,
) -> None:
    ids = await existing_accounts(db_session)
    await db_session.execute(
        text(
            "UPDATE users SET must_change_password = true, temp_password_expires_at = :at "
            "WHERE id = :id"
        ),
        {"id": ids["agent"], "at": datetime.now(UTC) + timedelta(days=7)},
    )
    before = (await db_session.execute(text("SELECT id, password_hash FROM users"))).all()

    await step(db_session, "downgrade")

    assert await columns(db_session) == {}
    assert CHECK not in await checks(db_session)
    after = (await db_session.execute(text("SELECT id, password_hash FROM users"))).all()
    assert sorted(after) == sorted(before)

    # And up again, as a deploy that was rolled back and redone: nobody is left temporary.
    await step(db_session, "upgrade")
    assert {(flag, expires) for _, flag, expires in await accounts(db_session)} == {(False, None)}
