"""The users rows an admin's new temporary password asks for (#856, PR #877), and a deactivation and
a reactivation (#722, #885), a permission turned on or off (#723) and an invite sent again (#721),
both since #952, on real commits.

The caller holds their own users row FOR SHARE from the admin check until the commit. An agent's
row is then taken FOR NO KEY UPDATE, which waits for any share lock on it. Taken for whoever was
named, before knowing who they are, it waited for the row of an account the request then
refused: another admin's row is share-locked by that admin's own requests, so two admins naming
each other, or one admin naming themselves in two requests, each held the row the other waited
for, Postgres ended one of them, and that request answered 500 where the 404 is promised.

So an account that is not an agent is refused on a plain read, its row never asked for (the
first two tests), and an agent's row is locked and read again, so that an agent who stops being
one meanwhile is refused too (the third) and the write still takes its turn (the last)."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select, update

from app.config import Settings
from app.integrations.email import get_email_sender
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction
from app.modules.auth import security
from app.modules.auth.models import RefreshToken
from app.modules.staff.models import StaffInvite, StaffPermission
from app.modules.staff.types import Permission
from app.modules.users.models import User
from app.modules.users.types import UserRole, UserStatus
from tests.conftest import LOCK_WAIT_DEADLINE_SECONDS, Committed, backend_pid, make_settings
from tests.job_world import headers_for
from tests.test_devices_api import wait_until_blocking
from tests.test_staff_deactivation_api import BACK_WITH, deactivate, reactivate
from tests.test_staff_invites_api import PANEL, PATH, FakeSender
from tests.test_staff_temporary_password_api import NEXT_TEMPORARY, NOT_FOUND, set_temporary

# Every account of this file, so that a run removes its own, and a stopped run's, and no other.
ADDRESSES: Final = "%.856.locks@example.com"
STORED_HASH: Final = "x"  # no password: a hash that is still there was not replaced


@dataclass(frozen=True)
class Change:
    """One of the changes an admin makes to an agent's account."""

    send: Callable[[httpx.AsyncClient, dict[str, str], object], Awaitable[httpx.Response]]
    starts_from: UserStatus = UserStatus.ACTIVE
    invited: bool = False  # whether it needs an invite that the agent has not accepted


async def turn_a_permission_on(
    client: httpx.AsyncClient, headers: dict[str, str], agent_id: object
) -> httpx.Response:
    url = f"{PATH}/{agent_id}/permissions/{Permission.MANAGE_REQUESTS.value}"
    return await client.put(url, headers=headers, json={"granted": True})


async def send_the_invite_again(
    client: httpx.AsyncClient, headers: dict[str, str], agent_id: object
) -> httpx.Response:
    return await client.post(f"{PATH}/{agent_id}/invite", headers=headers)


CHANGES: Final = {
    "set_password": Change(set_temporary),
    "deactivate": Change(deactivate),
    "reactivate": Change(reactivate, starts_from=UserStatus.SUSPENDED),
    "set_permission": Change(turn_a_permission_on),
    "resend_invite": Change(send_the_invite_again, invited=True),
}
EVERY_CHANGE: Final = pytest.mark.parametrize("change", CHANGES.values(), ids=list(CHANGES))


@pytest.fixture
def settings() -> Settings:
    return make_settings(panel_invite_url=PANEL)


@pytest.fixture(autouse=True)
def sender(app: FastAPI) -> Iterator[FakeSender]:
    """No email leaves this file, whatever a request does."""
    fake = FakeSender()
    app.dependency_overrides[get_email_sender] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_email_sender, None)


@dataclass(frozen=True)
class Staff:
    """Two active admins with real commits, and the audit rows their requests asked for."""

    admin_id: uuid.UUID
    admin: dict[str, str]
    other_admin_id: uuid.UUID
    other_admin: dict[str, str]
    audited: list[AuditAction]


@dataclass(frozen=True)
class Stored:
    """What a refused request must leave as it was."""

    role: UserRole
    status: UserStatus
    password_hash: str
    must_change_password: bool
    temp_password_expires_at: datetime | None
    live_sessions: int


async def an_account(
    committed: Committed,
    name: str,
    role: UserRole,
    status: UserStatus = UserStatus.ACTIVE,
) -> uuid.UUID:
    """A committed account with one live session."""
    now = datetime.now(UTC)
    async with committed.sessions() as session:
        user = User(
            email=f"{name}{ADDRESSES.removeprefix('%')}",
            password_hash=STORED_HASH,
            role=role,
            status=status,
            deleted_at=now if status is UserStatus.DELETED else None,
        )
        session.add(user)
        await session.flush()
        session.add(
            RefreshToken(
                user_id=user.id,
                family_id=uuid.uuid4(),
                token_hash=security.hash_refresh_token(security.new_refresh_token()),
                expires_at=now + timedelta(days=1),
            )
        )
        await session.commit()
        return user.id


