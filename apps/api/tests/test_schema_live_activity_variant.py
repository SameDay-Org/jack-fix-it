"""Schema of live_activity_tokens.app_variant (#597): the build that started each Live Activity,
its CHECK, and the migration round trip (expand only: a token kept without it still goes in)."""

import importlib.util
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.devices.models import Device, DevicePlatform
from app.modules.jobs.models import JobStatus
from tests.job_world import build_world, make_job

MIGRATION = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "20261204_ba778f3d9578_live_activity_app_variant.py"
)
TABLE = "live_activity_tokens"
INSERT = text(
    "INSERT INTO live_activity_tokens (job_id, device_id, token) "
    "VALUES (:job_id, :device_id, :token)"
)


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("live_activity_app_variant", MIGRATION)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def has_column(connection: Connection) -> bool:
    return "app_variant" in {column["name"] for column in inspect(connection).get_columns(TABLE)}


async def a_job_and_device(session: AsyncSession) -> dict[str, object]:
    world = await build_world(session)
    job = await make_job(session, world, JobStatus.ON_THE_WAY)
    device = Device(
        user_id=world.customer.id,
        expo_push_token=f"ExponentPushToken[variant-{uuid.uuid4().hex[:12]}]",
        platform=DevicePlatform.IOS,
        last_seen_at=datetime.now(UTC),
    )
    session.add(device)
    await session.flush()
    return {"job_id": job.id, "device_id": device.id, "token": "ab" * 32}


async def test_a_token_kept_without_its_build_goes_in_as_the_previous_api_keeps_it(
    db_session: AsyncSession,
) -> None:
    """Expand only: the previous API, serving during the pre-deploy step, inserts no build."""
    values = await a_job_and_device(db_session)

    await db_session.execute(INSERT, values)

    stored = await db_session.scalar(
        text("SELECT app_variant FROM live_activity_tokens WHERE job_id = :job_id"),
        {"job_id": values["job_id"]},
    )
    assert stored is None


async def test_the_check_refuses_an_unknown_build(db_session: AsyncSession) -> None:
    values = await a_job_and_device(db_session)

    with pytest.raises(IntegrityError, match="ck_live_activity_tokens_app_variant"):
        async with db_session.begin_nested():
            await db_session.execute(
                text(
                    "INSERT INTO live_activity_tokens (job_id, device_id, token, app_variant) "
                    "VALUES (:job_id, :device_id, :token, 'staging')"
                ),
                values,
            )


async def test_downgrade_drops_the_column_and_upgrade_restores_it(
    db_session: AsyncSession,
) -> None:
    # On the test session's transaction, which is rolled back: Postgres DDL is transactional,
    # so the shared test database keeps its head.
    module = migration()

    def after(step: str, connection: Connection) -> bool:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(module, step)()
        return has_column(connection)

    connection = await db_session.connection()
    assert module.down_revision == "eeaacc8b5d4e"
    assert await connection.run_sync(lambda c: after("downgrade", c)) is False
    assert await connection.run_sync(lambda c: after("upgrade", c)) is True
    assert await connection.run_sync(lambda c: after("downgrade", c)) is False
    assert await connection.run_sync(lambda c: after("upgrade", c)) is True
