"""Staff accounts with a temporary password (#856): an admin creates a BDC agent by typing their
password (POST /v1/admin/agents/temporary), sets a new one (PUT
/v1/admin/agents/{id}/temporary-password), and the team list says whose password each account
holds (GET /v1/admin/agents). The forced change itself is in tests/test_password_change_api.py
and tests/test_password_change_gate.py."""

import json
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.email import get_email_sender
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction, OperatorNotAdminError
from app.modules.auth import security
from app.modules.auth.models import RefreshToken
from app.modules.staff.models import StaffPermission
from app.modules.staff.service import TEMPORARY_PASSWORD_TTL, InviteAcceptanceService
from app.modules.staff.types import DEFAULT_AGENT_PERMISSIONS
from app.modules.users.models import User
from app.modules.users.types import UserRole, UserStatus
from tests.audit_helpers import AuditRow, audit_rows, make_staff
from tests.conftest import make_settings
from tests.job_world import headers_for
from tests.test_staff_invites_api import (
    ADMIN_EMAIL,
    ALL_ROWS,
    EMAIL,
    FIRST,
    INVALID_INVITE,
    LAST,
    PANEL,
    PASSWORD,
    PATH,
    FakeSender,
    accept,
    admin,
    body,
    count_users,
    invite_and_token,
    invites,
    logged,
    login,
    user_by_email,
)

CREATE: Final = f"{PATH}/temporary"
CHANGE: Final = "/v1/auth/password/change"
ME: Final = "/v1/auth/me"
STAFF_ME: Final = "/v1/admin/me"
# The five permissions a new agent starts with (#723), named here and not read from the
# code's own list.
DEFAULT_PERMISSIONS: Final = [
    "approve_pros",
    "edit_pro_fee",
    "manage_requests",
    "review_documents",
    "support_chat",
]
# Fixture values only: what the admin types, twice, and what the agent then chooses.
TEMPORARY: Final = "temporary phrase one 856"
NEXT_TEMPORARY: Final = "temporary phrase two 856"
OWN: Final = "the agent chose this 856"
# Valid in JSON text, with no UTF-8 form: the second half of an emoji's code. The tests of the
# change send a first half.
LONE_SURROGATE: Final = chr(0xDE00)
NOT_FOUND: Final = {"error": {"code": "not_found", "message": "Resource not found."}}
VALIDATION_ERROR: Final = {
    "error": {"code": "validation_error", "message": "The request is invalid."}
}
FORBIDDEN: Final = {
    "error": {"code": "forbidden", "message": "You do not have access to this resource."}
}
# The password length rule of the settings below, and the rule's cap.
MIN_LENGTH: Final = 12
MAX_LENGTH: Final = 128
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


@pytest.fixture
def settings() -> Settings:
    # Not the default minimum (10): the tests prove the rule is the setting's. Limits wide
    # enough that no test here meets one.
    return make_settings(
        panel_invite_url=PANEL,
        password_min_length=MIN_LENGTH,
        auth_rate_limit_requests=100,
        login_rate_limit_per_email=100,
    )


@pytest.fixture
def sender(app: FastAPI) -> Iterator[FakeSender]:
    fake = FakeSender()
    app.dependency_overrides[get_email_sender] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_email_sender, None)


async def create(
    client: httpx.AsyncClient, headers: dict[str, str], **overrides: Any
) -> httpx.Response:
    values = {"temporary_password": TEMPORARY, **overrides}
    return await client.post(
        CREATE,
        # Serialized here: httpx refuses lone surrogates, a raw client does not.
        content=json.dumps(body(**values)),
        headers={**headers, "Content-Type": "application/json"},
    )


async def set_temporary(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    agent_id: object,
    password: object = NEXT_TEMPORARY,
    **extra: Any,
) -> httpx.Response:
    values = {"temporary_password": password, **extra}
    return await client.put(
        f"{PATH}/{agent_id}/temporary-password",
        content=json.dumps({key: value for key, value in values.items() if value is not ...}),
        headers={**headers, "Content-Type": "application/json"},
    )


def bearer(login_body: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {login_body['access_token']}"}


async def signed_in(client: httpx.AsyncClient, email: str, password: str) -> dict[str, Any]:
    response = await login(client, email, password)
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


async def choose_own(
    client: httpx.AsyncClient, login_body: dict[str, Any], current: str, new: str = OWN
) -> dict[str, Any]:
    response = await client.post(
        CHANGE,
        json={"current_password": current, "new_password": new},
        headers=bearer(login_body),
    )
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


async def created_agent(
    client: httpx.AsyncClient, session: AsyncSession
) -> tuple[dict[str, str], uuid.UUID]:
    """An admin and an agent made with TEMPORARY: the admin's headers and the agent's id."""
    headers = await admin(session)
    response = await create(client, headers)
    assert response.status_code == 201, response.text
    return headers, uuid.UUID(response.json()["id"])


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
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(statement)).all())


