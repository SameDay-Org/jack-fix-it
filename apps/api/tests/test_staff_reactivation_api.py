"""Reactivating an agent takes a new temporary password (#885): POST
/v1/admin/agents/{id}/reactivate. Whoever knew the password the account had is not let in
again: it is replaced, and typed again it is refused. The rest of a status change is in
tests/test_staff_deactivation_api.py, the emailed reset after one in
tests/test_password_reset_api.py, and whose rows it asks for in
tests/test_staff_temporary_password_locks.py."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.modules.audit.service import AuditService
from app.modules.audit.types import OperatorNotAdminError
from app.modules.auth import security
from app.modules.auth.models import RefreshToken
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import UserCredentials, UserRole, UserStatus
from app.observability import JsonFormatter
from tests.audit_helpers import audit_rows, make_staff
from tests.conftest import LOCK_WAIT_DEADLINE_SECONDS, Committed, backend_pid, make_settings
from tests.job_world import headers_for
from tests.test_devices_api import wait_until_blocking
from tests.test_password_change_api import (
    INVALID_CREDENTIALS,
    REQUIRED,
    SAME_PASSWORD,
    make_account,
)
from tests.test_staff_deactivation_api import (
    PANEL_ROUTE,
    REASON,
    bearer,
    deactivate,
    reactivate,
)
from tests.test_staff_invites_api import ALL_ROWS, EMAIL, PATH, admin, logged, login
from tests.test_staff_temporary_password_api import (
    FORBIDDEN,
    LONE_SURROGATE,
    MAX_LENGTH,
    MIN_LENGTH,
    NOT_FOUND,
    TOO_LONG,
    TOO_SHORT,
    VALIDATION_ERROR,
    account,
    admin_id,
    choose_own,
    refresh_tokens,
    signed_in,
    team,
    verifies,
)

# Fixture values only: the password the account had, and what the admin types to turn it on.
OLD: Final = "the password from before 885"
NEW: Final = "temporary phrase new 885"
OTHER_NEW: Final = "temporary phrase other 885"
ALREADY_ACTIVE: Final = {
    "error": {
        "code": "agent_already_active",
        "message": "This agent's account is already active.",
    }
}
SUSPENDED: Final = {"error": {"code": "account_suspended", "message": "This account is suspended."}}
# How the password the account had was made: the agent's own, or an admin's (#856).
KINDS: Final = {
    "own": None,
    "temporary": timedelta(days=3),
    "temporary_expired": timedelta(seconds=-1),
}


@pytest.fixture
def settings() -> Settings:
    # Not the default minimum (10): the limit the refusal tells is the setting's.
    return make_settings(
        password_min_length=MIN_LENGTH,
        auth_rate_limit_requests=100,
        login_rate_limit_per_email=100,
    )


async def suspended_agent(session: AsyncSession, kind: str = "own") -> uuid.UUID:
    """An agent who was turned off, with OLD as their password. By hand, in the database: they
    still have a session, for a reactivation to end and a refused one to leave alone."""
    agent_id = await make_account(
        session,
        email=EMAIL,
        password=OLD,
        status=UserStatus.SUSPENDED,
        temporary_for=KINDS[kind],
    )
    await live_session(session, agent_id)
    return agent_id


@dataclass(frozen=True)
class Stored:
    """Everything of an account that a refused reactivation must leave as it was."""

    status: UserStatus
    password_hash: str
    must_change_password: bool
    temp_password_expires_at: datetime | None
    live_sessions: int
    audited: int


async def stored(session: AsyncSession, user_id: uuid.UUID) -> Stored:
    user = await account(session, user_id)
    tokens = await refresh_tokens(session, user_id)
    return Stored(
        status=user.status,
        password_hash=user.password_hash,
        must_change_password=user.must_change_password,
        temp_password_expires_at=user.temp_password_expires_at,
        live_sessions=sum(token.revoked_at is None for token in tokens),
        audited=len(await audit_rows(session)),
    )


async def live_session(session: AsyncSession, user_id: uuid.UUID) -> str:
    """A session of the account that nobody ended; its refresh token."""
    token = security.new_refresh_token()
    session.add(
        RefreshToken(
            user_id=user_id,
            family_id=uuid.uuid4(),
            token_hash=security.hash_refresh_token(token),
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    await session.commit()
    return token


# --- the password from before -------------------------------------------------------------------


async def test_the_password_from_before_never_signs_in_again(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    headers = await admin(db_session)
    agent_id = await make_account(db_session, email=EMAIL, password=OLD, temporary_for=None)
    await signed_in(db_client, EMAIL, OLD)
    assert (await deactivate(db_client, headers, agent_id)).status_code == 200
    before = datetime.now(UTC)

    response = await reactivate(
        db_client, headers, agent_id, temporary_password=NEW, reason=f"  {REASON}  "
    )

    after = datetime.now(UTC)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    member = response.json()
    assert (member["id"], member["status"], member["password_state"]) == (
        str(agent_id),
        "active",
        "temporary",
    )
    assert member == (await team(db_client, headers))[EMAIL]
    refused = await login(db_client, EMAIL, OLD)
    assert (refused.status_code, refused.json()) == (401, INVALID_CREDENTIALS)
    # The new one signs in, and all it opens is the choice of the agent's own.
    session = await signed_in(db_client, EMAIL, NEW)
    assert session["user"]["password_change_required"] is True
    held = await db_client.get(PANEL_ROUTE, headers=bearer(session))
    assert (held.status_code, held.json()) == (403, REQUIRED)
    agent = await account(db_session, agent_id)
    assert agent.must_change_password is True
    assert agent.temp_password_expires_at is not None
    assert before + timedelta(days=7) <= agent.temp_password_expires_at <= after + timedelta(days=7)
    # The deactivation's, and one for all of this. By action: in a test the two share created_at.
    rows = {row.action: row for row in await audit_rows(db_session)}
    assert len(await audit_rows(db_session)) == len(rows) == 2
    row = rows["staff.reactivate"]
    assert (row.actor_user_id, row.entity_type, row.entity_id, row.reason) == (
        await admin_id(db_session),
        "user",
        agent_id,
        REASON,
    )
    assert row.before == {"status": "suspended", "password_state": "own", "open_invite_id": None}
    assert row.after == {
        "status": "active",
        "password_state": "temporary",
        "password_expires_at": agent.temp_password_expires_at.isoformat(),
        "removed_invites": 0,
    }
    own = await choose_own(db_client, session, NEW)
    assert (await db_client.get(PANEL_ROUTE, headers=bearer(own))).status_code == 200


@pytest.mark.parametrize("kind", list(KINDS))
async def test_the_password_the_account_has_is_refused_typed_again(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    kind: str,
) -> None:
    """An admin who hands out the same first password each time would bring it back: whoever
    knew it signs in, chooses a password and has the account."""
    caplog.set_level(logging.INFO)
    headers = await admin(db_session)
    agent_id = await suspended_agent(db_session, kind)
    before = await stored(db_session, agent_id)

    response = await reactivate(db_client, headers, agent_id, temporary_password=OLD)
    await db_session.rollback()

    assert (response.status_code, response.json()) == (422, SAME_PASSWORD)
    assert await stored(db_session, agent_id) == before
    # It told the admin what the password is: who asked, and about whom, is in the log.
    [line] = [r for r in caplog.records if r.message == "staff_reactivation_refused"]
    told = json.loads(JsonFormatter().format(line))
    assert (told["user_id"], told["admin_id"], told["reason"]) == (
        str(agent_id),
        str(await admin_id(db_session)),
        "same_password",
    )
    # Nothing was used up: another one turns the account on.
    again = await reactivate(db_client, headers, agent_id, temporary_password=NEW)
    assert again.status_code == 200, again.text
    assert (await login(db_client, EMAIL, OLD)).status_code == 401
    assert (await login(db_client, EMAIL, NEW)).status_code == 200


@pytest.mark.parametrize(
    ("sent", "expected"),
    [
        ({"temporary_password": ...}, VALIDATION_ERROR),
        ({"temporary_password": ..., "reason": REASON}, VALIDATION_ERROR),
        ({"temporary_password": None}, VALIDATION_ERROR),
        ({"temporary_password": 123456789012}, VALIDATION_ERROR),
        # Only the password's length adds a member to the body: the limit it broke.
        ({"temporary_password": "x" * (MIN_LENGTH - 1)}, TOO_SHORT),
        ({"temporary_password": ""}, TOO_SHORT),
        ({"temporary_password": "x" * (MAX_LENGTH + 1)}, TOO_LONG),
        ({"temporary_password": NEW + LONE_SURROGATE}, VALIDATION_ERROR),
        ({"temporary_password": NEW, "status": "active"}, VALIDATION_ERROR),
        ({"temporary_password": NEW, "must_change_password": False}, VALIDATION_ERROR),
        ({"temporary_password": NEW, "reason": ""}, VALIDATION_ERROR),
        ({"temporary_password": NEW, "reason": "x" * 501}, VALIDATION_ERROR),
    ],
    ids=[
        "empty",
        "only_a_reason",
        "null",
        "number",
        "short",
        "blank",
        "long",
        "surrogate",
        "status",
        "flag",
        "empty_reason",
        "long_reason",
    ],
)
async def test_without_a_new_password_nothing_changes(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sent: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    headers = await admin(db_session)
    agent_id = await suspended_agent(db_session)
    before = await stored(db_session, agent_id)

    response = await reactivate(db_client, headers, agent_id, **sent)
    await db_session.rollback()

    assert (response.status_code, response.json()) == (422, expected)
    assert await stored(db_session, agent_id) == before


async def test_no_body_at_all_changes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """What a client of before #885 sends: it was enough then."""
    headers = await admin(db_session)
    agent_id = await suspended_agent(db_session)
    before = await stored(db_session, agent_id)

    response = await db_client.post(f"{PATH}/{agent_id}/reactivate", headers=headers)
    await db_session.rollback()

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
    assert await stored(db_session, agent_id) == before
    still = await login(db_client, EMAIL, OLD)
    assert (still.status_code, still.json()) == (403, SUSPENDED)


