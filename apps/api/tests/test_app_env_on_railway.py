"""A Railway deployment must name its environment (#812).

An absent APP_ENV is `development`, which skips every "required in staging and production" check.
These tests set real environment variables (monkeypatch) and build `Settings` from them, and run
the real entrypoints (the api's app factory, the worker's startup, alembic, the scripts) in a
subprocess with a Railway variable and no APP_ENV: each must refuse to start with the one message.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings

# Spelled out here, not read from the code: removing a marker from the code must fail a test.
RAILWAY_VARIABLES = (
    "RAILWAY_ENVIRONMENT_NAME",
    "RAILWAY_ENVIRONMENT_ID",
    "RAILWAY_PROJECT_ID",
    "RAILWAY_SERVICE_ID",
    "RAILWAY_DEPLOYMENT_ID",
)
REFUSED = "APP_ENV must be set on a Railway deployment"
API_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing of the developer's or CI's environment leaks in: only what a test sets."""
    for name in ("APP_ENV", "CLIENT_IP_HEADER", "FORWARDED_ALLOW_IPS", *RAILWAY_VARIABLES):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://test:test@localhost:5432/test")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")


def settings_from_env() -> Settings:
    return Settings(_env_file=None)  # the fields come from the environment


@pytest.mark.parametrize("variable", RAILWAY_VARIABLES)
def test_an_absent_app_env_on_railway_is_refused(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "set-by-railway")

    with pytest.raises(ValidationError, match=REFUSED):
        settings_from_env()


def test_the_refusal_says_what_to_set_and_prints_no_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "secret-looking-environment-name")

    with pytest.raises(ValidationError) as refused:
        settings_from_env()

    assert "staging or production" in str(refused.value)
    assert "secret-looking-environment-name" not in str(refused.value)


@pytest.mark.parametrize("app_env", ["development", "test"])
@pytest.mark.parametrize("variable", RAILWAY_VARIABLES)
def test_a_value_that_is_set_is_unchanged_on_railway(
    monkeypatch: pytest.MonkeyPatch, variable: str, app_env: str
) -> None:
    monkeypatch.setenv(variable, "set-by-railway")
    monkeypatch.setenv("APP_ENV", app_env)

    assert settings_from_env().app_env == app_env


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_staging_and_production_on_railway_are_not_refused_for_a_missing_app_env(
    monkeypatch: pytest.MonkeyPatch, app_env: str
) -> None:
    """They may be refused for another reason (their required secrets are not set here), never
    for this one."""
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", app_env)
    monkeypatch.setenv("APP_ENV", app_env)

    with pytest.raises(ValidationError) as refused:
        settings_from_env()

    assert REFUSED not in str(refused.value)


def test_a_misspelled_app_env_on_railway_is_still_its_own_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "production")
    monkeypatch.setenv("APP_ENV", "prodution")

    with pytest.raises(ValidationError, match="app_env"):
        settings_from_env()


def test_an_absent_app_env_without_railway_is_development() -> None:
    """A developer's machine and CI: no Railway variable, no APP_ENV."""
    assert settings_from_env().app_env == "development"


@pytest.mark.parametrize("blank", ["", "   "])
def test_an_empty_railway_variable_is_not_railway(
    monkeypatch: pytest.MonkeyPatch, blank: str
) -> None:
    for variable in RAILWAY_VARIABLES:
        monkeypatch.setenv(variable, blank)

    assert settings_from_env().app_env == "development"


def test_an_app_env_from_the_env_file_counts_as_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only an ABSENT value is refused: where it comes from does not matter."""
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "production")
    env_file = tmp_path / ".env"
    env_file.write_text("APP_ENV=test\n", encoding="utf-8")

    assert Settings(_env_file=env_file).app_env == "test"


# --- The real entrypoints ----------------------------------------------------------------------


def run_python(*args: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """A fresh interpreter in an EMPTY directory (no .env of the checkout is read) with a Railway
    variable and no APP_ENV."""
    environment = {
        name: value
        for name, value in os.environ.items()
        if name != "APP_ENV" and name not in RAILWAY_VARIABLES
    }
    environment.update(
        {
            "PYTHONPATH": str(API_DIR),
            "DATABASE_URL": "postgresql://test:test@127.0.0.1:1/test",
            "REDIS_URL": "redis://127.0.0.1:1/0",
            "RAILWAY_ENVIRONMENT_NAME": "production",
        }
    )
    return subprocess.run(  # noqa: S603 - our own interpreter and fixed arguments
        [sys.executable, *args],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


ENTRYPOINTS = {
    "the api's app factory": ["-c", "from app.main import create_app; create_app()"],
    "the worker's startup": [
        "-c",
        "import asyncio; from app.worker import startup; asyncio.run(startup({}))",
    ],
    "alembic": ["-m", "alembic", "-c", str(API_DIR / "alembic.ini"), "current"],
    "a seed script": ["-m", "scripts.seed_categories"],
    "the staff script": ["-m", "scripts.create_staff_user", "--help"],
}


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS)
def test_every_entrypoint_refuses_to_start_without_app_env_on_railway(
    entrypoint: str, tmp_path: Path
) -> None:
    done = run_python(*ENTRYPOINTS[entrypoint], tmp_path=tmp_path)

    assert done.returncode != 0
    assert REFUSED in done.stderr + done.stdout


def test_an_entrypoint_with_app_env_gets_past_the_check(tmp_path: Path) -> None:
    """The same interpreter and variables plus APP_ENV=development: the app factory builds."""
    environment_check = run_python(
        "-c",
        "import os; os.environ['APP_ENV'] = 'development'; "
        "from app.main import create_app; create_app(); print('built')",
        tmp_path=tmp_path,
    )

    assert environment_check.returncode == 0, environment_check.stderr
    assert "built" in environment_check.stdout
