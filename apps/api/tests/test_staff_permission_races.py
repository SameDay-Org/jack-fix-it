"""A write of the panel and the change of its caller's permission (#909), on real commits and
separate connections.

The route reads the caller's permissions before the write waits for its row. A write that was
still waiting when an admin turned the permission off is refused and writes nothing (the Vault's
probe on #907), whether it waited for its own row or for the change itself; one that has asked
again first makes the change wait for its commit. The three writes on a pro are here. That every
other write asks again too, for the right permission and in the same order, is in
tests/test_staff_route_permissions.py, and who may be given work in
tests/test_support_chat_action_races.py and tests/test_ops_actions_revocation.py.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable
from dataclasses import dataclass, field
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.integrations.storage import get_storage
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction
from app.modules.pros.models import ProDocument, ProProfile
from app.modules.pros.service import ProDocumentType
from app.modules.staff.models import StaffPermission
from app.modules.staff.service import AgentPermissions
from app.modules.staff.types import ALL_PERMISSIONS, Permission
from app.modules.users.models import User
from app.modules.users.types import UserAccount, UserRole
from tests.conftest import LOCK_WAIT_DEADLINE_SECONDS, Committed, backend_pid
from tests.job_world import Party, headers_for
from tests.staff_helpers import grant, revoke_all
from tests.test_devices_api import wait_until_blocking
from tests.test_pros_profile_api import FakeStorage
from tests.test_staff_permissions_api import put as set_permission
from tests.test_staff_permissions_api import stop_the_change_at_the_agents_row

PERMISSION_REQUIRED: Final = {
    "error": {
        "code": "permission_required",
        "message": "You do not have the permission this needs.",
    }
}


@dataclass(frozen=True)
class Write:
    """A write on a pro, and the row it waits for."""

    path: str
    body: dict[str, object]
    permission: Permission
    action: AuditAction
    waits_for: type[ProProfile] | type[ProDocument]


WRITES: Final = {
    "fee": Write(
        "/v1/admin/pros/{pro_id}/fee-override",
        {"fee_override_bps": 1000, "reason": "Launch partner, agreed by phone."},
        Permission.EDIT_PRO_FEE,
        AuditAction.PRO_FEE_OVERRIDE_SET,
        ProProfile,
    ),
    "decision": Write(
        "/v1/admin/pros/{pro_id}/decision",
        {"decision": "rejected", "reason": "The license photo is not readable."},
        Permission.APPROVE_PROS,
        AuditAction.PRO_PROFILE_SET_VERIFICATION,
        ProProfile,
    ),
    "document": Write(
        "/v1/admin/pros/{pro_id}/documents/{document_id}/review",
        {"decision": "approved"},
        Permission.REVIEW_DOCUMENTS,
        AuditAction.PRO_DOCUMENT_REVIEW,
        ProDocument,
    ),
}


@dataclass
class Scene:
    """`audited` holds the audit rows the writes asked for (none is written)."""

    client: httpx.AsyncClient
    sessions: async_sessionmaker[AsyncSession]
    admin: Party
    agent: Party
    pro_id: uuid.UUID
    document_id: uuid.UUID
    audited: list[tuple[uuid.UUID, AuditAction]] = field(default_factory=list)

    async def send(self, write: Write) -> httpx.Response:
        path = write.path.format(pro_id=self.pro_id, document_id=self.document_id)
        return await self.client.post(path, json=write.body, headers=self.agent.headers)

    async def turn_off(self, permission: Permission) -> httpx.Response:
        return await set_permission(
            self.client, self.admin.headers, self.agent.id, permission.value, False
        )

    async def pro(self) -> tuple[Any, ...]:
        """What the three writes change."""
        statement = (
            select(
                ProProfile.fee_override_bps,
                ProProfile.verification_status,
                ProProfile.rejection_reason,
                ProDocument.status,
                ProDocument.reviewed_by,
            )
            .join(ProDocument, ProDocument.pro_id == ProProfile.id)
            .where(ProProfile.id == self.pro_id)
        )
        async with self.sessions() as session:
            return tuple((await session.execute(statement)).one())

    async def permissions(self) -> set[Permission]:
        statement = select(StaffPermission.permission).where(
            StaffPermission.user_id == self.agent.id
        )
        async with self.sessions() as session:
            return set((await session.scalars(statement)).all())


@pytest.fixture
async def scene(
    app: FastAPI, committed: Committed, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Scene]:
    """A committed admin, an agent with every permission and a pro with one document to review,
    deleted afterwards. audit_log is append-only: its writes are recorded here instead."""
    app.dependency_overrides[get_storage] = lambda: FakeStorage()
    audited: list[tuple[uuid.UUID, AuditAction]] = []

    async def staff_action(
        self: AuditService, actor_id: uuid.UUID, action: AuditAction, *args: Any, **kwargs: Any
    ) -> None:
        audited.append((actor_id, action))

    async def admin_action(self: AuditService, *args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(AuditService, "record_staff_action", staff_action)
    monkeypatch.setattr(AuditService, "record", admin_action)
    tag = uuid.uuid4().hex[:10]
    async with committed.sessions() as session:
        admin, agent, owner = (
            User(email=f"p909-{tag}-{role.value}@x.com", password_hash="x", role=role)
            for role in (UserRole.ADMIN, UserRole.AGENT, UserRole.PRO)
        )
        session.add_all([admin, agent, owner])
        await session.flush()
        await grant(session, agent.id, permissions=ALL_PERMISSIONS)
        profile = ProProfile(user_id=owner.id)
        session.add(profile)
        await session.flush()
        document = ProDocument(
            pro_id=profile.id,
            doc_type=ProDocumentType.LICENSE,
            file_key=f"pro-documents/{tag}.pdf",
        )
        session.add(document)
        await session.commit()
        users = [admin.id, agent.id, owner.id]
    try:
        yield Scene(
            committed.client,
            committed.sessions,
            Party(admin.id, headers_for(admin.id, UserRole.ADMIN)),
            Party(agent.id, headers_for(agent.id, UserRole.AGENT)),
            profile.id,
            document.id,
            audited,
        )
    finally:
        async with committed.sessions() as session:
            await session.execute(delete(ProDocument).where(ProDocument.pro_id == profile.id))
            await session.execute(delete(ProProfile).where(ProProfile.id == profile.id))
            await revoke_all(session, *users)
            await session.execute(delete(User).where(User.id.in_(users)))
            await session.commit()


async def within[Answer](awaitable: Awaitable[Answer]) -> Answer:
    async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
        return await awaitable


async def finish(*tasks: asyncio.Task[httpx.Response] | None) -> None:
    """No request outlives its test, whatever failed."""
    started = [task for task in tasks if task is not None]
    for task in started:
        task.cancel()
    await asyncio.gather(*started, return_exceptions=True)


@pytest.mark.parametrize("name", WRITES)
async def test_a_write_that_waited_while_its_permission_was_turned_off_is_refused(
    scene: Scene, name: str
) -> None:
    """Another transaction holds the row, the write waits for it (as Postgres reports), and an
    admin turns the permission off, which waits for nobody. When the row is free the write
    asks again: refused, and nothing is written or audited."""
    write = WRITES[name]
    row_id = scene.pro_id if write.waits_for is ProProfile else scene.document_id
    before = await scene.pro()
    writing: asyncio.Task[httpx.Response] | None = None
    async with scene.sessions() as other:
        holder = await backend_pid(other)
        await other.execute(
            select(write.waits_for.id).where(write.waits_for.id == row_id).with_for_update()
        )
        try:
            writing = asyncio.create_task(scene.send(write))
            await wait_until_blocking(scene.sessions, holder=holder)
            turned_off = await within(scene.turn_off(write.permission))
            await other.rollback()
            response = await within(writing)
        finally:
            await finish(writing)

    assert turned_off.status_code == 200, turned_off.text
    assert (response.status_code, response.json()) == (403, PERMISSION_REQUIRED)
    assert await scene.pro() == before
    assert scene.audited == []
    # That one was taken away, and no other.
    assert await scene.permissions() == ALL_PERMISSIONS - {write.permission}


@pytest.mark.parametrize("name", WRITES)
async def test_a_write_that_waited_for_the_change_itself_is_refused(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The change holds the agent's row and has not taken the permission away yet: the write
    waits for it (as Postgres reports), and what it reads is what the change left. Read before
    that wait, the permission would still be there."""
    write = WRITES[name]
    before = await scene.pro()
    locked = stop_the_change_at_the_agents_row(monkeypatch, scene.sessions)
    turning_off = asyncio.create_task(scene.turn_off(write.permission))
    try:
        await within(locked.wait())
        response, turned_off = await within(asyncio.gather(scene.send(write), turning_off))
    finally:
        await finish(turning_off)

    assert turned_off.status_code == 200, turned_off.text
    assert (response.status_code, response.json()) == (403, PERMISSION_REQUIRED)
    assert await scene.pro() == before
    assert scene.audited == []


