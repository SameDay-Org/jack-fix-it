"""The temporary password at sign-in and the change of password (#856): POST /v1/auth/login
of an account whose password an admin typed, and POST /v1/auth/password/change. What such an
account may reach meanwhile is in tests/test_password_change_gate.py."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Connection, delete, event, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.modules.audit.models import AuditLog
from app.modules.audit.service import AuditService
from app.modules.auth import security
from app.modules.auth.models import RefreshToken
from app.modules.staff.models import StaffPermission
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import (
    PasswordState,
    UserAccount,
    UserCredentials,
    UserRole,
    UserStatus,
    password_state,
)
from app.observability import JsonFormatter
from app.rate_limit import get_rate_limiter
from tests.audit_helpers import audit_rows, make_staff
from tests.conftest import Committed, InMemoryRateLimiter, make_settings
from tests.job_world import headers_for

LOGIN: Final = "/v1/auth/login"
CHANGE: Final = "/v1/auth/password/change"
ME: Final = "/v1/auth/me"
REFRESH: Final = "/v1/auth/refresh"
STAFF_ME: Final = "/v1/admin/me"  # any route a signed-in agent may call
EMAIL: Final = "maria.change.856@example.com"
OTHER_EMAIL: Final = "bruno.change.856@example.com"
# Fixture values only.
TEMPORARY: Final = "temporary phrase one 856"
NEXT_TEMPORARY: Final = "temporary phrase two 856"
OWN: Final = "the agent chose this 856"
WRONG: Final = "not the password at all"
# Valid in JSON text, with no UTF-8 form: the first half of an emoji's code. The tests of the
# admin's two routes send a second half.
LONE_SURROGATE: Final = chr(0xD800)
MIN_LENGTH: Final = 12  # not the default (10): the rule is the setting's
MAX_LENGTH: Final = 128
PER_ACCOUNT: Final = 3  # not the default (5)
PER_ADDRESS: Final = 4  # not the default (10)
WINDOW: Final = 60
NOW: Final = 1_000.0
OTHER_IP: Final = "203.0.113.7"
INVALID_CREDENTIALS: Final = {
    "error": {"code": "invalid_credentials", "message": "The email or password is incorrect."}
}
VALIDATION_ERROR: Final = {
    "error": {"code": "validation_error", "message": "The request is invalid."}
}
# A new password outside the length rule: the same code and message, and the limit it broke.
TOO_SHORT: Final = {
    "error": {
        "code": "validation_error",
        "message": "The request is invalid.",
        "min_length": MIN_LENGTH,
    }
}
TOO_LONG: Final = {
    "error": {
        "code": "validation_error",
        "message": "The request is invalid.",
        "max_length": MAX_LENGTH,
    }
}
# The minimum of the settings when none is given, and one that is neither it nor MIN_LENGTH.
DEFAULT_MIN_LENGTH: Final = 10
ANOTHER_MIN_LENGTH: Final = 17
SAME_PASSWORD: Final = {
    "error": {
        "code": "same_password",
        "message": "The new password must be different from the current one.",
    }
}
REQUIRED: Final = {
    "error": {
        "code": "password_change_required",
        "message": "Choose your own password to continue.",
    }
}


def settings_with(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "password_min_length": MIN_LENGTH,
        # Wide, so only the tests about the limits meet one.
        "auth_rate_limit_requests": 100,
        "login_rate_limit_per_email": 100,
        "auth_rate_limit_window_seconds": WINDOW,
    }
    values.update(overrides)
    return make_settings(**values)


@pytest.fixture
def settings() -> Settings:
    return settings_with()


@pytest.fixture
def clock(app: FastAPI) -> list[float]:
    """The rate limiter's time, fixed so no test straddles two windows unless it moves it."""
    now = [NOW]
    limiter = InMemoryRateLimiter(clock=lambda: now[0])
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    return now


async def make_account(
    session: AsyncSession,
    *,
    email: str = EMAIL,
    password: str = TEMPORARY,
    role: UserRole = UserRole.AGENT,
    status: UserStatus = UserStatus.ACTIVE,
    temporary_for: timedelta | None = timedelta(days=7),
) -> uuid.UUID:
    """A committed account whose password is `password`: a temporary one that runs out in
    `temporary_for` (already, when negative), or with None its holder's own."""
    user = User(
        email=email,
        password_hash=security.hash_password(password),
        role=role,
        status=status,
        must_change_password=temporary_for is not None,
        temp_password_expires_at=(
            None if temporary_for is None else datetime.now(UTC) + temporary_for
        ),
    )
    session.add(user)
    await session.commit()
    return user.id


async def login(
    client: httpx.AsyncClient, email: str = EMAIL, password: str = TEMPORARY
) -> httpx.Response:
    return await client.post(LOGIN, json={"email": email, "password": password})


