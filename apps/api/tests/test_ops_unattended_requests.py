"""Open requests held by someone who cannot work them (#909): POST
/v1/admin/requests/release-unattended lets go of them all.

An agent keeps the requests they hold when an admin turns their manage_requests off or
deactivates them. The home card that counts these is in tests/test_admin_home_api.py, who may
call the route in tests/test_staff_route_permissions.py. The tests on real commits record the
audit writes instead of writing them: audit_log is append-only.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.addresses.models import Address
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction, AuditEntity
from app.modules.ops import service as ops_service
from app.modules.requests.models import RequestOrigin, RequestStatus, ServiceRequest
from app.modules.staff.types import ALL_PERMISSIONS, Permission
from app.modules.users.models import User
from app.modules.users.types import UserRole, UserStatus
from tests.audit_helpers import AuditRow, audit_rows
from tests.conftest import LOCK_WAIT_DEADLINE_SECONDS, Committed
from tests.job_world import JobWorld, Party, _user, headers_for
from tests.staff_helpers import grant, revoke_all
from tests.test_ops_actions_api import invited_staff
from tests.test_ops_queue_api import BASE, FORBIDDEN, make_request, minutes, storage, world

__all__ = ["storage", "world"]  # fixtures, used by name

PATH: Final = f"{BASE}/release-unattended"
OPEN: Final = (
    RequestStatus.RECEIVED,
    RequestStatus.REVIEWING,
    RequestStatus.FINDING_PRO,
    RequestStatus.QUOTE_READY,
)


async def release(client: httpx.AsyncClient, staff: Party) -> httpx.Response:
    return await client.post(PATH, headers=staff.headers)


async def holders(session: AsyncSession) -> dict[uuid.UUID, uuid.UUID | None]:
    """Who holds each request, as last written."""
    rows = await session.execute(select(ServiceRequest.id, ServiceRequest.assigned_agent_id))
    return {request_id: holder for request_id, holder in rows}


async def cannot_work(session: AsyncSession, admin: Party) -> dict[str, uuid.UUID]:
    """Everyone who can hold a request and do nothing with it."""
    without = await _user(session, UserRole.AGENT)
    await revoke_all(session, without.id)
    await grant(session, without.id, permissions=ALL_PERMISSIONS - {Permission.MANAGE_REQUESTS})
    deactivated = await _user(session, UserRole.AGENT, status=UserStatus.SUSPENDED)
    invitee = await invited_staff(session, admin.id, "pending")
    left_the_team = await _user(session, UserRole.CUSTOMER)
    suspended_admin = await _user(session, UserRole.ADMIN, status=UserStatus.SUSPENDED)
    return {
        "without the permission": without.id,
        "deactivated": deactivated.id,
        "never accepted the invite": invitee.id,
        "not staff any more": left_the_team.id,
        "a suspended admin": suspended_admin.id,
    }


async def test_an_admin_lets_go_of_every_open_request_nobody_can_work(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """Every open status and every such holder, each audited with who held it. A request held by
    who can work it, held by nobody or past open keeps its holder; and what was let go of is
    there for an agent to claim."""
    idle = await cannot_work(db_session, world.admin)
    without = idle["without the permission"]
    unattended = {
        (await make_request(db_session, world, status, assigned_agent_id=without)).id: without
        for status in OPEN
    }
    for name, holder in idle.items():
        if name != "without the permission":
            request = await make_request(db_session, world, assigned_agent_id=holder)
            unattended[request.id] = holder
    kept = {
        (await make_request(db_session, world, status, assigned_agent_id=holder)).id: holder
        for status, holder in (
            (RequestStatus.RECEIVED, world.agent.id),
            (RequestStatus.QUOTE_READY, world.agent.id),
            (RequestStatus.RECEIVED, world.admin.id),
            (RequestStatus.RECEIVED, None),
            (RequestStatus.ACCEPTED, without),
            (RequestStatus.EXPIRED, without),
            (RequestStatus.CANCELLED, without),
        )
    }
    await db_session.commit()

    response = await release(db_client, world.admin)

    assert (response.status_code, response.json()) == (200, {"released": len(unattended)})
    assert response.headers["cache-control"] == "no-store"
    assert await holders(db_session) == {**dict.fromkeys(unattended), **kept}
    rows = await audit_rows(db_session)
    assert sorted(rows, key=lambda row: row.entity_id) == [
        AuditRow(
            actor_user_id=world.admin.id,
            action="service_request.release",
            entity_type="service_request",
            entity_id=request_id,
            before={"assigned_agent_id": str(holder)},
            after={"assigned_agent_id": None},
            reason=None,
        )
        for request_id, holder in sorted(unattended.items())
    ]
    # Nothing is left to let go of, and nothing more is audited.
    again = await release(db_client, world.admin)
    assert (again.status_code, again.json()) == (200, {"released": 0})
    assert await audit_rows(db_session) == rows
    first = next(iter(unattended))
    claimed = await db_client.post(f"{BASE}/{first}/claim", headers=world.agent.headers)
    assert claimed.status_code == 200, claimed.text


async def test_a_call_lets_go_of_a_batch_the_oldest_first(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One transaction never locks and audits a whole backlog: the next call takes the rest."""
    monkeypatch.setattr(ops_service, "UNATTENDED_BATCH", 2)
    agent = await _user(db_session, UserRole.AGENT, status=UserStatus.SUSPENDED)
    newest, oldest, middle = [
        (await make_request(db_session, world, age=minutes(age), assigned_agent_id=agent.id)).id
        for age in (1, 3, 2)
    ]
    await db_session.commit()

    one = await release(db_client, world.admin)
    after_one = await holders(db_session)
    two = await release(db_client, world.admin)

    assert (one.json(), two.json()) == ({"released": 2}, {"released": 1})
    assert after_one == {oldest: None, middle: None, newest: agent.id}
    assert set((await holders(db_session)).values()) == {None}