async def expire_temporary_password(session: AsyncSession, user_id: uuid.UUID) -> None:
    """The agent's temporary password ran out a moment ago."""
    await session.execute(
        update(User)
        .where(User.id == user_id)
        .values(temp_password_expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    await session.commit()


async def admin_id(session: AsyncSession) -> uuid.UUID:
    found = await user_by_email(session, ADMIN_EMAIL)
    assert found is not None
    return found.id


async def team(client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, dict[str, Any]]:
    response = await client.get(PATH, headers=headers)
    assert response.status_code == 200, response.text
    return {member["email"]: member for member in response.json()["staff"]}


async def resets_audited(session: AsyncSession) -> list[AuditRow]:
    """The audit rows of an admin setting a temporary password. By action, never by
    position: rows written in one transaction share their time, so their order in
    the list is not the order they were written in."""
    action = AuditAction.STAFF_SET_TEMPORARY_PASSWORD.value
    return [row for row in await audit_rows(session) if row.action == action]


def verifies(password_hash: str, password: str) -> bool:
    return security.verify_password(password_hash, password)


# --- create ------------------------------------------------------------------------------------


async def test_admin_creates_an_agent_with_a_temporary_password(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers = await admin(db_session)
    operator = await admin_id(db_session)
    before = datetime.now(UTC)

    response = await create(db_client, headers, locale="es")

    after = datetime.now(UTC)
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    answer = response.json()
    agent = await user_by_email(db_session, EMAIL)
    assert agent is not None
    assert answer == {
        "id": str(agent.id),
        "first_name": FIRST,
        "last_name": LAST,
        "email": EMAIL,
        "role": "agent",
        "status": "active",
        "created_at": answer["created_at"],
        "invite": None,
        "invite_email_sent": False,
    }
    assert (agent.role, agent.status, agent.locale) == (UserRole.AGENT, UserStatus.ACTIVE, "es")
    assert (agent.first_name, agent.last_name) == (FIRST, LAST)
    # The temporary state: the flag and seven days, a constant of the code.
    assert agent.must_change_password is True
    assert agent.temp_password_expires_at is not None
    assert timedelta(days=7) == TEMPORARY_PASSWORD_TTL
    assert before + timedelta(days=7) <= agent.temp_password_expires_at <= after + timedelta(days=7)
    # Hashed as every password: Argon2id, and the hash is of what the admin typed.
    assert agent.password_hash.startswith("$argon2id$")
    assert verifies(agent.password_hash, TEMPORARY)
    # No invite, no email, the starting permissions.
    assert await invites(db_session) == []
    assert sender.sent == []
    granted = await db_session.scalars(
        select(StaffPermission.permission).where(StaffPermission.user_id == agent.id)
    )
    assert set(granted) == DEFAULT_AGENT_PERMISSIONS
    [audit] = await audit_rows(db_session)
    assert (audit.actor_user_id, audit.action, audit.entity_type, audit.entity_id) == (
        operator,
        "staff.create_with_temporary_password",
        "user",
        agent.id,
    )
    assert audit.before == {}
    assert audit.after == {
        "role": "agent",
        "password_state": "temporary",
        "password_expires_at": agent.temp_password_expires_at.isoformat(),
    }
    assert audit.reason is None


async def test_the_new_agent_starts_with_the_five_default_permissions(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """As an invited agent and one made by the staff script do (#723): everything except
    the two that move money or decide a dispute, which stay an admin's to grant. Stored
    in the account's own transaction, so no agent exists without them."""
    headers, agent_id = await created_agent(db_client, db_session)

    rows = list(
        await db_session.scalars(select(StaffPermission).where(StaffPermission.user_id == agent_id))
    )
    assert sorted(row.permission.value for row in rows) == DEFAULT_PERMISSIONS
    # A default has no one who granted it.
    assert all(row.granted_by is None for row in rows)
    assert (await team(db_client, headers))[EMAIL]["permissions"] == DEFAULT_PERMISSIONS
    # The agent's own view says the same, once they chose their password.
    session = await signed_in(db_client, EMAIL, TEMPORARY)
    own = await choose_own(db_client, session, TEMPORARY)
    me = await db_client.get(STAFF_ME, headers=bearer(own))
    assert (me.status_code, me.json()["permissions"]) == (200, DEFAULT_PERMISSIONS)


async def test_the_new_agent_signs_in_with_it_and_is_told_to_change_it(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    await created_agent(db_client, db_session)

    session = await signed_in(db_client, EMAIL, TEMPORARY)

    assert session["user"]["password_change_required"] is True
    assert session["user"]["role"] == "agent"
    me = await db_client.get(ME, headers=bearer(session))
    assert me.status_code == 200
    assert me.json()["password_change_required"] is True
    assert sender.sent == []


@pytest.mark.parametrize("settings", [make_settings(password_min_length=MIN_LENGTH)])
async def test_creating_needs_no_invite_url(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    settings: Settings,
    sender: FakeSender,
) -> None:
    assert settings.panel_invite_url is None
    headers = await admin(db_session)

    refused_invite = await db_client.post(PATH, json=body(), headers=headers)
    response = await create(db_client, headers)

    assert refused_invite.status_code == 503  # the invite does need it
    assert sender.sent == []
    assert response.status_code == 201, response.text
    agent = await user_by_email(db_session, EMAIL)
    assert agent is not None
    assert agent.must_change_password is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"role": "admin"},
        {"role": "agent"},
        {"status": "active"},
        {"must_change_password": False},
        {"temp_password_expires_at": "2030-01-01T00:00:00Z"},
        {"temporary_password": ...},
        {"temporary_password": None},
        {"temporary_password": 123456789012},
        {"email": "not-an-email"},
        {"email": ...},
        {"locale": "pt"},
        {"first_name": ""},
        {"last_name": ...},
        # Another invalid member is the refusal's reason, whatever the password's length:
        # the body then tells no limit.
        {"temporary_password": "x" * (MIN_LENGTH - 1), "role": "agent"},
        {"temporary_password": "x" * (MAX_LENGTH + 1), "email": "not-an-email"},
        # So is text with no UTF-8 form, which the hasher cannot encode (#882).
        {"temporary_password": TEMPORARY + LONE_SURROGATE},
        {"temporary_password": LONE_SURROGATE},
        {"temporary_password": LONE_SURROGATE * (MAX_LENGTH + 1)},
    ],
    ids=lambda overrides: ",".join(overrides),
)
async def test_an_invalid_body_creates_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    overrides: dict[str, Any],
) -> None:
    headers = await admin(db_session)
    before = await count_users(db_session)

    response = await create(db_client, headers, **overrides)
    await db_session.rollback()

    assert response.status_code == 422, response.text
    # The plain body: only the password's length adds a member to it (below).
    assert response.json() == VALIDATION_ERROR
    assert await count_users(db_session) == before
    assert await audit_rows(db_session) == []
    assert sender.sent == []


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("x" * (MIN_LENGTH - 1), TOO_SHORT),
        ("", TOO_SHORT),
        ("x" * (MAX_LENGTH + 1), TOO_LONG),
    ],
    ids=["short", "empty", "long"],
)
async def test_a_password_outside_the_length_rule_creates_nothing_and_is_told_the_limit(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    typed: str,
    expected: dict[str, Any],
) -> None:
    """The 422 an app already reads, with the limit beside the code and the message:
    `min_length` under the minimum, `max_length` over the maximum, one and never both."""
    headers = await admin(db_session)
    before = await count_users(db_session)

    response = await create(db_client, headers, temporary_password=typed)
    await db_session.rollback()

    assert (response.status_code, response.json()) == (422, expected)
    assert await count_users(db_session) == before
    assert await audit_rows(db_session) == []
    assert sender.sent == []


