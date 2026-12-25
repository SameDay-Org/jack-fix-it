"""Staff deactivation (#722): an admin deactivates and reactivates a BDC agent
(POST /v1/admin/agents/{id}/deactivate and /reactivate), and a pending invitee is left out of the
assignee list (GET /v1/admin/staff). The new password a reactivation takes (#885) is in
tests/test_staff_reactivation_api.py."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.email import get_email_sender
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
from tests.test_staff_invites_api import (
    ADMIN_EMAIL,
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
    invite_agent,
    invite_and_token,
    invites,
    link_token,
    login,
    user_by_email,
)

REASON: Final = "Left the team, wrong address on the invite."
PANEL_ROUTE: Final = "/v1/admin/staff"  # any route an agent may call
# A fixture value only: what the admin types when an agent is reactivated.
BACK_WITH: Final = "temporary phrase back 885"


@pytest.fixture
def settings() -> Settings:
    return make_settings(panel_invite_url=PANEL)


@pytest.fixture
def sender(app: FastAPI) -> Iterator[FakeSender]:
    fake = FakeSender()
    app.dependency_overrides[get_email_sender] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_email_sender, None)


async def deactivate(
    client: httpx.AsyncClient, headers: dict[str, str], agent_id: object, **body: Any
) -> httpx.Response:
    return await client.post(f"{PATH}/{agent_id}/deactivate", headers=headers, json=body or None)


async def reactivate(
    client: httpx.AsyncClient, headers: dict[str, str], agent_id: object, **body: Any
) -> httpx.Response:
    """With BACK_WITH as the new password, unless `temporary_password` is another value; `...`
    leaves a member out."""
    values = {"temporary_password": BACK_WITH, **body}
    return await client.post(
        f"{PATH}/{agent_id}/reactivate",
        # Serialized here: httpx refuses lone surrogates, a raw client does not.
        content=json.dumps({key: value for key, value in values.items() if value is not ...}),
        headers={**headers, "Content-Type": "application/json"},
    )


async def signed_in_agent(
    client: httpx.AsyncClient, session: AsyncSession, sender: FakeSender
) -> tuple[dict[str, str], uuid.UUID, dict[str, Any]]:
    """An admin, and an invited agent who accepted and signed in: the admin's headers, the
    agent's id and the login body (access and refresh token)."""
    headers, created, token = await invite_and_token(client, session, sender)
    assert (await accept(client, token)).status_code == 204
    signed_in = await login(client, EMAIL, PASSWORD)
    assert signed_in.status_code == 200
    return headers, uuid.UUID(created["id"]), signed_in.json()


async def admin_id(session: AsyncSession) -> uuid.UUID:
    account = await user_by_email(session, ADMIN_EMAIL)
    assert account is not None
    return account.id


