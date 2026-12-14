"""Schema of pro_documents.doc_type with the criminal background check (Cesar, 2026-12-14): its
CHECK, the migration round trip, and expand only (every type the previous API writes, insurance
included, still goes in)."""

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

from tests.test_schema_pro_profile import make_pro

MIGRATION = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "20261214_43c2072b6e45_pro_documents_background_check.py"
)
CHECK = "ck_pro_documents_pro_document_type"
INSERT = text(
    "INSERT INTO pro_documents (pro_id, doc_type, file_key) VALUES (:pro_id, :doc_type, :key)"
)


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pro_documents_background_check", MIGRATION)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_of(connection: Connection) -> str:
    """The CHECK's definition as Postgres holds it."""
    definition = connection.execute(
        text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = :name"),
        {"name": CHECK},
    ).scalar_one()
    assert isinstance(definition, str)
    return definition


def run(module: ModuleType, step: str, connection: Connection) -> str:
    with Operations.context(MigrationContext.configure(connection)):
        getattr(module, step)()
    return check_of(connection)


async def insert(session: AsyncSession, pro_id: uuid.UUID, doc_type: str) -> None:
    key = f"u/{uuid.uuid4()}/pro_document/{uuid.uuid4().hex}.pdf"
    await session.execute(INSERT, {"pro_id": pro_id, "doc_type": doc_type, "key": key})


async def test_every_type_the_previous_api_writes_still_goes_in(db_session: AsyncSession) -> None:
    """Expand only: the previous API, serving during the pre-deploy step, writes id, license
    and insurance."""
    pro = await make_pro(db_session)

    for doc_type in ("id", "license", "insurance", "background_check"):
        await insert(db_session, pro.id, doc_type)

    stored = await db_session.scalars(
        text("SELECT doc_type FROM pro_documents WHERE pro_id = :pro_id ORDER BY doc_type"),
        {"pro_id": pro.id},
    )
    assert list(stored) == ["background_check", "id", "insurance", "license"]


async def test_the_check_still_refuses_an_unknown_type(db_session: AsyncSession) -> None:
    pro = await make_pro(db_session)

    with pytest.raises(IntegrityError, match=CHECK):
        async with db_session.begin_nested():
            await insert(db_session, pro.id, "passport")


async def test_downgrade_restores_the_previous_check_and_upgrade_this_one(
    db_session: AsyncSession,
) -> None:
    # On the test session's transaction, which is rolled back: Postgres DDL is transactional,
    # so the shared test database keeps its head.
    module = migration()
    connection = await db_session.connection()
    # Rolled back with the test: a background check left by another test would refuse the
    # downgrade (the next test proves it), which is not what this one is about.
    await db_session.execute(text("DELETE FROM pro_documents WHERE doc_type = 'background_check'"))

    assert module.down_revision == "ba778f3d9578"
    for step, accepted in (
        ("downgrade", False),
        ("upgrade", True),
        ("downgrade", False),
        ("upgrade", True),
    ):

        def migrated(sync: Connection, step: str = step) -> str:
            return run(module, step, sync)

        definition = await connection.run_sync(migrated)
        assert ("'background_check'" in definition) is accepted, (step, definition)
        assert all(f"'{t}'" in definition for t in ("id", "license", "insurance")), definition


async def test_downgrade_is_refused_while_a_background_check_is_stored(
    db_session: AsyncSession,
) -> None:
    """The previous schema cannot hold one, and dropping a pro's verification document behind
    staff's back is never the way down: nothing changes."""
    module = migration()
    pro = await make_pro(db_session)
    await insert(db_session, pro.id, "background_check")
    connection = await db_session.connection()
    before = await connection.run_sync(check_of)

    with pytest.raises(RuntimeError, match="background_check document rows exist"):
        await connection.run_sync(lambda c: run(module, "downgrade", c))

    assert await connection.run_sync(check_of) == before
    assert "'background_check'" in before