async def an_agent_for(committed: Committed, staff: Staff, name: str, change: Change) -> uuid.UUID:
    """A committed agent whom `change` can be made to."""
    agent_id = await an_account(committed, name, UserRole.AGENT, change.starts_from)
    if change.invited:
        async with committed.sessions() as session:
            session.add(
                StaffInvite(
                    user_id=agent_id,
                    created_by=staff.admin_id,
                    token_hash=security.hash_refresh_token(security.new_refresh_token()),
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                )
            )
            await session.commit()
    return agent_id


async def stored(committed: Committed, user_id: uuid.UUID) -> Stored:
    async with committed.sessions() as session:
        user = (await session.scalars(select(User).where(User.id == user_id))).one()
        live = await session.scalar(
            select(func.count())
            .select_from(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        )
        return Stored(
            role=user.role,
            status=user.status,
            password_hash=user.password_hash,
            must_change_password=user.must_change_password,
            temp_password_expires_at=user.temp_password_expires_at,
            live_sessions=live or 0,
        )


async def remove_accounts(committed: Committed) -> None:
    async with committed.sessions() as session:
        ours = select(User.id).where(User.email.like(ADDRESSES))
        await session.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(ours)))
        await session.execute(delete(StaffInvite).where(StaffInvite.user_id.in_(ours)))
        await session.execute(delete(StaffPermission).where(StaffPermission.user_id.in_(ours)))
        await session.execute(delete(User).where(User.email.like(ADDRESSES)))
        await session.commit()


@pytest.fixture
async def staff(committed: Committed, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Staff]:
    """The audit writes are recorded, not written: audit_log is append-only, so a committed
    row could never be removed (as tests.test_staff_deactivation_api.committed_admin)."""
    audited: list[AuditAction] = []

    async def recorded(
        self: AuditService, operator: object, action: AuditAction, *args: object
    ) -> None:
        audited.append(action)

    monkeypatch.setattr(AuditService, "record", recorded)
    await remove_accounts(committed)  # what a stopped run left
    admin_id = await an_account(committed, "first-admin", UserRole.ADMIN)
    other_admin_id = await an_account(committed, "second-admin", UserRole.ADMIN)
    try:
        yield Staff(
            admin_id=admin_id,
            admin=headers_for(admin_id, UserRole.ADMIN),
            other_admin_id=other_admin_id,
            other_admin=headers_for(other_admin_id, UserRole.ADMIN),
            audited=audited,
        )
    finally:
        await remove_accounts(committed)


@dataclass(frozen=True)
class Outcome:
    response: httpx.Response
    waited: bool


async def requested_while_share_locked(
    committed: Committed, change: Change, headers: dict[str, str], target_id: uuid.UUID
) -> Outcome:
    """The request made while another transaction holds the target's users row FOR SHARE: the
    lock an admin's own request in flight holds on their account, and the one FOR NO KEY UPDATE
    waits for. `waited`: Postgres reported a backend waiting for that lock before the request
    answered. The lock is let go only after that is known, so a request that answered meanwhile
    never asked for the row's write lock."""
    answered = asyncio.Event()

    async def request() -> httpx.Response:
        try:
            return await change.send(committed.client, headers, target_id)
        finally:
            answered.set()

    async with committed.sessions() as holder:
        await holder.execute(select(User.id).where(User.id == target_id).with_for_update(read=True))
        pid = await backend_pid(holder)
        in_flight = asyncio.create_task(request())
        try:
            await wait_until_blocking(committed.sessions, holder=pid, or_until=answered)
            waited = not answered.is_set()
        finally:
            await holder.rollback()
            response = await in_flight
    return Outcome(response=response, waited=waited)


@EVERY_CHANGE
@pytest.mark.parametrize("target", ["self", "other_admin", "customer", "pro", "deleted_agent"])
async def test_an_account_that_is_not_an_agent_is_refused_without_its_row_being_asked_for(
    committed: Committed, staff: Staff, target: str, change: Change
) -> None:
    if target == "self":
        target_id = staff.admin_id
    elif target == "other_admin":
        target_id = staff.other_admin_id
    elif target == "deleted_agent":
        target_id = await an_account(committed, "gone", UserRole.AGENT, UserStatus.DELETED)
    else:
        role = {"customer": UserRole.CUSTOMER, "pro": UserRole.PRO}[target]
        target_id = await an_account(committed, target, role)
    before = await stored(committed, target_id)

    outcome = await requested_while_share_locked(committed, change, staff.admin, target_id)

    # Taking the row FOR NO KEY UPDATE first and refusing after, the request waits here.
    assert not outcome.waited, "the request waited for the row of an account it then refused"
    assert (outcome.response.status_code, outcome.response.json()) == (404, NOT_FOUND)
    assert await stored(committed, target_id) == before
    assert staff.audited == []


