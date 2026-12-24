"""Staff invites (#721): an admin invites a BDC agent (POST /v1/admin/agents), the agent chooses
a password with the emailed one-time link (POST /v1/staff-invites/accept), the admin sends the
invite again (POST /v1/admin/agents/{id}/invite) and lists the team (GET /v1/admin/agents)."""

import asyncio
import hashlib
import logging
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.email import EmailUnavailableError, get_email_sender
from app.modules.audit.models import AuditLog
from app.modules.audit.service import AuditService
from app.modules.audit.types import OperatorNotAdminError
from app.modules.auth.models import RefreshToken
from app.modules.staff.models import StaffInvite, StaffPermission
from app.modules.users.models import User
from app.modules.users.types import UserRole, UserStatus
from app.observability import JsonFormatter
from tests.audit_helpers import audit_rows, make_staff
from tests.conftest import Committed, make_settings
from tests.job_world import headers_for

PATH: Final = "/v1/admin/agents"
ACCEPT: Final = "/v1/staff-invites/accept"
PANEL: Final = "https://panel.example.com/admin/invite"
ADMIN_EMAIL: Final = "operator.721@example.com"
FIRST, LAST = "Maria", "Santos-Zqxj"
EMAIL: Final = "maria.santos.721@example.com"
PASSWORD: Final = "correct horse battery"
OTHER_PASSWORD: Final = "another long passphrase"
# Every row that could hold the token: the invites, the audit log, the accounts.
ALL_ROWS: Final = (
    "SELECT * FROM staff_invites",
    "SELECT * FROM audit_log",
    "SELECT * FROM users",
)
INVALID_INVITE: Final = {
    "error": {"code": "invalid_invite", "message": "This invite link is invalid or has expired."}
}
TOKEN_IN_LINK: Final = re.compile(r"#token=([A-Za-z0-9_-]{43})\b")


@dataclass
class SentEmail:
    to: str
    subject: str
    text: str
    html: str
    key: str | None


@dataclass
class FakeSender:
    sent: list[SentEmail] = field(default_factory=list)
    error: Exception | None = None

    async def send(
        self,
        to: str,
        subject: str,
        text: str,
        html: str,
        *,
        idempotency_key: str | None = None,
        reply_to: str | None = None,
    ) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append(SentEmail(to, subject, text, html, idempotency_key))


@pytest.fixture
def settings() -> Settings:
    return make_settings(panel_invite_url=PANEL)


@pytest.fixture
def sender(app: FastAPI) -> Iterator[FakeSender]:
    fake = FakeSender()
    app.dependency_overrides[get_email_sender] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_email_sender, None)


def link_token(email: SentEmail) -> str:
    """The token in the email's link (text part), after checking the HTML part carries it too."""
    found = TOKEN_IN_LINK.search(email.text)
    assert found is not None
    assert f'href="{PANEL}#token={found.group(1)}"' in email.html
    return found.group(1)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def body(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "first_name": FIRST,
        "last_name": LAST,
        "email": EMAIL,
        "locale": "en",
    }
    values.update(overrides)
    return {key: value for key, value in values.items() if value is not ...}


async def admin(session: AsyncSession) -> dict[str, str]:
    admin_id = await make_staff(session, email=ADMIN_EMAIL)
    return headers_for(admin_id, UserRole.ADMIN)


async def invite_agent(
    client: httpx.AsyncClient, headers: dict[str, str], **overrides: Any
) -> httpx.Response:
    return await client.post(PATH, json=body(**overrides), headers=headers)


async def accept(
    client: httpx.AsyncClient, token: str, password: str = PASSWORD, **extra: Any
) -> httpx.Response:
    return await client.post(ACCEPT, json={"token": token, "new_password": password, **extra})


async def login(client: httpx.AsyncClient, email: str, password: str) -> httpx.Response:
    return await client.post("/v1/auth/login", json={"email": email, "password": password})


async def invites(session: AsyncSession) -> list[StaffInvite]:
    statement = (
        select(StaffInvite)
        .order_by(StaffInvite.created_at, StaffInvite.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(statement)).all())


