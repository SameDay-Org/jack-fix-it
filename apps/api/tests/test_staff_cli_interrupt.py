"""Gatekeeper round 4 B3 (#58): Ctrl-C while a staff CLI rolls back a refused audit insert.

The refused INSERT's error chains PostgreSQL's DETAIL (the failing row: the reason, the
operator's choice of words, a Stripe id), which hide_parameters does not hide. Interrupted
there, the CLI used to die with Python's traceback of that chain. Each case runs the CLI's real
`main()` in a child process (tests/staff_cli_interrupt_child.py) on a fresh database with a
real SIGINT, and reads what the process printed.
"""

import asyncio
import io
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import pool, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from scripts import agent_permissions
from scripts.staff_operator import SettingsInvalidError, load_settings, run_to_exit
from tests.conftest import API_DIR, _create_database_if_missing
from tests.staff_cli_interrupt_child import ACCOUNT, REASON
from tests.test_resolve_payment_intent import INTENT
from tests.test_resolve_payment_intent import stored as stored_payment
from tests.test_resolve_payout_account import stored as stored_profile

CHILD_TIMEOUT_SECONDS = 120


async def _drop(url: URL) -> None:
    engine = create_async_engine(
        url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=pool.NullPool
    )
    try:
        async with engine.connect() as connection:
            name = connection.dialect.identifier_preparer.quote(str(url.database))
            await connection.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
    finally:
        await engine.dispose()


@pytest.fixture
def fresh_database(test_database_url: URL) -> URL:
    """<test database>_interrupt, recreated and migrated: the child commits fixed emails and
    a constraint refusing every audit insert."""
    url = test_database_url.set(database=f"{test_database_url.database}_interrupt")
    asyncio.run(_drop(url))
    asyncio.run(_create_database_if_missing(url))
    config = Config()
    config.set_main_option("script_location", str(API_DIR / "alembic"))
    config.attributes["database_url"] = url.render_as_string(hide_password=False)
    command.upgrade(config, "head")
    return url


async def _state(url: URL, domain: str, entity: uuid.UUID) -> tuple[list[str | None], int]:
    engine = create_async_engine(url, poolclass=pool.NullPool)
    try:
        async with async_sessionmaker(engine, class_=AsyncSession)() as session:
            stored = stored_payment if domain == "payment" else stored_profile
            now = await stored(session, entity)
            audits = await session.scalar(text("SELECT count(*) FROM audit_log"))
            return [None if v is None else str(v) for v in now], int(audits or 0)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("point", ["rollback", "prompt"])
@pytest.mark.parametrize(
    ("domain", "entity", "stripe_id"),
    [("payment", "payment", INTENT), ("payout", "pro profile", ACCOUNT)],
)
def test_ctrl_c_prints_the_safe_line_only_and_exits_130(
    fresh_database: URL, tmp_path: Path, domain: str, entity: str, stripe_id: str, point: str
) -> None:
    """At the rollback of a refused audit insert, and at the prompt left unanswered (its
    thread must not hold the process: asyncio.to_thread's did, for good)."""
    ids_path = tmp_path / "ids.json"
    env = {
        **os.environ,
        "STAFF_CLI_INTERRUPT_DATABASE_URL": fresh_database.render_as_string(hide_password=False),
        "PYTHONIOENCODING": "utf-8",
    }
    result = subprocess.run(  # noqa: S603 - fixed arguments, test fixture
        [sys.executable, "-m", "tests.staff_cli_interrupt_child", domain, point, str(ids_path)],
        cwd=API_DIR,
        stdin=subprocess.DEVNULL,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=CHILD_TIMEOUT_SECONDS,
        check=False,
    )
    output = result.stdout + result.stderr

    assert result.returncode == 130, output[-2000:]
    for leaked in (REASON, "person-sigint@", stripe_id, "Failing row", "INSERT", "Traceback"):
        assert leaked not in output
    lines = result.stdout.splitlines()
    assert lines[-1] == (
        "Interrupted: the run stopped before it finished. The change and its audit row are "
        f"saved together or not at all: check the {entity} before running this again."
    )
    logs = [json.loads(line) for line in lines if line.startswith("{")]
    assert [log.get("entity") for log in logs if log["message"] == "staff_script_interrupted"] == [
        entity
    ]
    assert all("exception" not in log for log in logs)

    ids = json.loads(ids_path.read_text(encoding="utf-8"))
    assert asyncio.run(_state(fresh_database, domain, uuid.UUID(ids["entity"]))) == (
        ids["before"],
        0,
    )