@pytest.mark.parametrize("length", [MIN_LENGTH, MAX_LENGTH])
async def test_a_password_at_either_limit_is_taken(
    db_client: httpx.AsyncClient, db_session: AsyncSession, length: int
) -> None:
    headers = await admin(db_session)
    agent_id = await suspended_agent(db_session)
    typed = "p" * length

    response = await reactivate(db_client, headers, agent_id, temporary_password=typed)

    assert response.status_code == 200, response.text
    assert verifies((await account(db_session, agent_id)).password_hash, typed)


async def test_a_session_the_account_still_had_ends(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """A deactivation ends them all. An account turned off by hand, in the database, kept its
    own; and a token of before #161 names no session that could be ended: the change of
    password holds it."""
    headers = await admin(db_session)
    agent_id = await suspended_agent(db_session)
    refresh_token = await live_session(db_session, agent_id)
    assert (await stored(db_session, agent_id)).live_sessions == 2

    response = await reactivate(db_client, headers, agent_id, temporary_password=NEW)

    assert response.status_code == 200, response.text
    assert (await stored(db_session, agent_id)).live_sessions == 0
    refreshed = await db_client.post("/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert refreshed.status_code == 401
    nameless = headers_for(agent_id, UserRole.AGENT)
    held = await db_client.get(PANEL_ROUTE, headers=nameless)
    assert (held.status_code, held.json()) == (403, REQUIRED)


# --- whose password is looked at -----------------------------------------------------------------


@pytest.mark.parametrize("typed", [NEW, OLD], ids=["another", "their_own"])
async def test_an_active_agent_keeps_their_password_and_the_answer_tells_nothing_of_it(
    db_client: httpx.AsyncClient, db_session: AsyncSession, typed: str
) -> None:
    headers = await admin(db_session)
    agent_id = await make_account(db_session, email=EMAIL, password=OLD, temporary_for=None)
    session = await signed_in(db_client, EMAIL, OLD)
    before = await stored(db_session, agent_id)
    assert before.live_sessions == 1

    response = await reactivate(db_client, headers, agent_id, temporary_password=typed)
    await db_session.rollback()

    # The same answer for their own password as for any other.
    assert (response.status_code, response.json()) == (409, ALREADY_ACTIVE)
    assert await stored(db_session, agent_id) == before
    assert (await db_client.get(PANEL_ROUTE, headers=bearer(session))).status_code == 200


@pytest.mark.parametrize("typed", [NEW, OLD], ids=["another", "their_own"])
@pytest.mark.parametrize("target", ["customer", "pro", "other_admin", "deleted_agent"])
async def test_whoever_is_not_an_agent_is_not_found_and_the_answer_tells_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, target: str, typed: str
) -> None:
    headers = await admin(db_session)
    role = {
        "customer": UserRole.CUSTOMER,
        "pro": UserRole.PRO,
        "other_admin": UserRole.ADMIN,
        "deleted_agent": UserRole.AGENT,
    }[target]
    user = User(
        email=f"{target}.885@example.com",
        password_hash=security.hash_password(OLD),
        role=role,
        status=UserStatus.DELETED if target == "deleted_agent" else UserStatus.SUSPENDED,
        deleted_at=datetime.now(UTC) if target == "deleted_agent" else None,
    )
    db_session.add(user)
    await db_session.commit()
    user_id = user.id
    await live_session(db_session, user_id)
    before = await stored(db_session, user_id)

    response = await reactivate(db_client, headers, user_id, temporary_password=typed)
    await db_session.rollback()

    assert (response.status_code, response.json()) == (404, NOT_FOUND)
    assert await stored(db_session, user_id) == before


@pytest.mark.parametrize(
    ("how", "typed"),
    [("active_admin_false", NEW), ("active_admin_false", OLD), ("record_refuses", NEW)],
)
async def test_an_admin_demoted_meanwhile_reactivates_nobody_and_is_told_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    typed: str,
) -> None:
    headers = await admin(db_session)
    agent_id = await suspended_agent(db_session)
    before = await stored(db_session, agent_id)
    if how == "active_admin_false":

        async def demoted(self: AuditService, user_id: uuid.UUID) -> bool:
            return False

        monkeypatch.setattr(AuditService, "active_admin", demoted)
    else:

        async def refuses(self: AuditService, *args: object, **kwargs: object) -> None:
            raise OperatorNotAdminError

        monkeypatch.setattr(AuditService, "record", refuses)

    response = await reactivate(db_client, headers, agent_id, temporary_password=typed)
    await db_session.rollback()

    assert (response.status_code, response.json()) == (403, FORBIDDEN)
    assert await stored(db_session, agent_id) == before