async def user_by_email(session: AsyncSession, email: str) -> User | None:
    statement = select(User).where(User.email == email).execution_options(populate_existing=True)
    return (await session.scalars(statement)).one_or_none()


async def count_users(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(User)) or 0)


async def invite_and_token(
    client: httpx.AsyncClient, session: AsyncSession, sender: FakeSender, **overrides: Any
) -> tuple[dict[str, str], dict[str, Any], str]:
    """An admin, one invited agent: the admin's headers, the 201 body and the link's token."""
    headers = await admin(session)
    response = await invite_agent(client, headers, **overrides)
    assert response.status_code == 201, response.text
    return headers, response.json(), link_token(sender.sent[-1])


async def age_invites(session: AsyncSession, by: timedelta) -> None:
    """Makes every invite `by` older: created and expiring that much earlier."""
    seconds = by.total_seconds()
    await session.execute(
        text(
            "UPDATE staff_invites SET created_at = created_at - make_interval(secs => :s), "
            "expires_at = expires_at - make_interval(secs => :s)"
        ),
        {"s": seconds},
    )


def logged(caplog: pytest.LogCaptureFixture) -> str:
    formatter = JsonFormatter()
    return "\n".join(formatter.format(record) for record in caplog.records)


# --- create ------------------------------------------------------------------------------------