@pytest.mark.parametrize("name", WRITES)
async def test_a_permission_is_turned_off_after_the_write_that_asked_first(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The other order: the write has asked again and holds the agent's row until its commit;
    the change waits for it (as Postgres reports). Both finish: what the agent did, they did
    while they held the permission."""
    write = WRITES[name]
    before = await scene.pro()
    ask = AgentPermissions.current_holder
    asked = asyncio.Event()

    async def ask_then_wait(
        self: AgentPermissions, user_id: uuid.UUID, *any_of: Permission
    ) -> UserAccount:
        account = await ask(self, user_id, *any_of)
        holder = await backend_pid(self._permissions._session)
        asked.set()
        await wait_until_blocking(scene.sessions, holder=holder)
        return account

    monkeypatch.setattr(AgentPermissions, "current_holder", ask_then_wait)
    writing = asyncio.create_task(scene.send(write))
    try:
        await within(asked.wait())
        turned_off, response = await within(
            asyncio.gather(scene.turn_off(write.permission), writing)
        )
    finally:
        await finish(writing)

    assert response.status_code == 200, response.text
    assert turned_off.status_code == 200, turned_off.text
    assert await scene.pro() != before
    assert scene.audited == [(scene.agent.id, write.action)]
    assert await scene.permissions() == ALL_PERMISSIONS - {write.permission}