async def test_the_new_password_is_hashed_before_a_row_is_held_and_the_old_one_compared_after(
    db_client: httpx.AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Argon2 is slow on purpose, and the admin's own row is held from the admin check on: only the
    # comparison, which needs the agent's row as it stands, runs with them held.
    headers = await admin(db_session)
    agent_id = await suspended_agent(db_session)
    steps: list[str] = []
    hash_password, verify_password = security.hash_password, security.verify_password
    active_admin, agents_row = AuditService.active_admin, UserService.get_for_status_change

    def hashing(password: str) -> str:
        steps.append("hash")
        return hash_password(password)

    def comparing(password_hash: str, password: str) -> bool:
        steps.append("compare")
        return verify_password(password_hash, password)

    async def admins_row(self: AuditService, user_id: uuid.UUID) -> bool:
        steps.append("the admin's row")
        return await active_admin(self, user_id)

    async def holding(self: UserService, user_id: uuid.UUID) -> UserCredentials | None:
        steps.append("the agent's row")
        return await agents_row(self, user_id)

    monkeypatch.setattr(security, "hash_password", hashing)
    monkeypatch.setattr(security, "verify_password", comparing)
    monkeypatch.setattr(AuditService, "active_admin", admins_row)
    monkeypatch.setattr(UserService, "get_for_status_change", holding)

    response = await reactivate(db_client, headers, agent_id, temporary_password=NEW)

    assert response.status_code == 200, response.text
    assert steps == ["hash", "the admin's row", "the agent's row", "compare"]


# --- secrets -------------------------------------------------------------------------------------


async def test_what_was_typed_is_kept_nowhere_but_as_its_hash(
    db_client: httpx.AsyncClient, db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    headers = await admin(db_session)
    agent_id = await suspended_agent(db_session)
    old_hash = (await account(db_session, agent_id)).password_hash
    short = "s" * (MIN_LENGTH - 1)

    responses = [
        await reactivate(db_client, headers, agent_id, temporary_password=short),
        await reactivate(db_client, headers, agent_id, temporary_password=OLD),
        await reactivate(db_client, headers, agent_id, temporary_password=NEW, reason=REASON),
        await reactivate(db_client, headers, agent_id, temporary_password=OTHER_NEW),
    ]
    await db_session.rollback()

    assert [response.status_code for response in responses] == [422, 422, 200, 409]
    new_hash = (await account(db_session, agent_id)).password_hash
    log = logged(caplog)
    assert "staff_reactivated" in log
    for secret in (short, OLD, NEW, OTHER_NEW, old_hash, new_hash, REASON):
        assert secret not in log
        assert all(secret not in response.text for response in responses)
    # In the database: nothing typed, the old hash gone, the new one in the account's own column.
    kept: dict[str, list[str]] = {}
    for query in ALL_ROWS:
        for record in (await db_session.execute(text(query))).mappings():
            for column, value in record.items():
                kept.setdefault(column, []).append(str(value))
    everything = " ".join(value for values in kept.values() for value in values)
    for secret in (short, OLD, NEW, OTHER_NEW, old_hash):
        assert secret not in everything
    holding = [name for name, values in kept.items() if any(new_hash in value for value in values)]
    assert holding == ["password_hash"]


# --- real concurrency (committed sessions) -------------------------------------------------------

RACE_EMAIL: Final = "off.885.concurrent@example.com"


@pytest.fixture
async def race(
    committed: Committed, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[dict[str, str], uuid.UUID]]:
    """An admin and a suspended agent with real commits: the admin's headers and the agent's
    id. The audit writes are left out: audit_log is append-only, so a committed row could never be
    removed (as tests.test_staff_deactivation_api.committed_admin). The rows go afterwards."""

    async def unwritten(self: AuditService, *args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(AuditService, "record", unwritten)

    async def remove() -> None:
        async with committed.sessions() as session:
            ours = select(User.id).where(User.email == RACE_EMAIL)
            await session.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(ours)))
            await session.execute(delete(User).where(User.email == RACE_EMAIL))
            await session.commit()

    await remove()  # what a stopped run left
    async with committed.sessions() as session:
        operator = await make_staff(session, email=committed.email)
        agent_id = await make_account(
            session,
            email=RACE_EMAIL,
            password=OLD,
            status=UserStatus.SUSPENDED,
            temporary_for=None,
        )
    try:
        yield headers_for(operator, UserRole.ADMIN), agent_id
    finally:
        await remove()


async def committed_state(committed: Committed, agent_id: uuid.UUID) -> tuple[UserStatus, str, int]:
    """The agent's committed status and password hash, and how many sessions they were ever
    given: the reactivation ends one that a login opened before it, and it was one all the same."""
    async with committed.sessions() as session:
        user = await account(session, agent_id)
        return user.status, user.password_hash, len(await refresh_tokens(session, agent_id))


@pytest.mark.parametrize("asks", ["while_the_row_is_held", "once_it_is_committed"])
async def test_a_login_in_flight_with_the_password_from_before_is_refused(
    committed: Committed, race: tuple[dict[str, str], uuid.UUID], asks: str
) -> None:
    # The login has read the old hash and the password matched it. It then asks for the
    # account's row: while the reactivation holds it, its writes not committed, or right after the
    # commit. Either way it reads an active account and a hash that is not the one it checked. With
    # the old hash still there it signs in.
    headers, agent_id = race
    by_email = UserService.get_credentials_by_email
    set_status = UserService.set_status
    matched = asyncio.Event()
    row_held = asyncio.Event()
    committed_now = asyncio.Event()
    answered = asyncio.Event()

    async def then_ask_for_the_row(
        self: UserService, email: str, *, lock: bool = False
    ) -> UserCredentials | None:
        if lock:
            matched.set()
            async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
                await (row_held if asks == "while_the_row_is_held" else committed_now).wait()
        return await by_email(self, email, lock=lock)

    async def set_status_once_waited_for(
        self: UserService, user_id: uuid.UUID, status: UserStatus
    ) -> None:
        # Called with the agent's row held.
        row_held.set()
        if asks == "while_the_row_is_held":
            await wait_until_blocking(
                committed.sessions, holder=await backend_pid(self._session), or_until=answered
            )
        await set_status(self, user_id, status)

    async def sign_in() -> httpx.Response:
        try:
            return await login(committed.client, RACE_EMAIL, OLD)
        finally:
            answered.set()

    async def turn_on() -> httpx.Response:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await matched.wait()
        response = await reactivate(committed.client, headers, agent_id, temporary_password=NEW)
        committed_now.set()
        return response

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(UserService, "get_credentials_by_email", then_ask_for_the_row)
        patch.setattr(UserService, "set_status", set_status_once_waited_for)
        signing_in, turned_on = await asyncio.gather(sign_in(), turn_on())

    assert turned_on.status_code == 200, turned_on.text
    assert (signing_in.status_code, signing_in.json()) == (401, INVALID_CREDENTIALS)
    status, password_hash, sessions = await committed_state(committed, agent_id)
    assert (status, sessions) == (UserStatus.ACTIVE, 0)
    assert verifies(password_hash, NEW)


async def test_a_login_that_has_the_row_first_opens_no_session_either(
    committed: Committed, race: tuple[dict[str, str], uuid.UUID]
) -> None:
    # The other order: the login holds the account's row, still suspended, and the reactivation
    # waits for it. The login is refused, as for any deactivated account, and nothing of it is
    # left when the account is on again.
    headers, agent_id = race
    by_email = UserService.get_credentials_by_email
    login_has_the_row = asyncio.Event()
    turned_on = asyncio.Event()

    async def hold_the_row_until_waited_for(
        self: UserService, email: str, *, lock: bool = False
    ) -> UserCredentials | None:
        credentials = await by_email(self, email, lock=lock)
        if lock:
            login_has_the_row.set()
            await wait_until_blocking(
                committed.sessions, holder=await backend_pid(self._session), or_until=turned_on
            )
        return credentials

    async def turn_on() -> httpx.Response:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await login_has_the_row.wait()
        try:
            return await reactivate(committed.client, headers, agent_id, temporary_password=NEW)
        finally:
            turned_on.set()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(UserService, "get_credentials_by_email", hold_the_row_until_waited_for)
        signing_in, response = await asyncio.gather(
            login(committed.client, RACE_EMAIL, OLD), turn_on()
        )

    assert (signing_in.status_code, signing_in.json()) == (403, SUSPENDED)
    assert response.status_code == 200, response.text
    status, password_hash, sessions = await committed_state(committed, agent_id)
    assert (status, sessions) == (UserStatus.ACTIVE, 0)
    assert verifies(password_hash, NEW)


@pytest.mark.parametrize("typed", [OTHER_NEW, OLD], ids=["another", "the_one_from_before"])
async def test_of_two_reactivations_at_once_the_first_ones_password_stands(
    committed: Committed, race: tuple[dict[str, str], uuid.UUID], typed: str
) -> None:
    # Two admins press at once, each with a password to hand over. The second asks while the first
    # has the row and has committed nothing, so its first read says "suspended"; it then waits for
    # the row and finds the agent active: 409, and its password is not set. Decided on the first
    # read alone, both answer 200 and the password the first admin handed over does not work. The
    # second is told no more when it typed the password the account had: compared before the lock,
    # tries sent together would each be a guess at it.
    headers, agent_id = race
    set_status = UserService.set_status
    row_held = asyncio.Event()
    second_done = asyncio.Event()
    is_first: ContextVar[bool] = ContextVar("is_first", default=False)

    async def set_status_once_waited_for(
        self: UserService, user_id: uuid.UUID, status: UserStatus
    ) -> None:
        if is_first.get():
            row_held.set()
            await wait_until_blocking(
                committed.sessions, holder=await backend_pid(self._session), or_until=second_done
            )
        await set_status(self, user_id, status)

    async def first() -> httpx.Response:
        is_first.set(True)
        return await reactivate(committed.client, headers, agent_id, temporary_password=NEW)

    async def second() -> httpx.Response:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await row_held.wait()
        try:
            return await reactivate(committed.client, headers, agent_id, temporary_password=typed)
        finally:
            second_done.set()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(UserService, "set_status", set_status_once_waited_for)
        one, two = await asyncio.gather(first(), second())

    assert one.status_code == 200, one.text
    assert (two.status_code, two.json()) == (409, ALREADY_ACTIVE)
    status, password_hash, _ = await committed_state(committed, agent_id)
    assert status is UserStatus.ACTIVE
    assert verifies(password_hash, NEW)
