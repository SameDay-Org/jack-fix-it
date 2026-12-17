"""Schema of the profile photos' privacy-safe copies (#655): profile_photo_copies, its constraints
and indexes, and the migration round trip. Expand only: Railway migrates while the previous API
and worker still serve, so the upgrade adds this table and changes nothing that version knows
(users.photo_key and pro_profiles.photo_key, the originals, stay as they are)."""

import importlib.util
import uuid
from pathlib import Path
from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tests.job_world import build_world
from tests.test_schema_reviews import schema

API_DIR = Path(__file__).parents[1]
MIGRATION = API_DIR / "alembic" / "versions" / "20261204_eeaacc8b5d4e_profile_photo_copies.py"
TABLE = "profile_photo_copies"
NAMES = {
    "pk_profile_photo_copies",
    "fk_profile_photo_copies_owner_id_users",
    "ck_profile_photo_copies_media_safe_status",
    "uq_profile_photo_copies_file_key",
    "uq_profile_photo_copies_safe_key",
    "ix_profile_photo_copies_owner_id",
}


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("profile_photo_copies", MIGRATION)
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


async def test_the_table_has_its_named_constraints_and_indexes(db_session: AsyncSession) -> None:
    table = (await (await db_session.connection()).run_sync(schema))[TABLE]

    names = {
        table["primary_key"],
        *table["foreign_keys"],
        *(name for name, _ in table["checks"]),
        *(name for name, _ in table["uniques"]),
        *(name for name, _, _ in table["indexes"]),
    }
    assert names == NAMES
    # One copy per photo, and one row per copy.
    assert ("uq_profile_photo_copies_file_key", ("file_key",)) in table["uniques"]
    assert ("uq_profile_photo_copies_safe_key", ("safe_key",)) in table["uniques"]
    columns = {name: (type_, nullable) for name, type_, nullable, _ in table["columns"]}
    assert columns["file_key"] == ("VARCHAR(512)", False)
    assert columns["safe_key"] == ("VARCHAR(256)", True)
    assert columns["safe_status"] == ("VARCHAR(32)", False)
    assert columns["safe_content_type"] == ("VARCHAR(64)", True)


async def test_a_new_row_is_pending_and_a_status_outside_the_three_is_refused(
    db_session: AsyncSession,
) -> None:
    world = await build_world(db_session)
    insert = text(
        "INSERT INTO profile_photo_copies (owner_id, file_key) VALUES (:owner, :key) "
        "RETURNING safe_status"
    )
    status = await db_session.scalar(
        insert, {"owner": world.customer.id, "key": f"u/{uuid.uuid4()}/profile_photo/a.jpg"}
    )
    assert status == "pending"

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(
                text("UPDATE profile_photo_copies SET safe_status = 'copied'"),
            )


async def test_the_round_trip_touches_only_the_new_table(db_session: AsyncSession) -> None:
    connection = await db_session.connection()
    at_head = await connection.run_sync(schema)
    others = {name: shape for name, shape in at_head.items() if name != TABLE}

    assert migration().down_revision == "118f380c6946"
    for name in ("downgrade", "upgrade", "downgrade", "upgrade"):
        await step(db_session, name)
        now = await connection.run_sync(schema)
        # Every table the previous version knows is the same on both sides.
        assert {table: shape for table, shape in now.items() if table != TABLE} == others
        assert (TABLE in now) == (name == "upgrade")
    assert (await connection.run_sync(schema))[TABLE] == at_head[TABLE]
    total = await db_session.scalar(text("SELECT count(*) FROM profile_photo_copies"))
    assert total == 0