def bearer(login_body: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {login_body['access_token']}"}


async def deactivated_then_active_as_before_885(
    client: httpx.AsyncClient, session: AsyncSession, headers: dict[str, str], agent_id: object
) -> None:
    """Deactivated, then active again as a reactivation left an account before #885: with the
    status changed and nothing else."""
    assert (await deactivate(client, headers, agent_id)).status_code == 200
    await session.execute(update(User).where(User.id == agent_id).values(status=UserStatus.ACTIVE))
    await session.commit()


async def status_of(session: AsyncSession, user_id: uuid.UUID) -> UserStatus:
    row = await session.scalar(
        select(User.status).where(User.id == user_id).execution_options(populate_existing=True)
    )
    assert row is not None
    return row


# --- deactivate --------------------------------------------------------------------------------


async def test_deactivating_an_agent_ends_everything_they_had(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id, session_body = await signed_in_agent(db_client, db_session, sender)
    assert (await db_client.get(PANEL_ROUTE, headers=bearer(session_body))).status_code == 200

    response = await deactivate(db_client, headers, agent_id, reason=f"  {REASON}  ")

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    member = response.json()
    assert (member["id"], member["email"], member["role"], member["status"]) == (
        str(agent_id),
        EMAIL,
        "agent",
        "suspended",
    )
    assert (member["first_name"], member["last_name"]) == (FIRST, LAST)
    assert member["invite"]["state"] == "accepted"
    assert await status_of(db_session, agent_id) is UserStatus.SUSPENDED
    # Read before the refresh below: one that finds a suspended account ends its session too.
    tokens = (
        await db_session.scalars(
            select(RefreshToken)
            .where(RefreshToken.user_id == agent_id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert tokens
    assert all(token.revoked_at is not None for token in tokens)
    # The access token fails at the next request, the refresh token at once, the login says why.
    stale = await db_client.get(PANEL_ROUTE, headers=bearer(session_body))
    assert (stale.status_code, stale.json()["error"]["code"]) == (401, "invalid_token")
    refreshed = await db_client.post(
        "/v1/auth/refresh", json={"refresh_token": session_body["refresh_token"]}
    )
    assert refreshed.status_code == 401
    blocked = await login(db_client, EMAIL, PASSWORD)
    assert (blocked.status_code, blocked.json()["error"]["code"]) == (403, "account_suspended")
    [row] = [r for r in await audit_rows(db_session) if r.action == "staff.deactivate"]
    assert (row.actor_user_id, row.entity_type, row.entity_id) == (
        await admin_id(db_session),
        "user",
        agent_id,
    )
    assert row.reason == REASON
    assert row.before == {"status": "active"}
    assert row.after == {"status": "suspended", "revoked_invite_id": None}


async def test_deactivating_kills_the_invite_link(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, created, token = await invite_and_token(db_client, db_session, sender)
    agent_id = uuid.UUID(created["id"])
    [open_invite] = await invites(db_session)

    response = await deactivate(db_client, headers, agent_id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "suspended"
    assert response.json()["invite"]["state"] == "revoked"
    [revoked] = await invites(db_session)
    assert revoked.id == open_invite.id
    assert revoked.revoked_at is not None
    assert revoked.accepted_at is None
    refused = await accept(db_client, token)
    assert (refused.status_code, refused.json()) == (400, INVALID_INVITE)
    [row] = [r for r in await audit_rows(db_session) if r.action == "staff.deactivate"]
    assert row.reason is None
    assert row.after == {"status": "suspended", "revoked_invite_id": str(open_invite.id)}


async def test_deactivating_twice_is_409_and_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id, _ = await signed_in_agent(db_client, db_session, sender)
    assert (await deactivate(db_client, headers, agent_id)).status_code == 200
    written = len(await audit_rows(db_session))

    again = await deactivate(db_client, headers, agent_id, reason="again")

    assert (again.status_code, again.json()["error"]["code"]) == (409, "agent_already_inactive")
    assert len(await audit_rows(db_session)) == written
    assert await status_of(db_session, agent_id) is UserStatus.SUSPENDED


async def test_a_deactivated_agent_cannot_be_sent_an_invite(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, created, _ = await invite_and_token(db_client, db_session, sender)
    assert (await deactivate(db_client, headers, created["id"])).status_code == 200

    response = await db_client.post(f"{PATH}/{created['id']}/invite", headers=headers)

    assert (response.status_code, response.json()["error"]["code"]) == (409, "agent_inactive")


# --- reactivate --------------------------------------------------------------------------------


async def test_reactivating_restores_the_account_and_no_session(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id, session_body = await signed_in_agent(db_client, db_session, sender)
    assert (await deactivate(db_client, headers, agent_id)).status_code == 200

    response = await reactivate(db_client, headers, agent_id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "active"
    assert response.json()["invite"]["state"] == "accepted"
    assert await status_of(db_session, agent_id) is UserStatus.ACTIVE
    # Nothing of the old sessions comes back; the agent signs in again.
    assert (await db_client.get(PANEL_ROUTE, headers=bearer(session_body))).status_code == 401
    assert (
        await db_client.post(
            "/v1/auth/refresh", json={"refresh_token": session_body["refresh_token"]}
        )
    ).status_code == 401
    assert (await login(db_client, EMAIL, BACK_WITH)).status_code == 200


async def test_reactivating_an_active_agent_is_409_and_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id, _ = await signed_in_agent(db_client, db_session, sender)
    written = len(await audit_rows(db_session))

    response = await reactivate(db_client, headers, agent_id)

    assert (response.status_code, response.json()["error"]["code"]) == (409, "agent_already_active")
    assert len(await audit_rows(db_session)) == written


async def test_a_reactivated_agent_who_never_accepted_signs_in_with_the_new_password(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, created, token = await invite_and_token(db_client, db_session, sender)
    agent_id = uuid.UUID(created["id"])
    assert (await deactivate(db_client, headers, agent_id)).status_code == 200

    reactivated = await reactivate(db_client, headers, agent_id)

    # An account with a password now, as when an admin sets one (#856): the invite is gone, so
    # its link is dead and it is not sent again, and the agent is a member of the team.
    assert reactivated.status_code == 200, reactivated.text
    assert reactivated.json()["invite"] is None
    assert await invites(db_session) == []
    assert (await accept(db_client, token)).status_code == 400
    resent = await db_client.post(f"{PATH}/{agent_id}/invite", headers=headers)
    assert (resent.status_code, resent.json()["error"]["code"]) == (409, "invite_not_pending")
    assert (await login(db_client, EMAIL, BACK_WITH)).status_code == 200
    listed = (await db_client.get(PANEL_ROUTE, headers=headers)).json()["staff"]
    assert str(agent_id) in {member["id"] for member in listed}
    [row] = [r for r in await audit_rows(db_session) if r.action == "staff.reactivate"]
    assert (row.before["open_invite_id"], row.after["removed_invites"]) == (None, 1)


async def test_an_agent_reactivated_before_885_who_never_accepted_gets_a_new_link(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """Such a reactivation only made the account active: its dead invite is still there."""
    headers, created, old_token = await invite_and_token(db_client, db_session, sender)
    agent_id = uuid.UUID(created["id"])
    await deactivated_then_active_as_before_885(db_client, db_session, headers, agent_id)
    # The old link is dead, and nobody can sign in yet.
    assert (await accept(db_client, old_token)).status_code == 400
    assert (await login(db_client, EMAIL, PASSWORD)).status_code == 401

    resent = await db_client.post(f"{PATH}/{agent_id}/invite", headers=headers)

    assert resent.status_code == 200, resent.text
    assert resent.json()["invite"]["state"] == "pending"
    new_token = link_token(sender.sent[-1])
    assert new_token != old_token
    assert (await accept(db_client, new_token)).status_code == 204
    assert (await login(db_client, EMAIL, PASSWORD)).status_code == 200


# --- who and what -------------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["deactivate", "reactivate"])
@pytest.mark.parametrize("target", ["unknown", "customer", "pro", "other_admin", "self"])
async def test_the_target_must_be_an_agent(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    action: str,
    target: str,
) -> None:
    headers = await admin(db_session)
    target_id = uuid.uuid4()
    if target == "self":
        target_id = await admin_id(db_session)
    elif target != "unknown":
        role = UserRole.ADMIN if target == "other_admin" else UserRole(target)
        target_id = await make_staff(db_session, email=f"{target}.722@example.com", role=role)
    written = len(await audit_rows(db_session))
    change = deactivate if action == "deactivate" else reactivate

    response = await change(db_client, headers, target_id)

    assert (response.status_code, response.json()["error"]["code"]) == (404, "not_found")
    assert len(await audit_rows(db_session)) == written
    if target != "unknown":
        assert await status_of(db_session, target_id) is UserStatus.ACTIVE


@pytest.mark.parametrize("action", ["deactivate", "reactivate"])
@pytest.mark.parametrize("caller", ["agent", "customer", "pro", "nobody"])
async def test_only_admins_change_an_agents_status(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    action: str,
    caller: str,
) -> None:
    agent_id = await make_staff(db_session, email=EMAIL, role=UserRole.AGENT)
    headers: dict[str, str] = {}
    if caller != "nobody":
        role = UserRole(caller)
        caller_id = await make_staff(db_session, email=f"{caller}.722@example.com", role=role)
        headers = headers_for(caller_id, role)

    change = deactivate if action == "deactivate" else reactivate

    response = await change(db_client, headers, agent_id)

    expected = (401, "invalid_token") if caller == "nobody" else (403, "forbidden")
    assert (response.status_code, response.json()["error"]["code"]) == expected
    assert await status_of(db_session, agent_id) is UserStatus.ACTIVE
    assert await audit_rows(db_session) == []


@pytest.mark.parametrize(
    "payload",
    [
        {"reason": "x" * 501},
        {"reason": ""},
        {"reason": "   "},
        {"reason": "bad\x00nul"},
        {"reason": 5},
        {"reason": REASON, "status": "active"},
    ],
    ids=["too_long", "empty", "blank", "nul", "not_text", "extra_field"],
)
async def test_an_invalid_reason_is_422_and_changes_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    payload: dict[str, Any],
) -> None:
    headers, agent_id, _ = await signed_in_agent(db_client, db_session, sender)
    written = len(await audit_rows(db_session))

    response = await deactivate(db_client, headers, agent_id, **payload)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "validation_error")
    assert await status_of(db_session, agent_id) is UserStatus.ACTIVE
    assert len(await audit_rows(db_session)) == written


async def test_a_reason_of_exactly_500_characters_is_kept(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id, _ = await signed_in_agent(db_client, db_session, sender)

    response = await deactivate(db_client, headers, agent_id, reason="é" * 500)

    assert response.status_code == 200
    [row] = [r for r in await audit_rows(db_session) if r.action == "staff.deactivate"]
    assert row.reason == "é" * 500


@pytest.mark.parametrize("how", ["active_admin_false", "record_refuses"])
async def test_an_admin_demoted_meanwhile_changes_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    headers, agent_id, _ = await signed_in_agent(db_client, db_session, sender)
    written = len(await audit_rows(db_session))
    if how == "active_admin_false":

        async def demoted(self: AuditService, user_id: uuid.UUID) -> bool:
            return False

        monkeypatch.setattr(AuditService, "active_admin", demoted)
    else:

        async def refuses(self: AuditService, *args: object, **kwargs: object) -> None:
            raise OperatorNotAdminError

        monkeypatch.setattr(AuditService, "record", refuses)

    response = await deactivate(db_client, headers, agent_id)
    await db_session.rollback()

    assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")
    assert await status_of(db_session, agent_id) is UserStatus.ACTIVE
    assert len(await audit_rows(db_session)) == written


async def test_the_team_list_shows_the_deactivation(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id, _ = await signed_in_agent(db_client, db_session, sender)
    await deactivate(db_client, headers, agent_id)

    staff = {m["email"]: m for m in (await db_client.get(PATH, headers=headers)).json()["staff"]}

    assert staff[EMAIL]["status"] == "suspended"
    assert staff[EMAIL]["invite"]["state"] == "accepted"


async def test_logs_carry_ids_only(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    headers, agent_id, _ = await signed_in_agent(db_client, db_session, sender)
    await deactivate(db_client, headers, agent_id, reason=REASON)
    await reactivate(db_client, headers, agent_id, reason=REASON)

    text_logged = JsonFormatter()
    lines = "\n".join(text_logged.format(record) for record in caplog.records).lower()

    for secret in (EMAIL, FIRST, LAST, PASSWORD, BACK_WITH, REASON, ADMIN_EMAIL):
        assert secret.lower() not in lines, secret
    assert {"staff_deactivated", "staff_reactivated"} <= {r.message for r in caplog.records}


# --- the assignee list leaves out agents who never accepted -------------------------------------


async def test_the_assignee_list_leaves_out_pending_invitees(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers = await admin(db_session)
    accepted = await invite_agent(db_client, headers, email="accepted.722@example.com")
    assert (await accept(db_client, link_token(sender.sent[-1]))).status_code == 204
    pending = await invite_agent(db_client, headers, email="pending.722@example.com")
    expired = await invite_agent(db_client, headers, email="expired.722@example.com")
    await db_session.execute(
        text(
            "UPDATE staff_invites SET created_at = created_at - interval '5 days', "
            "expires_at = expires_at - interval '4 days' WHERE user_id = :u"
        ),
        {"u": expired.json()["id"]},
    )
    revoked = await invite_agent(db_client, headers, email="revoked.722@example.com")
    await deactivated_then_active_as_before_885(
        db_client, db_session, headers, revoked.json()["id"]
    )
    cli_agent = await make_staff(db_session, email="cli.722@example.com", role=UserRole.AGENT)
    await db_session.commit()

    response = await db_client.get(PANEL_ROUTE, headers=headers)

    assert response.status_code == 200
    listed = {member["id"] for member in response.json()["staff"]}
    assert str(cli_agent) in listed
    assert accepted.json()["id"] in listed
    assert str(await admin_id(db_session)) in listed
    # Never accepted, whatever the state of the invite: pending, expired, revoked.
    assert not {pending.json()["id"], expired.json()["id"], revoked.json()["id"]} & listed
    assert len(listed) == 3  # the admin, the accepted agent, the CLI agent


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
            agents = select(User.id).where(User.email.like("%.722.concurrent@example.com"))
            await session.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(agents)))
            await session.execute(delete(StaffInvite).where(StaffInvite.user_id.in_(agents)))
            await session.execute(
                delete(StaffPermission).where(StaffPermission.user_id.in_(agents))
            )
            await session.execute(delete(User).where(User.id.in_(agents)))
            await session.execute(delete(AuditLog).where(AuditLog.actor_user_id == admin_id))
            await session.execute(delete(User).where(User.id == admin_id))
            await session.commit()


async def test_concurrent_deactivations_succeed_once(
    committed: Committed, committed_admin: dict[str, str], sender: FakeSender
) -> None:
    email = "race.722.concurrent@example.com"
    created = await invite_agent(committed.client, committed_admin, email=email)
    assert created.status_code == 201
    agent_id = created.json()["id"]

    responses = await asyncio.gather(
        *(deactivate(committed.client, committed_admin, agent_id) for _ in range(3))
    )

    assert sorted(r.status_code for r in responses) == [200, 409, 409]
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {
        "agent_already_inactive"
    }
    async with committed.sessions() as session:
        assert (
            await session.scalar(select(User.status).where(User.email == email))
            is UserStatus.SUSPENDED
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(StaffInvite)
                .where(StaffInvite.revoked_at.is_not(None))
            )
            == 1
        )


async def test_an_accept_racing_a_deactivation_ends_with_a_suspended_agent_and_no_session(
    committed: Committed, committed_admin: dict[str, str], sender: FakeSender
) -> None:
    email = "accept.722.concurrent@example.com"
    created = await invite_agent(committed.client, committed_admin, email=email)
    assert created.status_code == 201
    token = link_token(sender.sent[-1])

    accepted, deactivated = await asyncio.gather(
        accept(committed.client, token),
        deactivate(committed.client, committed_admin, created.json()["id"]),
    )

    assert deactivated.status_code == 200
    assert accepted.status_code in (204, 400)
    blocked = await login(committed.client, email, PASSWORD)
    assert blocked.status_code in (401, 403)
    async with committed.sessions() as session:
        assert (
            await session.scalar(select(User.status).where(User.email == email))
            is UserStatus.SUSPENDED
        )
        live = await session.scalar(
            select(func.count())
            .select_from(RefreshToken)
            .where(
                RefreshToken.user_id == uuid.UUID(created.json()["id"]),
                RefreshToken.revoked_at.is_(None),
            )
        )
        assert live == 0