async def test_an_admin_demoted_since_the_routes_check_lets_go_of_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = await _user(db_session, UserRole.AGENT, status=UserStatus.SUSPENDED)
    request_id = (await make_request(db_session, world, assigned_agent_id=agent.id)).id
    await db_session.commit()
    is_admin = AuditService.active_admin

    async def demoted_first(self: AuditService, user_id: uuid.UUID) -> bool:
        await db_session.execute(
            update(User).where(User.id == world.admin.id).values(role=UserRole.AGENT)
        )
        return await is_admin(self, user_id)

    monkeypatch.setattr(AuditService, "active_admin", demoted_first)

    response = await release(db_client, world.admin)

    assert (response.status_code, response.json()) == (403, FORBIDDEN)
    assert await holders(db_session) == {request_id: agent.id}
    assert await audit_rows(db_session) == []


# --- On real commits --------------------------------------------------------------------------


@dataclass
class Scene:
    """Committed: two admins, and two requests held by an agent with no permission. `audited`
    holds the audit rows asked for (none is written)."""

    client: httpx.AsyncClient
    sessions: async_sessionmaker[AsyncSession]
    admin: Party
    other_admin: Party
    agent_id: uuid.UUID
    older: uuid.UUID
    newer: uuid.UUID
    audited: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)

    async def held_by(self) -> dict[uuid.UUID, uuid.UUID | None]:
        statement = select(ServiceRequest.id, ServiceRequest.assigned_agent_id).where(
            ServiceRequest.id.in_((self.older, self.newer))
        )
        async with self.sessions() as session:
            return {request_id: holder for request_id, holder in await session.execute(statement)}