async def signed_in(
    client: httpx.AsyncClient, email: str = EMAIL, password: str = TEMPORARY
) -> dict[str, Any]:
    response = await login(client, email, password)
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def bearer(session: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {session['access_token']}"}


async def change(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    current: object = TEMPORARY,
    new: object = OWN,
    **extra: Any,
) -> httpx.Response:
    values = {"current_password": current, "new_password": new, **extra}
    return await client.post(
        CHANGE,
        # Serialized here: httpx refuses lone surrogates, a raw client does not.
        content=json.dumps({key: value for key, value in values.items() if value is not ...}),
        headers={**headers, "Content-Type": "application/json"},
    )


async def account(session: AsyncSession, user_id: uuid.UUID) -> User:
    user = await session.scalar(
        select(User).where(User.id == user_id).execution_options(populate_existing=True)
    )
    assert user is not None
    return user


async def refresh_tokens(session: AsyncSession, user_id: uuid.UUID) -> list[RefreshToken]:
    statement = (
        select(RefreshToken)
        .where(RefreshToken.user_id == user_id)
        .order_by(RefreshToken.created_at, RefreshToken.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(statement)).all())


async def expire(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(
        update(User)
        .where(User.id == user_id)
        .values(temp_password_expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    await session.commit()


def logged(caplog: pytest.LogCaptureFixture) -> str:
    formatter = JsonFormatter()
    return "\n".join(formatter.format(record) for record in caplog.records)


def stripped(response: httpx.Response) -> tuple[int, bytes, dict[str, str]]:
    """Everything a caller sees of the response, less the request's own id."""
    headers = {name: value for name, value in response.headers.items() if name != "x-request-id"}
    return response.status_code, response.content, headers


@contextmanager
def statements(session: AsyncSession) -> Iterator[list[str]]:
    """The SQL the session's connection runs meanwhile, in order: the requests' own, without
    the savepoints the rolled-back test session (db_session) opens around it."""
    seen: list[str] = []
    savepoints = ("SAVEPOINT", "RELEASE SAVEPOINT", "ROLLBACK TO SAVEPOINT")

    def record(
        connection: Connection,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        if not statement.startswith(savepoints):
            seen.append(statement)

    bound = session.sync_session.get_bind()
    assert isinstance(bound, Connection)
    event.listen(bound, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(bound, "before_cursor_execute", record)


@pytest.fixture
def verifies(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every Argon2 verify made meanwhile (the hash it was made against)."""
    made: list[str] = []
    original = security.verify_password

    def counted(password_hash: str, password: str) -> bool:
        made.append(password_hash)
        return original(password_hash, password)

    monkeypatch.setattr(security, "verify_password", counted)
    return made


# --- the one reading of the two columns ---------------------------------------------------------


def test_password_state_reads_the_flag_and_the_expiry() -> None:
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)

    def state(flag: bool, expires_at: datetime | None) -> PasswordState:
        user = UserAccount(
            id=uuid.uuid4(),
            email="a@example.com",
            role=UserRole.AGENT,
            status=UserStatus.ACTIVE,
            locale="en",
            public_code="A2B3C4D5",
            created_at=now,
            must_change_password=flag,
            temp_password_expires_at=expires_at,
        )
        return password_state(user, now)

    moment = timedelta(microseconds=1)
    assert state(False, None) is PasswordState.OWN
    assert state(True, now + timedelta(days=7)) is PasswordState.TEMPORARY
    assert state(True, now + moment) is PasswordState.TEMPORARY
    # It runs out AT its time, not after it.
    assert state(True, now) is PasswordState.TEMPORARY_EXPIRED
    assert state(True, now - moment) is PasswordState.TEMPORARY_EXPIRED
    # A temporary password with no expiry (the database refuses one) never works for ever.
    assert state(True, None) is PasswordState.TEMPORARY_EXPIRED
    # The flag decides: a stray expiry does not make an own password temporary.
    assert state(False, now - moment) is PasswordState.OWN


# --- sign-in ------------------------------------------------------------------------------------


async def test_a_right_temporary_password_signs_in_and_says_it_must_be_changed(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    await make_account(db_session)
    await make_account(db_session, email=OTHER_EMAIL, password=OWN, temporary_for=None)

    temporary = await signed_in(db_client)
    own = await signed_in(db_client, OTHER_EMAIL, OWN)

    assert temporary["user"]["password_change_required"] is True
    assert own["user"]["password_change_required"] is False
    # GET /v1/auth/me says the same, on every call.
    assert (await db_client.get(ME, headers=bearer(temporary))).json()[
        "password_change_required"
    ] is True
    assert (await db_client.get(ME, headers=bearer(own))).json()[
        "password_change_required"
    ] is False


async def test_everyone_else_is_told_false(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    registered = await db_client.post(
        "/v1/auth/register",
        json={"email": "new.customer.856@example.com", "password": OWN, "role": "customer"},
    )
    assert registered.status_code == 201, registered.text
    session = registered.json()

    refreshed = await db_client.post(REFRESH, json={"refresh_token": session["refresh_token"]})

    assert session["user"]["password_change_required"] is False
    assert refreshed.json()["user"]["password_change_required"] is False


async def test_an_expired_temporary_password_is_a_wrong_password(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    user_id = await make_account(db_session, temporary_for=timedelta(seconds=-1))

    right = await login(db_client, EMAIL, TEMPORARY)
    wrong = await login(db_client, EMAIL, WRONG)
    unknown = await login(db_client, "nobody.856@example.com", TEMPORARY)

    assert right.status_code == 401
    assert right.json() == INVALID_CREDENTIALS
    # Nothing a caller sees tells the three apart.
    assert stripped(right) == stripped(wrong) == stripped(unknown)
    assert await refresh_tokens(db_session, user_id) == []


async def test_an_expired_temporary_password_costs_what_a_wrong_one_costs(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    verifies: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The same work: one read of the account, one Argon2 verify against its hash, no lock
    and no write, whether the password was wrong or right and out of time."""
    caplog.set_level(logging.INFO)
    await make_account(db_session, temporary_for=timedelta(seconds=-1))
    await make_account(db_session, email=OTHER_EMAIL, temporary_for=timedelta(days=7))

    with statements(db_session) as for_wrong:
        wrong = await login(db_client, EMAIL, WRONG)
    wrong_verifies = verifies.copy()
    verifies.clear()
    with statements(db_session) as for_expired:
        expired = await login(db_client, EMAIL, TEMPORARY)
    expired_verifies = verifies.copy()
    verifies.clear()
    with statements(db_session) as for_live:
        live = await login(db_client, OTHER_EMAIL, TEMPORARY)

    assert (wrong.status_code, expired.status_code, live.status_code) == (401, 401, 200)
    assert for_expired == for_wrong
    assert len(for_wrong) == 1
    assert "FOR " not in for_wrong[0]
    assert expired_verifies == wrong_verifies
    assert len(wrong_verifies) == 1
    # The control: a password that signs in does lock the row and write a session.
    assert any("FOR NO KEY UPDATE" in statement for statement in for_live)
    assert any(statement.startswith("INSERT INTO refresh_tokens") for statement in for_live)
    reasons = [
        getattr(record, "reason", None)
        for record in caplog.records
        if record.message == "auth_login_failed"
    ]
    assert reasons == ["bad_password", "temporary_password_expired"]


async def test_an_expired_one_does_not_tell_that_the_account_is_suspended(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    await make_account(db_session, status=UserStatus.SUSPENDED, temporary_for=timedelta(seconds=-1))
    await make_account(
        db_session, email=OTHER_EMAIL, status=UserStatus.SUSPENDED, temporary_for=timedelta(days=1)
    )

    expired = await login(db_client, EMAIL, TEMPORARY)
    live = await login(db_client, OTHER_EMAIL, TEMPORARY)

    assert (expired.status_code, expired.json()) == (401, INVALID_CREDENTIALS)
    # The control: a password that still works is told, as for any suspended account.
    assert live.status_code == 403
    assert live.json()["error"]["code"] == "account_suspended"


async def test_a_rehash_at_sign_in_keeps_the_password_temporary(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await make_account(db_session)
    before = await account(db_session, user_id)
    stored = (before.password_hash, before.temp_password_expires_at)
    monkeypatch.setattr(security, "password_needs_rehash", lambda _: True)

    session = await signed_in(db_client)

    after = await account(db_session, user_id)
    assert after.password_hash != stored[0]
    assert security.verify_password(after.password_hash, TEMPORARY)
    assert (after.must_change_password, after.temp_password_expires_at) == (True, stored[1])
    assert session["user"]["password_change_required"] is True


# --- the change ---------------------------------------------------------------------------------


async def test_choosing_a_password_ends_the_temporary_state_and_every_session(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    user_id = await make_account(db_session)
    first = await signed_in(db_client)
    other_device = await signed_in(db_client)
    assert (await db_client.get(STAFF_ME, headers=bearer(first))).json() == REQUIRED

    response = await change(db_client, bearer(first))

    assert response.status_code == 200, response.text
    fresh = response.json()
    assert set(fresh) == {"user", "access_token", "refresh_token", "token_type", "expires_in"}
    assert fresh["user"]["id"] == str(user_id)
    assert fresh["user"]["password_change_required"] is False
    assert fresh["access_token"] not in (first["access_token"], other_device["access_token"])
    assert fresh["refresh_token"] not in (first["refresh_token"], other_device["refresh_token"])
    user = await account(db_session, user_id)
    assert (user.must_change_password, user.temp_password_expires_at) == (False, None)
    assert user.password_hash.startswith("$argon2id$")
    assert security.verify_password(user.password_hash, OWN)
    assert not security.verify_password(user.password_hash, TEMPORARY)
    # Every session that existed ended, this one included; only the new one is live (which
    # of the three it is, the requests below say: the rows share their transaction's time).
    tokens = await refresh_tokens(db_session, user_id)
    assert sorted(token.revoked_at is None for token in tokens) == [False, False, True]
    for old in (first, other_device):
        stopped = await db_client.get(ME, headers=bearer(old))
        assert stopped.status_code == 401
        assert stopped.json()["error"]["code"] == "invalid_token"
        spent = await db_client.post(REFRESH, json={"refresh_token": old["refresh_token"]})
        assert spent.status_code == 401
    # The new session reaches what the temporary one could not, and refreshes.
    assert (await db_client.get(ME, headers=bearer(fresh))).json()[
        "password_change_required"
    ] is False
    assert (await db_client.get(STAFF_ME, headers=bearer(fresh))).status_code == 200
    rotated = await db_client.post(REFRESH, json={"refresh_token": fresh["refresh_token"]})
    assert rotated.status_code == 200
    assert rotated.json()["user"]["password_change_required"] is False
    # The temporary password is gone; the chosen one signs in.
    assert (await login(db_client, EMAIL, TEMPORARY)).status_code == 401
    assert (await signed_in(db_client, EMAIL, OWN))["user"]["password_change_required"] is False
    [audit] = await audit_rows(db_session)
    assert (audit.actor_user_id, audit.action, audit.entity_type, audit.entity_id) == (
        user_id,
        "user.change_password",
        "user",
        user_id,
    )
    assert audit.before == {"role": "agent", "password_state": "temporary"}
    assert audit.after == {"password_state": "own"}
    assert audit.reason is None


@pytest.mark.parametrize("role", list(UserRole))
async def test_any_account_changes_its_own_password(
    db_client: httpx.AsyncClient, db_session: AsyncSession, role: UserRole
) -> None:
    user_id = await make_account(db_session, password=TEMPORARY, role=role, temporary_for=None)
    session = await signed_in(db_client)

    response = await change(db_client, bearer(session))

    assert response.status_code == 200, response.text
    assert response.json()["user"]["password_change_required"] is False
    user = await account(db_session, user_id)
    assert security.verify_password(user.password_hash, OWN)
    assert (user.must_change_password, user.temp_password_expires_at) == (False, None)
    assert (await db_client.get(ME, headers=bearer(session))).status_code == 401
    assert (await db_client.get(ME, headers=bearer(response.json()))).status_code == 200
    [audit] = await audit_rows(db_session)
    assert (audit.actor_user_id, audit.action) == (user_id, "user.change_password")
    assert audit.before == {"role": role.value, "password_state": "own"}


async def nothing_changed(
    client: httpx.AsyncClient, session: AsyncSession, user_id: uuid.UUID, signed: dict[str, Any]
) -> None:
    """The account as make_account left it, its session alive, nothing audited."""
    await session.rollback()
    user = await account(session, user_id)
    assert security.verify_password(user.password_hash, TEMPORARY)
    assert user.must_change_password is True
    assert user.temp_password_expires_at is not None
    assert [token.revoked_at for token in await refresh_tokens(session, user_id)] == [None]
    still = await client.get(ME, headers=bearer(signed))
    assert still.status_code == 200
    assert still.json()["password_change_required"] is True
    assert await audit_rows(session) == []


async def test_a_wrong_current_password_changes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    user_id = await make_account(db_session)
    session = await signed_in(db_client)
    wrong_login = await login(db_client, EMAIL, WRONG)

    response = await change(db_client, bearer(session), current=WRONG)

    assert response.status_code == 401
    assert response.json() == INVALID_CREDENTIALS
    # The login's own refusal, to the byte.
    assert stripped(response)[:2] == stripped(wrong_login)[:2]
    await nothing_changed(db_client, db_session, user_id, session)


async def test_an_expired_temporary_password_cannot_be_changed_either(
    db_client: httpx.AsyncClient, db_session: AsyncSession, verifies: list[str]
) -> None:
    """A session opened in time does not outlive the password's seven days: the admin sets
    another. The refusal is the wrong password's, and costs the same."""
    user_id = await make_account(db_session)
    session = await signed_in(db_client)
    await expire(db_session, user_id)
    verifies.clear()

    with statements(db_session) as for_wrong:
        wrong = await change(db_client, bearer(session), current=WRONG)
    wrong_verifies = verifies.copy()
    verifies.clear()
    with statements(db_session) as for_expired:
        expired = await change(db_client, bearer(session), current=TEMPORARY)

    assert (expired.status_code, expired.json()) == (401, INVALID_CREDENTIALS)
    assert stripped(expired) == stripped(wrong)
    assert for_expired == for_wrong
    assert verifies == wrong_verifies
    assert len(verifies) == 1
    user = await account(db_session, user_id)
    assert security.verify_password(user.password_hash, TEMPORARY)
    assert user.must_change_password is True
    # The session itself is not ended by the expiry: it still reaches GET /me, and only that.
    me = await db_client.get(ME, headers=bearer(session))
    assert (me.status_code, me.json()["password_change_required"]) == (200, True)
    assert (await db_client.get(STAFF_ME, headers=bearer(session))).json() == REQUIRED
    assert await audit_rows(db_session) == []


async def test_the_new_password_must_differ_from_the_current_one(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    user_id = await make_account(db_session)
    session = await signed_in(db_client)

    response = await change(db_client, bearer(session), current=TEMPORARY, new=TEMPORARY)

    assert response.status_code == 422
    assert response.json() == SAME_PASSWORD
    await nothing_changed(db_client, db_session, user_id, session)


async def test_the_same_password_is_told_only_to_who_knows_it(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """A guess sent as both fields is a wrong password, never "the same": the answer does not
    confirm a guess."""
    user_id = await make_account(db_session)
    session = await signed_in(db_client)

    response = await change(db_client, bearer(session), current=WRONG, new=WRONG)

    assert (response.status_code, response.json()) == (401, INVALID_CREDENTIALS)
    await nothing_changed(db_client, db_session, user_id, session)


@pytest.mark.parametrize(
    ("current", "new", "extra"),
    [
        (TEMPORARY, ..., {}),
        (TEMPORARY, None, {}),
        (TEMPORARY, 123456789012, {}),
        (..., OWN, {}),
        ("", OWN, {}),
        (None, OWN, {}),
        ("c" * (MAX_LENGTH + 1), OWN, {}),
        (TEMPORARY, OWN, {"must_change_password": True}),
        (TEMPORARY, OWN, {"user_id": str(uuid.uuid4())}),
        # Another invalid member is the refusal's reason, whatever the new password's
        # length: the body then tells no limit.
        (TEMPORARY, "n" * (MIN_LENGTH - 1), {"must_change_password": True}),
        (TEMPORARY, "n" * (MAX_LENGTH + 1), {"must_change_password": True}),
        ("c" * (MAX_LENGTH + 1), "n" * (MIN_LENGTH - 1), {}),
        # So is text with no UTF-8 form, which the hasher cannot encode (#882).
        (TEMPORARY + LONE_SURROGATE, OWN, {}),
        (TEMPORARY, OWN + LONE_SURROGATE, {}),
        (TEMPORARY, LONE_SURROGATE, {}),
        (TEMPORARY, LONE_SURROGATE * (MAX_LENGTH + 1), {}),
    ],
    ids=[
        "no_new",
        "null_new",
        "number",
        "no_current",
        "empty_current",
        "null_current",
        "long_current",
        "flag",
        "another_user",
        "flag_and_short",
        "flag_and_long",
        "long_current_and_short",
        "surrogate_in_current",
        "surrogate",
        "surrogate_and_short",
        "surrogate_and_long",
    ],
)
async def test_an_invalid_body_changes_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    verifies: list[str],
    current: object,
    new: object,
    extra: dict[str, Any],
) -> None:
    user_id = await make_account(db_session)
    session = await signed_in(db_client)
    verifies.clear()

    response = await change(db_client, bearer(session), current=current, new=new, **extra)

    assert response.status_code == 422, response.text
    # The plain body: only a new password's length adds a member to it (below).
    assert response.json() == VALIDATION_ERROR
    assert verifies == []  # refused before the password was looked at
    await nothing_changed(db_client, db_session, user_id, session)


@pytest.mark.parametrize(
    ("new", "expected"),
    [
        ("n" * (MIN_LENGTH - 1), TOO_SHORT),
        ("", TOO_SHORT),
        ("n" * (MAX_LENGTH + 1), TOO_LONG),
    ],
    ids=["short", "empty", "long"],
)
async def test_a_new_password_outside_the_length_rule_is_told_the_limit(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    verifies: list[str],
    new: str,
    expected: dict[str, Any],
) -> None:
    """The 422 an app already reads (the same code, the same message) with the limit
    beside them: `min_length` under the minimum, `max_length` over the maximum, one and
    never both. Nothing was looked at or changed."""
    user_id = await make_account(db_session)
    session = await signed_in(db_client)
    verifies.clear()

    response = await change(db_client, bearer(session), new=new)

    assert (response.status_code, response.json()) == (422, expected)
    assert verifies == []
    await nothing_changed(db_client, db_session, user_id, session)


@pytest.mark.parametrize(
    "settings",
    [
        settings_with(password_min_length=DEFAULT_MIN_LENGTH),
        settings_with(password_min_length=ANOTHER_MIN_LENGTH),
    ],
    ids=["default", "another"],
)
async def test_the_minimum_it_tells_is_the_one_of_the_settings(
    db_client: httpx.AsyncClient, db_session: AsyncSession, settings: Settings
) -> None:
    minimum = settings.password_min_length
    assert minimum != MIN_LENGTH
    assert Settings.model_fields["password_min_length"].default == DEFAULT_MIN_LENGTH
    await make_account(db_session)
    session = await signed_in(db_client)

    short = await change(db_client, bearer(session), new="n" * (minimum - 1))
    enough = await change(db_client, bearer(session), new="n" * minimum)

    assert short.status_code == 422
    assert short.json() == {
        "error": {
            "code": "validation_error",
            "message": "The request is invalid.",
            "min_length": minimum,
        }
    }
    assert enough.status_code == 200, enough.text


async def test_an_emoji_in_a_new_password_is_text_like_any_other(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """Only half of its code is refused (#882). JSON sends the whole as two escapes, each of
    them a surrogate."""
    await make_account(db_session)
    session = await signed_in(db_client)
    chosen = f"{OWN} \N{GRINNING FACE} ñ"
    assert "\\ud83d\\ude00" in json.dumps(chosen)

    response = await change(db_client, bearer(session), new=chosen)

    assert response.status_code == 200, response.text
    await signed_in(db_client, password=chosen)


async def test_registration_keeps_the_body_it_had(db_client: httpx.AsyncClient) -> None:
    """The limit is told on the routes of #856 only: a short password at registration is
    answered with the code and the message alone, as the apps in use read it. (The
    emailed reset and the invite have the same check in their own files.)"""
    response = await db_client.post(
        "/v1/auth/register",
        json={
            "email": "short.856@example.com",
            "password": "s" * (MIN_LENGTH - 1),
            "role": "customer",
        },
    )

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)


@pytest.mark.parametrize("length", [MIN_LENGTH, MAX_LENGTH])
async def test_the_new_password_passes_the_registration_rule(
    db_client: httpx.AsyncClient, db_session: AsyncSession, length: int
) -> None:
    user_id = await make_account(db_session)
    session = await signed_in(db_client)
    chosen = "n" * length

    response = await change(db_client, bearer(session), new=chosen)

    assert response.status_code == 200, response.text
    assert security.verify_password((await account(db_session, user_id)).password_hash, chosen)


async def test_it_needs_a_session(db_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    user_id = await make_account(db_session)
    session = await signed_in(db_client)

    anonymous = await change(db_client, {})
    garbage = await change(db_client, {"Authorization": "Bearer not-a-token"})

    for response in (anonymous, garbage):
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_token"
    await nothing_changed(db_client, db_session, user_id, session)


async def test_it_changes_the_callers_password_and_nobody_elses(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    await make_account(db_session)
    other_id = await make_account(db_session, email=OTHER_EMAIL, password=NEXT_TEMPORARY)
    other = await signed_in(db_client, OTHER_EMAIL, NEXT_TEMPORARY)
    session = await signed_in(db_client)

    # The other account's password as the current one: it is not the caller's.
    crossed = await change(db_client, bearer(session), current=NEXT_TEMPORARY)
    response = await change(db_client, bearer(session))

    assert (crossed.status_code, crossed.json()) == (401, INVALID_CREDENTIALS)
    assert response.status_code == 200
    untouched = await account(db_session, other_id)
    assert security.verify_password(untouched.password_hash, NEXT_TEMPORARY)
    assert untouched.must_change_password is True
    assert (await db_client.get(ME, headers=bearer(other))).status_code == 200


@pytest.mark.parametrize("landed", ["reset", "suspended", "deleted"])
async def test_a_change_that_lost_to_another_writer_writes_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    landed: str,
) -> None:
    """Between the check of the current password and the row's lock, an admin set a new
    temporary password, or the account was suspended or removed: the change reads the row
    again under the lock and is refused as a wrong password."""
    user_id = await make_account(db_session)
    session = await signed_in(db_client)
    admins_hash = security.hash_password(NEXT_TEMPORARY)
    original = UserService.get_for_status_change

    async def after_the_other_writer(
        self: UserService, locked_id: uuid.UUID
    ) -> UserCredentials | None:
        if landed == "reset":
            values: dict[str, object] = {"password_hash": admins_hash}
        elif landed == "suspended":
            values = {"status": UserStatus.SUSPENDED}
        else:
            values = {"status": UserStatus.DELETED, "deleted_at": datetime.now(UTC)}
        await db_session.execute(update(User).where(User.id == locked_id).values(**values))
        return await original(self, locked_id)

    monkeypatch.setattr(UserService, "get_for_status_change", after_the_other_writer)

    response = await change(db_client, bearer(session))

    assert (response.status_code, response.json()) == (401, INVALID_CREDENTIALS)
    user = await account(db_session, user_id)
    assert not security.verify_password(user.password_hash, OWN)
    assert user.password_hash == (admins_hash if landed == "reset" else user.password_hash)
    assert user.must_change_password is True
    assert user.temp_password_expires_at is not None
    assert await audit_rows(db_session) == []
    assert [token.revoked_at for token in await refresh_tokens(db_session, user_id)] == [None]


# --- the limits ---------------------------------------------------------------------------------


@pytest.mark.parametrize("settings", [settings_with(login_rate_limit_per_email=PER_ACCOUNT)])
async def test_tries_are_limited_per_account(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    clock: list[float],
    verifies: list[str],
) -> None:
    user_id = await make_account(db_session)
    await make_account(db_session, email=OTHER_EMAIL, password=NEXT_TEMPORARY)
    session = await signed_in(db_client)
    other = await signed_in(db_client, OTHER_EMAIL, NEXT_TEMPORARY)
    verifies.clear()

    guesses = [
        await change(db_client, bearer(session), current=f"{WRONG} {n}") for n in range(PER_ACCOUNT)
    ]
    # The limit holds whatever address the next try comes from, and for the right password.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False, client=(OTHER_IP, 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as elsewhere:
        limited = await change(elsewhere, bearer(session))
    # Another account, from the first address, is not held back by it.
    neighbour = await change(db_client, bearer(other), current=NEXT_TEMPORARY)

    assert [guess.status_code for guess in guesses] == [401] * PER_ACCOUNT
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert limited.headers["retry-after"] == str(WINDOW - int(NOW) % WINDOW)
    assert len(verifies) == PER_ACCOUNT + 1  # the limited try never reached the password
    assert neighbour.status_code == 200
    user = await account(db_session, user_id)
    assert security.verify_password(user.password_hash, TEMPORARY)
    # The next window: the right password changes it.
    clock[0] = NOW + WINDOW
    assert (await change(db_client, bearer(session))).status_code == 200


@pytest.mark.parametrize("settings", [settings_with(auth_rate_limit_requests=PER_ADDRESS)])
async def test_tries_are_limited_per_address(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    clock: list[float],
    verifies: list[str],
) -> None:
    """One address trying many accounts' sessions: the per-address count stops it, before
    the token is even read."""
    sessions = []
    for n in range(PER_ADDRESS + 1):
        email = f"account{n}.change.856@example.com"
        await make_account(db_session, email=email)
        # Each signed in from an address of its own: the login has its own per-address limit.
        address = (f"198.51.100.{n + 1}", 1)
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False, client=address)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            sessions.append(await signed_in(client, email))
    verifies.clear()

    guesses = [await change(db_client, bearer(session), current=WRONG) for session in sessions[:-1]]
    limited = await change(db_client, bearer(sessions[-1]))
    anonymous = await change(db_client, {})

    assert [guess.status_code for guess in guesses] == [401] * PER_ADDRESS
    assert (limited.status_code, limited.json()["error"]["code"]) == (429, "rate_limited")
    assert anonymous.status_code == 429  # counted before any token is looked at
    assert len(verifies) == PER_ADDRESS
    # Another address is not held back.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False, client=(OTHER_IP, 99))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as elsewhere:
        assert (await change(elsewhere, bearer(sessions[-1]))).status_code == 200


# --- secrets ------------------------------------------------------------------------------------


async def test_no_password_reaches_a_log_a_response_or_the_audit_log(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    user_id = await make_account(db_session)
    temporary_hash = (await account(db_session, user_id)).password_hash
    session = await signed_in(db_client)
    short = "s" * (MIN_LENGTH - 1)

    responses = [
        await login(db_client, EMAIL, WRONG),
        await change(db_client, bearer(session), current=WRONG),
        await change(db_client, bearer(session), new=short),
        await change(db_client, bearer(session), new=TEMPORARY),
        await change(db_client, bearer(session)),
    ]
    fresh = responses[-1].json()
    responses.append(await db_client.get(ME, headers=bearer(fresh)))
    responses.append(await login(db_client, EMAIL, OWN))

    assert [r.status_code for r in responses] == [401, 401, 422, 422, 200, 200, 200]
    own_hash = (await account(db_session, user_id)).password_hash
    secrets_ = (TEMPORARY, OWN, WRONG, short, temporary_hash, own_hash)
    log = logged(caplog)
    for event_name in ("auth_password_change_refused", "auth_password_changed"):
        assert event_name in log
    for secret in secrets_:
        assert secret not in log
        for response in responses:
            assert secret not in response.text
    for response in responses:
        assert "password_hash" not in response.text
        assert "$argon2" not in response.text
    assert "$argon2" not in log
    audit = " ".join(
        str(value)
        for record in (await db_session.execute(text("SELECT * FROM audit_log"))).mappings()
        for value in record.values()
    )
    assert "user.change_password" in audit
    for secret in secrets_:
        assert secret not in audit
    # The typed passwords are in no row at all; the old hash was replaced.
    users = " ".join(
        str(value)
        for record in (await db_session.execute(text("SELECT * FROM users"))).mappings()
        for value in record.values()
    )
    for secret in (TEMPORARY, OWN, WRONG, short, temporary_hash):
        assert secret not in users


# --- real concurrency (committed sessions) -----------------------------------------------------

RACE_EMAILS: Final = "%.856.concurrent@example.com"


@pytest.fixture
async def committed_admin(
    committed: Committed, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, str]]:
    """An admin with real commits, and the audit writes recorded, not written (audit_log is
    append-only: a committed row could never be deleted). The rows are deleted afterwards."""

    async def recorded(self: AuditService, *args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(AuditService, "record", recorded)
    monkeypatch.setattr(AuditService, "record_party_action", recorded)
    async with committed.sessions() as session:
        admin_id = await make_staff(session, email=committed.email)
    try:
        yield headers_for(admin_id, UserRole.ADMIN)
    finally:
        async with committed.sessions() as session:
            agents = select(User.id).where(User.email.like(RACE_EMAILS))
            await session.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(agents)))
            await session.execute(
                delete(StaffPermission).where(StaffPermission.user_id.in_(agents))
            )
            await session.execute(delete(User).where(User.id.in_(agents)))
            await session.execute(delete(AuditLog).where(AuditLog.actor_user_id == admin_id))
            await session.execute(delete(User).where(User.id == admin_id))
            await session.commit()


@pytest.mark.parametrize("round_", range(3))
async def test_a_change_racing_an_admins_new_temporary_password_never_wins_over_it(
    committed: Committed, committed_admin: dict[str, str], round_: int
) -> None:
    """Whichever commits first, the admin's password is the one left, to be changed, and no
    session of the agent survives it. Neither request fails on a lock."""
    email = f"race{round_}.856.concurrent@example.com"
    created = await committed.client.post(
        "/v1/admin/agents/temporary",
        json={
            "first_name": "Race",
            "last_name": "Agent",
            "email": email,
            "locale": "en",
            "temporary_password": TEMPORARY,
        },
        headers=committed_admin,
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]
    session = await signed_in(committed.client, email)

    changed, reset = await asyncio.gather(
        change(committed.client, bearer(session)),
        committed.client.put(
            f"/v1/admin/agents/{agent_id}/temporary-password",
            json={"temporary_password": NEXT_TEMPORARY},
            headers=committed_admin,
        ),
    )

    assert reset.status_code == 204, reset.text
    assert changed.status_code in (200, 401), changed.text
    async with committed.sessions() as check:
        user = await account(check, uuid.UUID(agent_id))
        assert security.verify_password(user.password_hash, NEXT_TEMPORARY)
        assert user.must_change_password is True
        assert user.temp_password_expires_at is not None
        live = await check.scalar(
            select(func.count())
            .select_from(RefreshToken)
            .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        )
        assert live == 0
    # Neither the session that asked for the change nor the one the change may have opened
    # reaches anything; the admin's password signs in, to be changed.
    for token in (session, changed.json() if changed.status_code == 200 else session):
        assert (await committed.client.get(ME, headers=bearer(token))).status_code == 401
    again = await signed_in(committed.client, email, NEXT_TEMPORARY)
    assert again["user"]["password_change_required"] is True


async def test_two_changes_at_once_leave_one_password_and_one_session(
    committed: Committed, committed_admin: dict[str, str]
) -> None:
    email = "double.856.concurrent@example.com"
    async with committed.sessions() as setup:
        user_id = await make_account(setup, email=email)
    first = await signed_in(committed.client, email)
    second = await signed_in(committed.client, email)
    choices = ("the first device chose 856", "the second device chose 856")

    responses = await asyncio.gather(
        change(committed.client, bearer(first), new=choices[0]),
        change(committed.client, bearer(second), new=choices[1]),
    )

    # The one that locked the row second finds the hash changed (or its session ended).
    assert sorted(response.status_code for response in responses) == [200, 401]
    winner = next(i for i, response in enumerate(responses) if response.status_code == 200)
    async with committed.sessions() as check:
        user = await account(check, user_id)
        assert security.verify_password(user.password_hash, choices[winner])
        assert (user.must_change_password, user.temp_password_expires_at) == (False, None)
        live = await check.scalar(
            select(func.count())
            .select_from(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        )
        assert live == 1
    assert (
        await committed.client.get(ME, headers=bearer(responses[winner].json()))
    ).status_code == 200