@pytest.mark.parametrize(
    "settings",
    [
        make_settings(password_min_length=DEFAULT_MIN_LENGTH),
        make_settings(password_min_length=ANOTHER_MIN_LENGTH),
    ],
    ids=["default", "another"],
)
async def test_the_minimum_both_routes_tell_is_the_one_of_the_settings(
    db_client: httpx.AsyncClient, db_session: AsyncSession, settings: Settings
) -> None:
    minimum = settings.password_min_length
    assert minimum != MIN_LENGTH
    assert Settings.model_fields["password_min_length"].default == DEFAULT_MIN_LENGTH
    told = {
        "error": {
            "code": "validation_error",
            "message": "The request is invalid.",
            "min_length": minimum,
        }
    }
    headers = await admin(db_session)

    short = await create(db_client, headers, temporary_password="x" * (minimum - 1))
    created = await create(db_client, headers, temporary_password="x" * minimum)

    assert (short.status_code, short.json()) == (422, told)
    assert created.status_code == 201, created.text
    agent_id = uuid.UUID(created.json()["id"])
    short_again = await set_temporary(db_client, headers, agent_id, "y" * (minimum - 1))
    replaced = await set_temporary(db_client, headers, agent_id, "y" * minimum)
    assert (short_again.status_code, short_again.json()) == (422, told)
    assert replaced.status_code == 204, replaced.text