async def test_admin_invites_an_agent_with_a_one_time_link(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers = await admin(db_session)
    admin_account = await user_by_email(db_session, ADMIN_EMAIL)
    assert admin_account is not None

    response = await invite_agent(db_client, headers, locale="es")

    assert response.status_code == 201, response.text
    answer = response.json()
    agent = await user_by_email(db_session, EMAIL)
    [row] = await invites(db_session)
    assert agent is not None
    assert answer == {
        "id": str(agent.id),
        "first_name": FIRST,
        "last_name": LAST,
        "email": EMAIL,
        "role": "agent",
        "status": "active",
        "created_at": answer["created_at"],
        "invite": {
            "state": "pending",
            "sent_at": answer["invite"]["sent_at"],
            "expires_at": answer["invite"]["expires_at"],
            "accepted_at": None,
        },
        "invite_email_sent": True,
    }
    assert (agent.role, agent.status, agent.locale) == (UserRole.AGENT, UserStatus.ACTIVE, "es")
    assert (agent.first_name, agent.last_name) == (FIRST, LAST)
    assert (row.user_id, row.created_by) == (agent.id, admin_account.id)
    assert row.expires_at - row.created_at == timedelta(seconds=259_200)
    assert row.accepted_at is None
    assert row.revoked_at is None
    [email] = sender.sent
    token = link_token(email)
    assert (email.to, email.key) == (EMAIL, f"staff_invite:{row.id}")
    assert len(token) == 43
    assert row.token_hash == digest(token)
    assert "Te invitaron" in email.subject
    assert [
        (a.actor_user_id, a.action, a.entity_type, a.entity_id)
        for a in await audit_rows(db_session)
    ] == [(admin_account.id, "staff.invite", "user", agent.id)]
    [audit] = await audit_rows(db_session)
    assert audit.before == {}
    assert audit.after == {
        "role": "agent",
        "invite_id": str(row.id),
        "expires_at": row.expires_at.isoformat(),
    }


async def test_the_token_exists_only_in_the_email(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    headers = await admin(db_session)

    response = await invite_agent(db_client, headers)

    token = link_token(sender.sent[-1])
    agent = await user_by_email(db_session, EMAIL)
    assert agent is not None
    [row] = await invites(db_session)
    stored: list[str] = []
    for query in ALL_ROWS:
        for record in (await db_session.execute(text(query))).mappings():
            stored.extend(str(value) for value in record.values())
    assert token not in response.text
    assert token not in " ".join(stored)
    assert token not in logged(caplog)
    for secret in (row.token_hash, agent.password_hash):
        assert secret not in response.text
    assert "token_hash" not in response.text
    assert "password" not in response.text


async def test_the_body_cannot_choose_the_role(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers = await admin(db_session)
    before = await count_users(db_session)

    response = await invite_agent(db_client, headers, role="admin")

    assert response.status_code == 422
    assert await count_users(db_session) == before
    assert await invites(db_session) == []
    assert sender.sent == []


@pytest.mark.parametrize("role", [UserRole.CUSTOMER, UserRole.PRO, UserRole.AGENT, UserRole.ADMIN])
@pytest.mark.parametrize("typed", ["same", "upper"])
async def test_a_taken_email_is_409(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    role: UserRole,
    typed: str,
) -> None:
    headers = await admin(db_session)
    await make_staff(db_session, email=EMAIL, role=role)
    before = await count_users(db_session)

    response = await invite_agent(
        db_client, headers, email=EMAIL.upper() if typed == "upper" else EMAIL
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_already_registered"
    assert await count_users(db_session) == before
    assert await invites(db_session) == []
    assert sender.sent == []


@pytest.mark.parametrize(
    "change",
    [
        {"first_name": ""},
        {"first_name": "Ana3"},
        {"last_name": "ana@example.com"},
        {"first_name": ...},
        {"last_name": ...},
        {"email": "not-an-email"},
        {"email": ...},
        {"locale": "fr"},
    ],
)
async def test_invalid_values_are_422(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    change: dict[str, Any],
) -> None:
    headers = await admin(db_session)
    before = await count_users(db_session)

    response = await invite_agent(db_client, headers, **change)

    assert response.status_code == 422
    assert await count_users(db_session) == before
    assert await invites(db_session) == []
    assert sender.sent == []


@pytest.mark.parametrize("settings", [make_settings()])
async def test_without_panel_invite_url_nothing_is_created(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers = await admin(db_session)
    agent_id = await make_staff(db_session, email=EMAIL, role=UserRole.AGENT)
    before = await count_users(db_session)

    created = await invite_agent(db_client, headers, email="new.721@example.com")
    resent = await db_client.post(f"{PATH}/{agent_id}/invite", headers=headers)

    for response in (created, resent):
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "invites_unavailable"
    assert await count_users(db_session) == before
    assert await invites(db_session) == []
    assert await audit_rows(db_session) == []
    assert sender.sent == []


async def test_a_failed_email_keeps_the_account(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    headers = await admin(db_session)
    sender.error = EmailUnavailableError("provider down")

    response = await invite_agent(db_client, headers)

    assert response.status_code == 201
    assert response.json()["invite_email_sent"] is False
    [row] = await invites(db_session)
    assert await user_by_email(db_session, EMAIL) is not None
    [failure] = [r for r in caplog.records if r.message == "staff_invite_email_unavailable"]
    assert failure.levelno == logging.ERROR
    assert getattr(failure, "invite_id", None) == str(row.id)
    assert EMAIL not in logged(caplog)


@pytest.mark.parametrize("how", ["active_admin_false", "record_refuses"])
async def test_an_admin_demoted_meanwhile_creates_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    headers = await admin(db_session)
    before = await count_users(db_session)
    if how == "active_admin_false":

        async def demoted(self: AuditService, user_id: uuid.UUID) -> bool:
            return False

        monkeypatch.setattr(AuditService, "active_admin", demoted)
    else:

        async def refuses(self: AuditService, *args: object, **kwargs: object) -> None:
            raise OperatorNotAdminError

        monkeypatch.setattr(AuditService, "record", refuses)

    response = await invite_agent(db_client, headers)
    await db_session.rollback()

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert await count_users(db_session) == before
    assert await invites(db_session) == []
    assert await audit_rows(db_session) == []
    assert sender.sent == []


# --- accept ------------------------------------------------------------------------------------


async def test_accept_sets_the_password_and_the_agent_logs_in(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    _, created, token = await invite_and_token(db_client, db_session, sender)
    agent_id = uuid.UUID(created["id"])
    family = uuid.uuid4()
    db_session.add(
        RefreshToken(
            user_id=agent_id,
            family_id=family,
            token_hash=digest("an earlier session"),
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
    )
    await db_session.commit()

    response = await accept(db_client, token)

    assert response.status_code == 204, response.text
    [row] = await invites(db_session)
    assert row.accepted_at is not None
    assert row.revoked_at is None
    session_token = (
        await db_session.scalars(select(RefreshToken).execution_options(populate_existing=True))
    ).one()
    assert session_token.revoked_at is not None
    [accepted] = [a for a in await audit_rows(db_session) if a.action == "staff.invite_accept"]
    assert (accepted.actor_user_id, accepted.entity_type, accepted.entity_id) == (
        agent_id,
        "user",
        agent_id,
    )
    assert accepted.before == {"invite_id": str(row.id)}
    assert accepted.after == {"accepted_at": row.accepted_at.isoformat()}
    signed_in = await login(db_client, EMAIL, PASSWORD)
    assert signed_in.status_code == 200
    assert signed_in.json()["user"]["role"] == "agent"


async def test_no_password_logs_in_before_the_accept(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    _, _, token = await invite_and_token(db_client, db_session, sender)
    wrong = await login(db_client, "nobody.721@example.com", PASSWORD)

    for password in (PASSWORD, token, "x" * 40):
        response = await login(db_client, EMAIL, password)
        assert response.status_code == 401
        assert response.json() == wrong.json()
        assert response.json()["error"]["code"] == "invalid_credentials"


@pytest.mark.parametrize(
    "case", ["unknown", "expired", "accepted", "revoked", "suspended", "promoted"]
)
async def test_every_bad_token_is_the_same_400(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender, case: str
) -> None:
    headers, created, token = await invite_and_token(db_client, db_session, sender)
    agent_id = uuid.UUID(created["id"])
    if case == "unknown":
        token = "A" * 43
    elif case == "expired":
        await age_invites(db_session, timedelta(days=5))
    elif case == "accepted":
        assert (await accept(db_client, token)).status_code == 204
    elif case == "revoked":
        assert (
            await db_client.post(f"{PATH}/{agent_id}/invite", headers=headers)
        ).status_code == 200
    elif case == "suspended":
        await db_session.execute(
            update(User).where(User.id == agent_id).values(status=UserStatus.SUSPENDED)
        )
    else:
        await db_session.execute(
            update(User).where(User.id == agent_id).values(role=UserRole.ADMIN)
        )
    await db_session.commit()
    hash_before = await db_session.scalar(select(User.password_hash).where(User.id == agent_id))

    response = await accept(db_client, token, OTHER_PASSWORD)

    assert response.status_code == 400
    assert response.json() == INVALID_INVITE
    await db_session.rollback()
    hash_after = await db_session.scalar(
        select(User.password_hash)
        .where(User.id == agent_id)
        .execution_options(populate_existing=True)
    )
    if case != "accepted":
        assert hash_after == hash_before
    assert (await login(db_client, EMAIL, OTHER_PASSWORD)).status_code == 401


@pytest.mark.parametrize("token", ["short", "A" * 42, "A" * 44, "A" * 42 + "=", "é" * 43, ""])
async def test_a_malformed_token_is_422(db_client: httpx.AsyncClient, token: str) -> None:
    response = await accept(db_client, token)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_accept_is_single_use(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    _, _, token = await invite_and_token(db_client, db_session, sender)

    first = await accept(db_client, token, PASSWORD)
    second = await accept(db_client, token, OTHER_PASSWORD)

    assert first.status_code == 204
    assert (second.status_code, second.json()) == (400, INVALID_INVITE)
    assert (await login(db_client, EMAIL, PASSWORD)).status_code == 200
    assert (await login(db_client, EMAIL, OTHER_PASSWORD)).status_code == 401


async def test_a_short_password_spends_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    _, _, token = await invite_and_token(db_client, db_session, sender)

    short = await accept(db_client, token, "short")
    too_long = await accept(db_client, token, "x" * 129)

    assert short.status_code == too_long.status_code == 422
    assert short.json()["error"]["code"] == "validation_error"
    [row] = await invites(db_session)
    assert row.accepted_at is None
    assert (await accept(db_client, token)).status_code == 204


async def test_accept_is_limited_per_address(
    db_client: httpx.AsyncClient, settings: Settings
) -> None:
    limit = settings.auth_rate_limit_requests

    responses = [await accept(db_client, "A" * 43) for _ in range(limit + 1)]

    assert [r.status_code for r in responses] == [400] * limit + [429]
    assert responses[-1].json()["error"]["code"] == "rate_limited"
    assert int(responses[-1].headers["retry-after"]) > 0


# --- re-send -----------------------------------------------------------------------------------


async def test_resend_replaces_the_link(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, created, old_token = await invite_and_token(db_client, db_session, sender)
    agent_id = created["id"]

    response = await db_client.post(f"{PATH}/{agent_id}/invite", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["invite_email_sent"] is True
    assert response.json()["invite"]["state"] == "pending"
    old, new = await invites(db_session)
    assert old.revoked_at is not None
    assert new.revoked_at is None
    assert [e.key for e in sender.sent] == [f"staff_invite:{old.id}", f"staff_invite:{new.id}"]
    new_token = link_token(sender.sent[-1])
    assert new_token != old_token
    assert new.token_hash == digest(new_token)
    [resend] = [a for a in await audit_rows(db_session) if a.action == "staff.invite_resend"]
    assert str(resend.entity_id) == agent_id
    assert resend.before == {"invite_id": str(old.id)}
    assert resend.after == {"invite_id": str(new.id), "expires_at": new.expires_at.isoformat()}
    stale = await accept(db_client, old_token)
    assert (stale.status_code, stale.json()) == (400, INVALID_INVITE)
    assert (await accept(db_client, new_token)).status_code == 204


async def test_resend_replaces_an_expired_invite_too(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, created, _ = await invite_and_token(db_client, db_session, sender)
    await age_invites(db_session, timedelta(days=5))

    response = await db_client.post(f"{PATH}/{created['id']}/invite", headers=headers)

    assert response.status_code == 200
    assert response.json()["invite"]["state"] == "pending"
    expired, fresh = await invites(db_session)
    assert expired.revoked_at is not None
    assert fresh.revoked_at is None


@pytest.mark.parametrize(
    ("case", "status_code", "code"),
    [
        ("unknown", 404, "not_found"),
        ("customer", 404, "not_found"),
        ("admin", 404, "not_found"),
        ("inactive", 409, "agent_inactive"),
        ("accepted", 409, "invite_not_pending"),
        ("made_by_the_cli", 409, "invite_not_pending"),
    ],
)
async def test_resend_refusals(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    case: str,
    status_code: int,
    code: str,
) -> None:
    headers, created, token = await invite_and_token(db_client, db_session, sender)
    target = uuid.uuid4()
    if case in ("customer", "admin"):
        target = await make_staff(db_session, email=f"{case}.721@example.com", role=UserRole(case))
    elif case == "inactive":
        target = uuid.UUID(created["id"])
        await db_session.execute(
            update(User).where(User.id == target).values(status=UserStatus.SUSPENDED)
        )
    elif case == "accepted":
        target = uuid.UUID(created["id"])
        assert (await accept(db_client, token)).status_code == 204
    elif case == "made_by_the_cli":
        target = await make_staff(db_session, email="cli.721@example.com", role=UserRole.AGENT)
    await db_session.commit()
    written = (len(await invites(db_session)), len(await audit_rows(db_session)), len(sender.sent))

    response = await db_client.post(f"{PATH}/{target}/invite", headers=headers)

    assert response.status_code == status_code
    assert response.json()["error"]["code"] == code
    assert (
        len(await invites(db_session)),
        len(await audit_rows(db_session)),
        len(sender.sent),
    ) == written


async def test_resend_daily_cap(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    settings: Settings,
) -> None:
    headers, created, _ = await invite_and_token(db_client, db_session, sender)
    url = f"{PATH}/{created['id']}/invite"
    for _ in range(settings.staff_invite_daily_limit - 1):
        assert (await db_client.post(url, headers=headers)).status_code == 200
    written = (len(await invites(db_session)), len(await audit_rows(db_session)), len(sender.sent))
    assert written[0] == settings.staff_invite_daily_limit

    capped = await db_client.post(url, headers=headers)

    assert capped.status_code == 429
    assert capped.json()["error"]["code"] == "rate_limited"
    assert 86_300 < int(capped.headers["retry-after"]) <= 86_400
    assert (
        len(await invites(db_session)),
        len(await audit_rows(db_session)),
        len(sender.sent),
    ) == written
    # The oldest invite is now 24 h and a second old: it no longer counts.
    await db_session.execute(
        text(
            "UPDATE staff_invites SET created_at = created_at - interval '24 hours 1 second' "
            "WHERE id = (SELECT id FROM staff_invites ORDER BY created_at LIMIT 1)"
        )
    )
    assert (await db_client.post(url, headers=headers)).status_code == 200


# --- list --------------------------------------------------------------------------------------


async def test_the_team_list(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers = await admin(db_session)
    states: dict[str, str] = {}
    for name in ("pending", "expired", "accepted", "revoked"):
        email = f"{name}.721@example.com"
        created = await invite_agent(
            db_client, headers, email=email, first_name="Ana", last_name=name.title()
        )
        states[name] = created.json()["id"]
        if name == "accepted":
            assert (await accept(db_client, link_token(sender.sent[-1]))).status_code == 204
    await db_session.execute(
        text(
            "UPDATE staff_invites SET created_at = created_at - interval '5 days', "
            "expires_at = expires_at - interval '4 days' WHERE user_id = :u"
        ),
        {"u": states["expired"]},
    )
    await db_session.execute(
        text("UPDATE staff_invites SET revoked_at = now() WHERE user_id = :u"),
        {"u": states["revoked"]},
    )
    cli_agent = await make_staff(db_session, email="cli.721@example.com", role=UserRole.AGENT)
    suspended = await make_staff(
        db_session,
        email="suspended.721@example.com",
        role=UserRole.AGENT,
        status=UserStatus.SUSPENDED,
    )
    await make_staff(db_session, email="customer.721@example.com", role=UserRole.CUSTOMER)
    await make_staff(db_session, email="pro.721@example.com", role=UserRole.PRO)

    response = await db_client.get(PATH, headers=headers)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    staff = {member["email"]: member for member in response.json()["staff"]}
    assert set(staff) == {
        ADMIN_EMAIL,
        "pending.721@example.com",
        "expired.721@example.com",
        "accepted.721@example.com",
        "revoked.721@example.com",
        "cli.721@example.com",
        "suspended.721@example.com",
    }
    assert {name: staff[f"{name}.721@example.com"]["invite"]["state"] for name in states} == {
        name: name for name in states
    }
    assert staff["accepted.721@example.com"]["invite"]["accepted_at"] is not None
    assert staff[ADMIN_EMAIL]["role"] == "admin"
    assert staff[ADMIN_EMAIL]["invite"] is None
    assert staff["cli.721@example.com"]["invite"] is None
    assert staff["cli.721@example.com"]["id"] == str(cli_agent)
    assert (
        staff["suspended.721@example.com"]["status"],
        staff["suspended.721@example.com"]["id"],
    ) == (
        "suspended",
        str(suspended),
    )
    assert set(staff["pending.721@example.com"]) == {
        "id",
        "first_name",
        "last_name",
        "email",
        "role",
        "status",
        "created_at",
        "invite",
        "password_state",  # #856: whose password the account holds
        "permissions",
    }
    created_at = [member["created_at"] for member in response.json()["staff"]]
    assert created_at == sorted(created_at)


# --- access and logs ---------------------------------------------------------------------------


@pytest.mark.parametrize("caller", ["agent", "customer", "pro", "nobody"])
async def test_only_admins_manage_staff(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender, caller: str
) -> None:
    agent_id = await make_staff(db_session, email=EMAIL, role=UserRole.AGENT)
    headers: dict[str, str] = {}
    if caller != "nobody":
        role = UserRole(caller)
        caller_id = await make_staff(db_session, email=f"{caller}.721@example.com", role=role)
        headers = headers_for(caller_id, role)
    before = (await count_users(db_session), len(await invites(db_session)))

    responses = [
        await db_client.post(PATH, json=body(email="new.721@example.com"), headers=headers),
        await db_client.post(f"{PATH}/{agent_id}/invite", headers=headers),
        await db_client.get(PATH, headers=headers),
    ]

    expected = (401, "invalid_token") if caller == "nobody" else (403, "forbidden")
    assert [(r.status_code, r.json()["error"]["code"]) for r in responses] == [expected] * 3
    assert (await count_users(db_session), len(await invites(db_session))) == before
    assert sender.sent == []


async def test_logs_carry_ids_only(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    headers, created, token = await invite_and_token(db_client, db_session, sender)
    await db_client.post(f"{PATH}/{created['id']}/invite", headers=headers)
    new_token = link_token(sender.sent[-1])
    await accept(db_client, token)  # the replaced link: refused
    await accept(db_client, new_token, PASSWORD)

    text_logged = logged(caplog).lower()

    for secret in (EMAIL, FIRST, LAST, token, new_token, PASSWORD, PANEL, ADMIN_EMAIL):
        assert secret.lower() not in text_logged, secret
    messages = {r.message for r in caplog.records}
    assert {
        "staff_invite_created",
        "staff_invite_resent",
        "staff_invite_accepted",
        "staff_invite_refused",
    } <= messages
    [refused] = [r for r in caplog.records if r.message == "staff_invite_refused"]
    assert getattr(refused, "reason", None) == "revoked"
    assert getattr(refused, "invite_id", None)


# --- real concurrency (committed sessions) -----------------------------------------------------


@pytest.fixture
async def committed_admin(
    committed: Committed, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, str]]:
    """An admin with real commits, and the audit writes recorded, not written (audit_log is
    append-only: a committed row could never be deleted). The rows are deleted afterwards."""

    async def recorded(self: AuditService, *args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(AuditService, "record", recorded)
    monkeypatch.setattr(AuditService, "record_staff_action", recorded)
    async with committed.sessions() as session:
        admin_id = await make_staff(session, email=committed.email)
    try:
        yield headers_for(admin_id, UserRole.ADMIN)
    finally:
        async with committed.sessions() as session:
            agents = select(User.id).where(User.email.like("%.721.concurrent@example.com"))
            await session.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(agents)))
            await session.execute(delete(StaffInvite).where(StaffInvite.user_id.in_(agents)))
            await session.execute(
                delete(StaffPermission).where(StaffPermission.user_id.in_(agents))
            )
            await session.execute(delete(User).where(User.id.in_(agents)))
            await session.execute(delete(AuditLog).where(AuditLog.actor_user_id == admin_id))
            await session.execute(delete(User).where(User.id == admin_id))
            await session.commit()


async def test_concurrent_creates_with_one_email_create_one(
    committed: Committed, committed_admin: dict[str, str], sender: FakeSender
) -> None:
    email = "same.721.concurrent@example.com"

    responses = await asyncio.gather(
        *(invite_agent(committed.client, committed_admin, email=email) for _ in range(3))
    )

    assert sorted(r.status_code for r in responses) == [201, 409, 409]
    async with committed.sessions() as session:
        assert (
            await session.scalar(select(func.count()).select_from(User).where(User.email == email))
            == 1
        )
        assert await session.scalar(select(func.count()).select_from(StaffInvite)) == 1
    assert len(sender.sent) == 1


async def test_concurrent_accepts_succeed_once(
    committed: Committed, committed_admin: dict[str, str], sender: FakeSender
) -> None:
    email = "race.721.concurrent@example.com"
    created = await invite_agent(committed.client, committed_admin, email=email)
    assert created.status_code == 201
    token = link_token(sender.sent[-1])
    passwords = [f"password number {n} for the race" for n in range(3)]

    responses = await asyncio.gather(
        *(accept(committed.client, token, password) for password in passwords)
    )

    assert sorted(r.status_code for r in responses) == [204, 400, 400]
    assert all(r.json() == INVALID_INVITE for r in responses if r.status_code == 400)
    winner = passwords[[r.status_code for r in responses].index(204)]
    assert (await login(committed.client, email, winner)).status_code == 200
    for password in passwords:
        if password != winner:
            assert (await login(committed.client, email, password)).status_code == 401
