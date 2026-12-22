"""Schema of pro_profiles.fee_override_bps, one pro's platform fee set apart (#715)."""

import importlib.util
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Integer, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.pros.models import ProProfile
from app.modules.users.models import User, UserRole

MIGRATION = (
    Path(__file__).parents[1] / "alembic" / "versions" / "20261222_a8d4f27c9e13_pro_fee_override.py"
)
CHECK = "ck_pro_profiles_fee_override_bps_range"


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pro_fee_override", MIGRATION)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def override_column(connection: Connection) -> dict[str, Any] | None:
    columns = {column["name"]: column for column in inspect(connection).get_columns("pro_profiles")}
    column = columns.get("fee_override_bps")
    return None if column is None else dict(column)


def check_names(connection: Connection) -> set[str]:
    return {
        str(check["name"]) for check in inspect(connection).get_check_constraints("pro_profiles")
    }


async def new_user(session: AsyncSession) -> uuid.UUID:
    user = User(email=f"pro-{uuid.uuid4().hex[:8]}@x.com", password_hash="x", role=UserRole.PRO)
    session.add(user)
    await session.flush()
    return user.id


async def insert_profile(session: AsyncSession, user_id: uuid.UUID, bps: int | None) -> None:
    """In a savepoint, so a refused row leaves the test's transaction usable."""
    async with session.begin_nested():
        session.add(ProProfile(user_id=user_id, fee_override_bps=bps))
        await session.flush()


async def test_override_is_a_nullable_integer_with_no_default(db_session: AsyncSession) -> None:
    connection = await db_session.connection()

    column = await connection.run_sync(override_column)

    assert column is not None
    assert isinstance(column["type"], Integer)
    assert column["nullable"] is True
    assert column["default"] is None  # nothing fills it: the old API never writes it
    assert CHECK in await connection.run_sync(check_names)


async def test_a_profile_without_the_column_is_accepted_and_reads_null(
    db_session: AsyncSession,
) -> None:
    """As the old API inserts one during the deploy: the column is not named."""
    user_id = await new_user(db_session)
    profile = ProProfile(user_id=user_id)
    db_session.add(profile)
    await db_session.flush()

    stored = await db_session.scalar(
        select(ProProfile.fee_override_bps).where(ProProfile.id == profile.id)
    )

    assert stored is None


@pytest.mark.parametrize("bad", [-1, 10_001])
async def test_override_outside_the_bps_domain_is_refused(
    db_session: AsyncSession, bad: int
) -> None:
    user_id = await new_user(db_session)

    with pytest.raises(IntegrityError, match="fee_override_bps_range"):
        await insert_profile(db_session, user_id, bad)


@pytest.mark.parametrize("good", [None, 0, 500, 2500, 10_000])
async def test_override_inside_the_bps_domain_is_accepted(
    db_session: AsyncSession, good: int | None
) -> None:
    """NULL is none, 0 is a rate, 10000 is the whole amount: the CHECK is the bps domain, the
    policy limits (an agent's 500..1500, an admin's 0..2500) are the staff route's."""
    user_id = await new_user(db_session)
    profile = ProProfile(user_id=user_id, fee_override_bps=good)
    db_session.add(profile)
    await db_session.flush()

    stored = await db_session.scalar(
        select(ProProfile.fee_override_bps).where(ProProfile.id == profile.id)
    )

    assert stored == good


async def test_downgrade_drops_the_column_and_upgrade_restores_it(
    db_session: AsyncSession,
) -> None:
    # Run on the test session's transaction, which is rolled back: Postgres DDL is
    # transactional, so the shared test database keeps its head.
    module = migration()

    def after(step: str, connection: Connection) -> tuple[dict[str, Any] | None, set[str]]:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(module, step)()
        return override_column(connection), check_names(connection)

    connection = await db_session.connection()
    column, checks = await connection.run_sync(lambda c: after("downgrade", c))
    assert column is None
    assert CHECK not in checks
    column, checks = await connection.run_sync(lambda c: after("upgrade", c))
    assert column is not None
    assert column["nullable"] is True
    assert CHECK in checks
    # The CHECK is back: 10001 is refused again.
    user_id = await new_user(db_session)
    with pytest.raises(IntegrityError, match="fee_override_bps_range"):
        await insert_profile(db_session, user_id, 10_001)