@pytest.mark.parametrize("length", [MIN_LENGTH, MAX_LENGTH])
async def test_the_password_rule_is_the_registration_one(
    db_client: httpx.AsyncClient, db_session: AsyncSession, length: int
) -> None:
    headers = await admin(db_session)
    typed = "p" * length

    response = await create(db_client, headers, temporary_password=typed)

    assert response.status_code == 201, response.text
    agent = await user_by_email(db_session, EMAIL)
    assert agent is not None
    assert verifies(agent.password_hash, typed)


@pytest.mark.parametrize("role", list(UserRole))
async def test_a_taken_email_is_a_conflict(
    db_client: httpx.AsyncClient, db_session: AsyncSession, role: UserRole
) -> None:
    headers = await admin(db_session)
    taken = await make_staff(db_session, email=EMAIL, role=role)
    before = await count_users(db_session)

    response = await create(db_client, headers, email=EMAIL.upper())
    await db_session.rollback()

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_already_registered"
    assert await count_users(db_session) == before
    existing = await account(db_session, taken)
    assert (existing.password_hash, existing.must_change_password) == ("x", False)
    assert await audit_rows(db_session) == []


@pytest.mark.parametrize("role", [UserRole.AGENT, UserRole.CUSTOMER, UserRole.PRO])
async def test_only_an_admin_creates(
    db_client: httpx.AsyncClient, db_session: AsyncSession, role: UserRole
) -> None:
    caller = await make_staff(db_session, email=f"caller.{role.value}@example.com", role=role)
    before = await count_users(db_session)

    response = await create(db_client, headers_for(caller, role))
    anonymous = await db_client.post(CREATE, json=body(temporary_password=TEMPORARY))

    assert response.status_code == 403
    assert response.json() == FORBIDDEN
    assert anonymous.status_code == 401
    assert anonymous.json()["error"]["code"] == "invalid_token"
    assert await count_users(db_session) == before
    assert await audit_rows(db_session) == []


@pytest.mark.parametrize("how", ["active_admin_false", "record_refuses"])
@pytest.mark.parametrize("route", ["create", "set"])
async def test_an_admin_demoted_meanwhile_changes_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    route: str,
) -> None:
    headers = await admin(db_session)
    agent_id = await make_staff(db_session, email="standing.agent@example.com", role=UserRole.AGENT)
    before = await count_users(db_session)
    if how == "active_admin_false":

        async def demoted(self: AuditService, user_id: uuid.UUID) -> bool:
            return False

        monkeypatch.setattr(AuditService, "active_admin", demoted)
    else:

        async def refuses(self: AuditService, *args: object, **kwargs: object) -> None:
            raise OperatorNotAdminError

        monkeypatch.setattr(AuditService, "record", refuses)

    if route == "create":
        response = await create(db_client, headers)
    else:
        response = await set_temporary(db_client, headers, agent_id)
    await db_session.rollback()

    assert response.status_code == 403
    assert response.json() == FORBIDDEN
    assert await count_users(db_session) == before
    standing = await account(db_session, agent_id)
    assert (standing.password_hash, standing.must_change_password) == ("x", False)
    assert standing.temp_password_expires_at is None
    assert await audit_rows(db_session) == []


# --- set a new temporary password ---------------------------------------------------------------