def test_the_boundary_keeps_exit_codes_and_argparse_exits() -> None:
    async def done() -> int:
        return 0

    async def bad_flags() -> int:
        raise SystemExit(2)

    out = io.StringIO()
    assert run_to_exit(done, entity="payment", out=out) == 0
    with pytest.raises(SystemExit) as exited:
        run_to_exit(bad_flags, entity="payment", out=out)
    assert exited.value.code == 2
    assert out.getvalue() == ""


def test_any_other_base_exception_prints_its_class_only() -> None:
    async def cancelled() -> int:
        try:
            raise RuntimeError(REASON)
        except RuntimeError as error:
            raise asyncio.CancelledError(REASON) from error

    out = io.StringIO()
    assert run_to_exit(cancelled, entity="payment", out=out) == 1
    assert out.getvalue() == (
        "Error: the run failed (error_class=CancelledError). The change and its audit row are "
        "saved together or not at all: check the payment before running this again.\n"
    )


# ---- #724: a command that only reads left nothing to check -----------------------------------


@pytest.mark.parametrize(
    ("command", "told"),
    [
        ("check", "It only reads: nothing changed."),
        (
            "grant",
            "The change and its audit row are saved together or not at all: check the agent "
            "before running this again.",
        ),
    ],
)
@pytest.mark.parametrize("ends", [KeyboardInterrupt, RuntimeError])
def test_a_run_that_did_not_finish_says_whether_anything_could_have_changed(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ends: type[BaseException],
    command: str,
    told: str,
) -> None:
    async def stopped(_argv: list[str]) -> int:
        raise ends(REASON)

    monkeypatch.setattr(agent_permissions, "_main", stopped)
    monkeypatch.setattr(sys, "argv", ["agent_permissions", command])

    with pytest.raises(SystemExit) as ended:
        agent_permissions.main()

    interrupted = ends is KeyboardInterrupt
    assert ended.value.code == (130 if interrupted else 1)
    assert capsys.readouterr().out == (
        f"Interrupted: the run stopped before it finished. {told}\n"
        if interrupted
        else f"Error: the run failed (error_class=RuntimeError). {told}\n"
    )


# ---- #824: settings that do not load are not "a run that failed" ----------------------------


def test_settings_that_do_not_load_say_so_and_nothing_ran() -> None:
    async def refused() -> int:
        raise SettingsInvalidError(("app_env", "database_url"))

    out = io.StringIO()
    assert run_to_exit(refused, entity="payment", out=out) == 1
    printed = out.getvalue()
    assert "the settings did not load, so nothing ran" in printed
    assert "no database or Stripe call was made and nothing changed" in printed
    assert "APP_ENV first (on Railway it must be staging or production)" in printed
    assert "Invalid: app_env, database_url." in printed
    # Not the message of a run that may have changed something.
    assert "check the payment before running this again" not in printed
    assert "error_class" not in printed


def test_load_settings_names_the_invalid_settings_and_never_a_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://test:test@localhost:5432/test")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("APP_ENV", "not-secret-looking-but-invalid")
    get_settings.cache_clear()
    try:
        with pytest.raises(SettingsInvalidError) as refused:
            load_settings()
    finally:
        get_settings.cache_clear()

    assert refused.value.fields == ("app_env",)
    assert "not-secret-looking" not in str(refused.value)
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__


REPAIR_SCRIPTS = [
    "scripts.agent_permissions",
    "scripts.resolve_dispute_refund",
    "scripts.resolve_payment_intent",
    "scripts.resolve_payout_account",
    "scripts.resolve_tip_intent",
]


@pytest.mark.parametrize("module", REPAIR_SCRIPTS)
def test_a_repair_script_on_railway_without_a_deployed_app_env_says_what_is_wrong(
    module: str, tmp_path: Path
) -> None:
    """The real script, in an empty directory, on a Railway process with APP_ENV=development:
    it stops before any database or Stripe call, and says so (not 'check the payment')."""
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("RAILWAY_")
        and name not in ("APP_ENV", "ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY")
    }
    environment.update(
        {
            "PYTHONPATH": str(API_DIR),
            "DATABASE_URL": "postgresql://test:test@127.0.0.1:1/test",
            "REDIS_URL": "redis://127.0.0.1:1/0",
            "RAILWAY_ENVIRONMENT_NAME": "production",
            "APP_ENV": "development",
        }
    )

    done = subprocess.run(  # noqa: S603 - our own interpreter and a fixed module name
        [sys.executable, "-m", module],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    output = done.stdout + done.stderr
    assert done.returncode == 1, output[-2000:]
    assert "the settings did not load, so nothing ran" in output
    assert "APP_ENV first" in output
    assert "before running this again" not in output
    assert "error_class=ValidationError" not in output
    assert "Traceback" not in output