@pytest.fixture
async def scene(committed: Committed, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Scene]:
    audited: list[tuple[uuid.UUID, uuid.UUID]] = []

    async def no_row(
        self: AuditService,
        actor_id: uuid.UUID,
        action: AuditAction,
        entity: AuditEntity,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        assert action is AuditAction.REQUEST_RELEASE
        audited.append((actor_id, entity.id))

    monkeypatch.setattr(AuditService, "record_staff_action", no_row)
    tag = uuid.uuid4().hex[:8]
    async with committed.sessions() as session:
        customer = User(email=committed.email, password_hash="x", role=UserRole.CUSTOMER)
        members = [
            User(email=f"u909-{tag}-{n}@x.com", password_hash="x", role=role)
            for n, role in enumerate((UserRole.ADMIN, UserRole.ADMIN, UserRole.AGENT))
        ]
        session.add_all([customer, *members])
        await session.flush()
        admin, other_admin, agent = members
        address = Address(
            user_id=customer.id, line1="1 Idle Road", city="Orlando", state="FL", zip_code="32801"
        )
        session.add(address)
        await session.flush()
        now = datetime.now(UTC)
        older, newer = (
            ServiceRequest(
                customer_id=customer.id,
                address_id=address.id,
                description="unattended",
                origin=RequestOrigin.APP,
                assigned_agent_id=agent.id,
                created_at=now - timedelta(hours=hours),
            )
            for hours in (2, 1)
        )
        session.add_all([older, newer])
        await session.commit()
    try:
        yield Scene(
            committed.client,
            committed.sessions,
            Party(admin.id, headers_for(admin.id, UserRole.ADMIN)),
            Party(other_admin.id, headers_for(other_admin.id, UserRole.ADMIN)),
            agent.id,
            older.id,
            newer.id,
            audited,
        )
    finally:
        async with committed.sessions() as session:
            await session.execute(
                delete(ServiceRequest).where(ServiceRequest.customer_id == customer.id)
            )
            await session.execute(delete(Address).where(Address.id == address.id))
            await revoke_all(session, *(member.id for member in members))
            await session.execute(delete(User).where(User.id.in_([m.id for m in members])))
            await session.commit()


async def test_a_request_something_is_being_added_to_is_let_go_of(scene: Scene) -> None:
    """A row that refers to it (a quote, a note) holds its key alone, which this never touches."""
    async with scene.sessions() as other:
        await other.execute(
            select(ServiceRequest.id)
            .where(ServiceRequest.id == scene.older)
            .with_for_update(key_share=True, read=True)
        )
        response = await release(scene.client, scene.admin)
        await other.rollback()

    assert (response.status_code, response.json()) == (200, {"released": 2})


async def test_a_request_someone_is_acting_on_is_left_and_not_waited_for(scene: Scene) -> None:
    """Another transaction holds the older one, as an action on it or its customer's account
    deletion would. The call answers while it is still held, so it can never be part of a
    deadlock, and the next call takes what was left."""
    async with scene.sessions() as other:
        await other.execute(
            select(ServiceRequest.id).where(ServiceRequest.id == scene.older).with_for_update()
        )
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            response = await release(scene.client, scene.admin)
        assert (response.status_code, response.json()) == (200, {"released": 1})
        assert await scene.held_by() == {scene.older: scene.agent_id, scene.newer: None}
        await other.rollback()

    rest = await release(scene.client, scene.admin)

    assert (rest.status_code, rest.json()) == (200, {"released": 1})
    assert await scene.held_by() == {scene.older: None, scene.newer: None}
    assert scene.audited == [(scene.admin.id, scene.newer), (scene.admin.id, scene.older)]


async def test_two_admins_at_once_let_go_of_each_request_once(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first has written and not committed: the second finds both taken and says 0. Each
    request has one audit row, the first admin's."""
    record = AuditService.record_staff_action
    writing, second_answered = asyncio.Event(), asyncio.Event()

    async def record_then_wait(self: AuditService, *args: Any, **kwargs: Any) -> None:
        await record(self, *args, **kwargs)
        writing.set()
        await second_answered.wait()

    monkeypatch.setattr(AuditService, "record_staff_action", record_then_wait)
    async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
        first = asyncio.create_task(release(scene.client, scene.admin))
        try:
            await writing.wait()
            second = await release(scene.client, scene.other_admin)
            second_answered.set()
            done = await first
        finally:
            second_answered.set()
            await asyncio.gather(first, return_exceptions=True)

    assert (second.status_code, second.json()) == (200, {"released": 0})
    assert (done.status_code, done.json()) == (200, {"released": 2})
    assert await scene.held_by() == {scene.older: None, scene.newer: None}
    assert scene.audited == [(scene.admin.id, scene.older), (scene.admin.id, scene.newer)]


async def test_an_audit_write_that_fails_lets_go_of_none(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second one's: the first request, already written, goes back too."""
    record = AuditService.record_staff_action

    async def fail_on_the_second(self: AuditService, *args: Any, **kwargs: Any) -> None:
        if scene.audited:
            raise RuntimeError("probe failure")
        await record(self, *args, **kwargs)

    monkeypatch.setattr(AuditService, "record_staff_action", fail_on_the_second)

    response = await release(scene.client, scene.admin)

    assert response.status_code == 500
    assert scene.audited == [(scene.admin.id, scene.older)]
    assert await scene.held_by() == {
        scene.older: scene.agent_id,
        scene.newer: scene.agent_id,
    }