async def test_admin_sets_a_new_temporary_password_and_every_session_ends(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    headers, agent_id = await created_agent(db_client, db_session)
    operator = await admin_id(db_session)
    first = await signed_in(db_client, EMAIL, TEMPORARY)
    own = await choose_own(db_client, first, TEMPORARY)
    other_device = await signed_in(db_client, EMAIL, OWN)
    assert (await account(db_session, agent_id)).must_change_password is False
    assert (await db_client.get("/v1/admin/me", headers=bearer(own))).status_code == 200
    before = datetime.now(UTC)

    response = await set_temporary(db_client, headers, agent_id)

    after = datetime.now(UTC)
    assert response.status_code == 204, response.text
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    agent = await account(db_session, agent_id)
    assert agent.must_change_password is True
    assert agent.temp_password_expires_at is not None
    assert before + timedelta(days=7) <= agent.temp_password_expires_at <= after + timedelta(days=7)
    assert agent.status is UserStatus.ACTIVE
    assert verifies(agent.password_hash, NEXT_TEMPORARY)
    assert not verifies(agent.password_hash, OWN)
    # Every session of the agent ended: both devices' refresh and access tokens.
    tokens = await refresh_tokens(db_session, agent_id)
    assert len(tokens) >= 2
    assert all(token.revoked_at is not None for token in tokens)
    for session in (own, other_device):
        refreshed = await db_client.post(
            "/v1/auth/refresh", json={"refresh_token": session["refresh_token"]}
        )
        assert refreshed.status_code == 401
        assert refreshed.json()["error"]["code"] == "invalid_refresh_token"
        stopped = await db_client.get(ME, headers=bearer(session))
        assert stopped.status_code == 401
        assert stopped.json()["error"]["code"] == "invalid_token"
    # The password the agent had chosen no longer signs in; the new one does, to be changed.
    assert (await login(db_client, EMAIL, OWN)).status_code == 401
    again = await signed_in(db_client, EMAIL, NEXT_TEMPORARY)
    assert again["user"]["password_change_required"] is True
    [audit] = await resets_audited(db_session)
    assert (audit.actor_user_id, audit.action, audit.entity_type, audit.entity_id) == (
        operator,
        "staff.set_temporary_password",
        "user",
        agent_id,
    )
    assert audit.before == {"password_state": "own", "open_invite_id": None}
    assert audit.after == {
        "password_state": "temporary",
        "password_expires_at": agent.temp_password_expires_at.isoformat(),
        "removed_invites": 0,
    }


async def test_a_new_one_restarts_the_seven_days_of_an_expired_one(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    headers, agent_id = await created_agent(db_client, db_session)
    await expire_temporary_password(db_session, agent_id)
    assert (await login(db_client, EMAIL, TEMPORARY)).status_code == 401
    before = datetime.now(UTC)

    response = await set_temporary(db_client, headers, agent_id)

    assert response.status_code == 204
    agent = await account(db_session, agent_id)
    assert agent.temp_password_expires_at is not None
    assert agent.temp_password_expires_at >= before + timedelta(days=7)
    assert (await login(db_client, EMAIL, TEMPORARY)).status_code == 401
    assert (await signed_in(db_client, EMAIL, NEXT_TEMPORARY))["user"]["password_change_required"]
    [audit] = await resets_audited(db_session)
    assert audit.before == {"password_state": "temporary_expired", "open_invite_id": None}


@pytest.mark.parametrize(
    "target", ["other_admin", "self", "customer", "pro", "deleted_agent", "unknown"]
)
async def test_only_an_agent_is_given_one(
    db_client: httpx.AsyncClient, db_session: AsyncSession, target: str
) -> None:
    headers = await admin(db_session)
    target_id: uuid.UUID
    if target == "self":
        target_id = await admin_id(db_session)
    elif target == "unknown":
        target_id = uuid.uuid4()
    elif target == "deleted_agent":
        gone = User(
            email="gone.agent.856@example.com",
            password_hash="x",
            role=UserRole.AGENT,
            status=UserStatus.DELETED,
            deleted_at=datetime.now(UTC),
        )
        db_session.add(gone)
        await db_session.commit()
        target_id = gone.id
    else:
        role = {
            "other_admin": UserRole.ADMIN,
            "customer": UserRole.CUSTOMER,
            "pro": UserRole.PRO,
        }[target]
        target_id = await make_staff(db_session, email=f"{target}.856@example.com", role=role)
    if target != "unknown":
        # A live session of the account: a refused request is seen to end none.
        db_session.add(
            RefreshToken(
                user_id=target_id,
                family_id=uuid.uuid4(),
                token_hash=security.hash_refresh_token(security.new_refresh_token()),
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        await db_session.commit()

    response = await set_temporary(db_client, headers, target_id)
    await db_session.rollback()

    assert response.status_code == 404
    assert response.json() == NOT_FOUND
    assert await audit_rows(db_session) == []
    if target != "unknown":
        found = await account(db_session, target_id)
        assert (found.password_hash, found.must_change_password) == ("x", False)
        assert found.temp_password_expires_at is None
        [token] = await refresh_tokens(db_session, target_id)
        assert token.revoked_at is None


async def test_an_inactive_agent_gets_one_and_stays_inactive(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    headers, agent_id = await created_agent(db_client, db_session)
    off = await db_client.post(f"{PATH}/{agent_id}/deactivate", headers=headers)
    assert off.status_code == 200

    response = await set_temporary(db_client, headers, agent_id)

    assert response.status_code == 204
    agent = await account(db_session, agent_id)
    assert agent.status is UserStatus.SUSPENDED
    assert agent.must_change_password is True
    assert verifies(agent.password_hash, NEXT_TEMPORARY)
    suspended = await login(db_client, EMAIL, NEXT_TEMPORARY)
    assert suspended.status_code == 403
    assert suspended.json()["error"]["code"] == "account_suspended"
    members = await team(db_client, headers)
    assert (members[EMAIL]["status"], members[EMAIL]["password_state"]) == (
        "suspended",
        "temporary",
    )
    # Active again only with one more (#885): this one is the password the account has now.
    again = {"temporary_password": NEXT_TEMPORARY}
    on = await db_client.post(f"{PATH}/{agent_id}/reactivate", json=again, headers=headers)
    assert (on.status_code, on.json()["error"]["code"]) == (422, "same_password")
    assert (await account(db_session, agent_id)).status is UserStatus.SUSPENDED


@pytest.mark.parametrize(
    ("password", "extra", "expected"),
    [
        (..., {}, VALIDATION_ERROR),
        (None, {}, VALIDATION_ERROR),
        (123456789012, {}, VALIDATION_ERROR),
        # Only the password's length adds a member to the body: the limit it broke.
        ("x" * (MIN_LENGTH - 1), {}, TOO_SHORT),
        ("", {}, TOO_SHORT),
        ("x" * (MAX_LENGTH + 1), {}, TOO_LONG),
        (NEXT_TEMPORARY, {"must_change_password": False}, VALIDATION_ERROR),
        (NEXT_TEMPORARY, {"expires_at": "2030-01-01T00:00:00Z"}, VALIDATION_ERROR),
        # Another invalid member is the refusal's reason, whatever the password's length.
        ("x" * (MIN_LENGTH - 1), {"must_change_password": False}, VALIDATION_ERROR),
        ("x" * (MAX_LENGTH + 1), {"must_change_password": False}, VALIDATION_ERROR),
        # So is text with no UTF-8 form, which the hasher cannot encode (#882).
        (NEXT_TEMPORARY + LONE_SURROGATE, {}, VALIDATION_ERROR),
        (LONE_SURROGATE, {}, VALIDATION_ERROR),
        (LONE_SURROGATE * (MAX_LENGTH + 1), {}, VALIDATION_ERROR),
    ],
    ids=[
        "missing",
        "null",
        "number",
        "short",
        "empty",
        "long",
        "flag",
        "expiry",
        "flag_and_short",
        "flag_and_long",
        "surrogate",
        "surrogate_and_short",
        "surrogate_and_long",
    ],
)
async def test_an_invalid_body_sets_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    password: object,
    extra: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    headers, agent_id = await created_agent(db_client, db_session)
    session = await signed_in(db_client, EMAIL, TEMPORARY)
    before = await account(db_session, agent_id)
    stored = (before.password_hash, before.temp_password_expires_at)
    audited = len(await audit_rows(db_session))

    response = await set_temporary(db_client, headers, agent_id, password, **extra)
    await db_session.rollback()

    assert response.status_code == 422, response.text
    assert response.json() == expected
    after = await account(db_session, agent_id)
    assert (after.password_hash, after.temp_password_expires_at) == stored
    assert len(await audit_rows(db_session)) == audited
    assert (await db_client.get(ME, headers=bearer(session))).status_code == 200


@pytest.mark.parametrize("role", [UserRole.AGENT, UserRole.CUSTOMER, UserRole.PRO])
async def test_only_an_admin_sets_one(
    db_client: httpx.AsyncClient, db_session: AsyncSession, role: UserRole
) -> None:
    _, agent_id = await created_agent(db_client, db_session)
    caller = await make_staff(db_session, email=f"caller.{role.value}@example.com", role=role)
    before = (await account(db_session, agent_id)).password_hash
    audited = len(await audit_rows(db_session))

    response = await set_temporary(db_client, headers_for(caller, role), agent_id)
    anonymous = await db_client.put(
        f"{PATH}/{agent_id}/temporary-password", json={"temporary_password": NEXT_TEMPORARY}
    )

    assert response.status_code == 403
    assert response.json() == FORBIDDEN
    assert anonymous.status_code == 401
    assert anonymous.json()["error"]["code"] == "invalid_token"
    assert (await account(db_session, agent_id)).password_hash == before
    assert len(await audit_rows(db_session)) == audited


async def test_an_agent_cannot_give_themselves_one(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    _, agent_id = await created_agent(db_client, db_session)
    session = await choose_own(db_client, await signed_in(db_client, EMAIL, TEMPORARY), TEMPORARY)

    response = await set_temporary(db_client, bearer(session), agent_id)

    assert response.status_code == 403
    assert response.json() == FORBIDDEN
    assert verifies((await account(db_session, agent_id)).password_hash, OWN)


# --- the invite it replaces ---------------------------------------------------------------------


async def test_it_replaces_an_open_invite(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, invited, token = await invite_and_token(db_client, db_session, sender)
    agent_id = uuid.UUID(invited["id"])
    [open_invite] = await invites(db_session)
    waiting = InviteAcceptanceService(db_session)
    assert await waiting.never_accepted([agent_id]) == {agent_id}

    response = await set_temporary(db_client, headers, agent_id)

    assert response.status_code == 204
    # The link is dead and the invite is gone: it cannot be accepted or sent again.
    assert await invites(db_session) == []
    refused = await accept(db_client, token)
    assert refused.status_code == 400
    assert refused.json() == INVALID_INVITE
    resent = await db_client.post(f"{PATH}/{agent_id}/invite", headers=headers)
    assert resent.status_code == 409
    assert resent.json()["error"]["code"] == "invite_not_pending"
    assert len(sender.sent) == 1  # the invite's own email, nothing since
    # The agent is an account with a password now, not one "invited, never accepted" (#722).
    assert await waiting.never_accepted([agent_id]) == set()
    member = (await team(db_client, headers))[EMAIL]
    assert (member["invite"], member["password_state"]) == (None, "temporary")
    [audit] = await resets_audited(db_session)
    assert audit.before == {"password_state": "own", "open_invite_id": str(open_invite.id)}
    assert audit.after["removed_invites"] == 1
    # And the agent signs in and chooses a password, as any agent made with one.
    session = await signed_in(db_client, EMAIL, NEXT_TEMPORARY)
    assert session["user"]["password_change_required"] is True
    await choose_own(db_client, session, NEXT_TEMPORARY)
    assert await waiting.never_accepted([agent_id]) == set()


async def test_it_removes_the_dead_invites_of_an_agent_who_never_accepted(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, invited, _ = await invite_and_token(db_client, db_session, sender)
    agent_id = uuid.UUID(invited["id"])
    # A re-send revokes the first invite; a deactivation revokes the second.
    assert (await db_client.post(f"{PATH}/{agent_id}/invite", headers=headers)).status_code == 200
    assert (
        await db_client.post(f"{PATH}/{agent_id}/deactivate", headers=headers)
    ).status_code == 200
    assert [invite.revoked_at is not None for invite in await invites(db_session)] == [True, True]

    response = await set_temporary(db_client, headers, agent_id)

    assert response.status_code == 204
    assert await invites(db_session) == []
    assert await InviteAcceptanceService(db_session).never_accepted([agent_id]) == set()
    [audit] = await resets_audited(db_session)
    assert audit.before == {"password_state": "own", "open_invite_id": None}
    assert audit.after["removed_invites"] == 2


async def test_an_accepted_invite_stays_on_record(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, invited, token = await invite_and_token(db_client, db_session, sender)
    agent_id = uuid.UUID(invited["id"])
    assert (await accept(db_client, token)).status_code == 204

    response = await set_temporary(db_client, headers, agent_id)

    assert response.status_code == 204
    [kept] = await invites(db_session)
    assert kept.accepted_at is not None
    member = (await team(db_client, headers))[EMAIL]
    assert (member["invite"]["state"], member["password_state"]) == ("accepted", "temporary")
    [audit] = await resets_audited(db_session)
    assert audit.before == {"password_state": "own", "open_invite_id": None}
    assert audit.after["removed_invites"] == 0


async def test_another_agents_invite_is_left_alone(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, invited, token = await invite_and_token(db_client, db_session, sender)
    other = await create(db_client, headers, email="second.agent.856@example.com")
    assert other.status_code == 201

    response = await set_temporary(db_client, headers, other.json()["id"])

    assert response.status_code == 204
    [still_open] = await invites(db_session)
    assert str(still_open.user_id) == invited["id"]
    assert (await accept(db_client, token)).status_code == 204


async def test_an_accepted_invite_is_a_password_of_the_agents_own(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    _, invited, token = await invite_and_token(db_client, db_session, sender)

    assert (await accept(db_client, token)).status_code == 204

    agent = await account(db_session, uuid.UUID(invited["id"]))
    assert (agent.must_change_password, agent.temp_password_expires_at) == (False, None)
    session = await signed_in(db_client, EMAIL, PASSWORD)
    assert session["user"]["password_change_required"] is False


# --- the team list ------------------------------------------------------------------------------


async def test_the_team_list_says_whose_password_each_account_holds(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers = await admin(db_session)
    emails = {
        name: f"{name}.list856@example.com"
        for name in ("invited", "fresh", "expired", "changed", "reset")
    }
    assert (
        await db_client.post(PATH, json=body(email=emails["invited"]), headers=headers)
    ).status_code == 201
    ids = {}
    for name in ("fresh", "expired", "changed", "reset"):
        made = await create(db_client, headers, email=emails[name])
        assert made.status_code == 201, made.text
        ids[name] = uuid.UUID(made.json()["id"])
    await expire_temporary_password(db_session, ids["expired"])
    for name in ("changed", "reset"):
        await choose_own(db_client, await signed_in(db_client, emails[name], TEMPORARY), TEMPORARY)
    assert (await set_temporary(db_client, headers, ids["reset"])).status_code == 204

    members = await team(db_client, headers)

    assert {email: member["password_state"] for email, member in members.items()} == {
        ADMIN_EMAIL: "own",
        emails["invited"]: "own",
        emails["fresh"]: "temporary",
        emails["expired"]: "temporary_expired",
        emails["changed"]: "own",
        emails["reset"]: "temporary",
    }
    # The invite's state stays as it was (#721).
    assert members[emails["invited"]]["invite"]["state"] == "pending"
    assert members[emails["fresh"]]["invite"] is None
    assert members[ADMIN_EMAIL]["invite"] is None


async def test_the_list_reads_the_expiry_at_the_moment_it_is_asked(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    headers, agent_id = await created_agent(db_client, db_session)
    assert (await team(db_client, headers))[EMAIL]["password_state"] == "temporary"

    await db_session.execute(
        update(User)
        .where(User.id == agent_id)
        .values(temp_password_expires_at=datetime.now(UTC) + timedelta(seconds=30))
    )
    still = (await team(db_client, headers))[EMAIL]["password_state"]
    await expire_temporary_password(db_session, agent_id)
    gone = (await team(db_client, headers))[EMAIL]["password_state"]

    assert (still, gone) == ("temporary", "temporary_expired")


# --- secrets ------------------------------------------------------------------------------------


async def test_a_temporary_password_is_kept_nowhere_but_as_its_hash(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    headers = await admin(db_session)
    short = "s" * (MIN_LENGTH - 1)

    created = await create(db_client, headers)
    agent_id = created.json()["id"]
    first_hash = (await account(db_session, uuid.UUID(agent_id))).password_hash
    responses = [
        created,
        await create(db_client, headers),  # 409: the email is taken
        await create(db_client, headers, email="short.856@example.com", temporary_password=short),
        await set_temporary(db_client, headers, agent_id),
        await set_temporary(db_client, headers, agent_id, short),
        await set_temporary(db_client, headers, uuid.uuid4()),
        await db_client.get(PATH, headers=headers),
    ]
    await db_session.rollback()

    assert [r.status_code for r in responses] == [201, 409, 422, 204, 422, 404, 200]
    agent = await account(db_session, uuid.UUID(agent_id))
    hashes = (first_hash, agent.password_hash)
    assert first_hash != agent.password_hash
    typed = (TEMPORARY, NEXT_TEMPORARY, short)
    log = logged(caplog)
    assert "staff_temporary_account_created" in log
    assert "staff_temporary_password_set" in log
    for secret in (*typed, *hashes):
        assert secret not in log
        for response in responses:
            assert secret not in response.text
    for response in responses:
        assert "password_hash" not in response.text
        assert "$argon2" not in response.text
    # No email, hence no copy of it there either.
    assert sender.sent == []
    # In the database: the typed passwords nowhere, the hash in the account's own column only.
    stored: dict[str, list[str]] = {}
    for query in ALL_ROWS:
        for record in (await db_session.execute(text(query))).mappings():
            for column, value in record.items():
                stored.setdefault(column, []).append(str(value))
    everything = " ".join(value for values in stored.values() for value in values)
    for secret in typed:
        assert secret not in everything
    assert first_hash not in everything  # replaced, not kept
    holding = [
        column
        for column, values in stored.items()
        if any(agent.password_hash in value for value in values)
    ]
    assert holding == ["password_hash"]
    assert await db_session.scalar(select(func.count()).select_from(User)) == 2