@EVERY_CHANGE
@pytest.mark.parametrize("named", ["each_other", "themselves_twice"])
async def test_admins_who_each_hold_the_row_the_other_names_are_both_refused(
    committed: Committed, staff: Staff, named: str, change: Change
) -> None:
    # The order that deadlocked: each request holds its caller's row FOR SHARE (the admin
    # check), then both go on. Asking for the named row FOR NO KEY UPDATE, each waits for the
    # other's share lock; Postgres ends one after deadlock_timeout and that request answers 500.
    requests = (
        [(staff.admin, staff.other_admin_id), (staff.other_admin, staff.admin_id)]
        if named == "each_other"
        else [(staff.admin, staff.admin_id), (staff.admin, staff.admin_id)]
    )
    before = [await stored(committed, target_id) for _, target_id in requests]
    active_admin = AuditService.active_admin
    both_hold_their_row = asyncio.Barrier(2)

    async def active_admin_then_meet(self: AuditService, user_id: uuid.UUID) -> bool:
        allowed = await active_admin(self, user_id)  # the caller's row, share-locked from here
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await both_hold_their_row.wait()
        return allowed

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(AuditService, "active_admin", active_admin_then_meet)
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            responses = await asyncio.gather(
                *(
                    change.send(committed.client, headers, target_id)
                    for headers, target_id in requests
                )
            )

    answers: list[tuple[int, Any]] = [
        (response.status_code, response.json()) for response in responses
    ]
    assert answers == [(404, NOT_FOUND), (404, NOT_FOUND)]
    assert [await stored(committed, target_id) for _, target_id in requests] == before
    assert staff.audited == []


@EVERY_CHANGE
@pytest.mark.parametrize("became", ["promoted", "deleted"])
async def test_an_agent_who_stops_being_one_while_the_request_waits_for_their_row_is_refused(
    committed: Committed, staff: Staff, became: str, change: Change
) -> None:
    # The plain read sees an agent: the change is not committed yet. The request then waits
    # for the row, which the change holds, and reads it again once it has it: no longer an
    # agent, so the same 404, and nothing written. Decided on the plain read alone, or without
    # the lock, the request writes a temporary password on an admin's or a deleted account.
    agent_id = await an_agent_for(committed, staff, "was-an-agent", change)
    values: dict[str, Any] = (
        {"role": UserRole.ADMIN}
        if became == "promoted"
        else {"status": UserStatus.DELETED, "deleted_at": datetime.now(UTC)}
    )
    answered = asyncio.Event()

    async def request() -> httpx.Response:
        try:
            return await change.send(committed.client, staff.admin, agent_id)
        finally:
            answered.set()

    async with committed.sessions() as changing:
        await changing.execute(update(User).where(User.id == agent_id).values(**values))
        pid = await backend_pid(changing)
        in_flight = asyncio.create_task(request())
        try:
            await wait_until_blocking(committed.sessions, holder=pid, or_until=answered)
            waited = not answered.is_set()
            await changing.commit()
        finally:
            await changing.rollback()
            response = await in_flight

    assert waited, "the request did not wait for the agent's row"
    assert (response.status_code, response.json()) == (404, NOT_FOUND)
    after = await stored(committed, agent_id)
    assert (after.role, after.status) == (
        (UserRole.ADMIN, change.starts_from)
        if became == "promoted"
        else (UserRole.AGENT, UserStatus.DELETED)
    )
    assert (after.password_hash, after.must_change_password) == (STORED_HASH, False)
    assert after.temp_password_expires_at is None
    assert after.live_sessions == 1
    assert staff.audited == []


@pytest.mark.parametrize(
    ("change", "password", "audited"),
    [
        (CHANGES["set_password"], NEXT_TEMPORARY, AuditAction.STAFF_SET_TEMPORARY_PASSWORD),
        (CHANGES["reactivate"], BACK_WITH, AuditAction.STAFF_REACTIVATE),
    ],
    ids=["set_password", "reactivate"],
)
async def test_an_agents_row_is_still_waited_for_and_the_password_then_set(
    committed: Committed, staff: Staff, change: Change, password: str, audited: AuditAction
) -> None:
    agent_id = await an_account(committed, "agent", UserRole.AGENT, change.starts_from)

    outcome = await requested_while_share_locked(committed, change, staff.admin, agent_id)

    assert outcome.waited, "the agent's password was written without waiting for their row"
    assert outcome.response.is_success, outcome.response.text
    after = await stored(committed, agent_id)
    assert security.verify_password(after.password_hash, password)
    assert after.must_change_password is True
    assert after.temp_password_expires_at is not None
    assert after.live_sessions == 0
    assert (after.role, after.status) == (UserRole.AGENT, UserStatus.ACTIVE)
    assert staff.audited == [audited]


@pytest.mark.parametrize(
    ("change", "audited"),
    [
        (CHANGES["set_permission"], AuditAction.STAFF_SET_PERMISSION),
        (CHANGES["resend_invite"], AuditAction.STAFF_INVITE_RESEND),
    ],
    ids=["set_permission", "resend_invite"],
)
async def test_an_agents_row_is_still_waited_for_and_the_change_then_made(
    committed: Committed, staff: Staff, change: Change, audited: AuditAction
) -> None:
    agent_id = await an_agent_for(committed, staff, "agent", change)

    outcome = await requested_while_share_locked(committed, change, staff.admin, agent_id)

    assert outcome.waited, "the change was made without waiting for the agent's row"
    assert outcome.response.is_success, outcome.response.text
    assert staff.audited == [audited]
