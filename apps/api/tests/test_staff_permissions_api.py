"""Agent permissions (#723, staff admin P3): the defaults a new agent gets, the toggle
(PUT /v1/admin/agents/{id}/permissions/{permission}), the team list's `permissions` and
GET /v1/admin/me. What each permission opens is in tests/test_staff_route_permissions.py
(#724)."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.integrations.email import get_email_sender
from app.modules.audit.models import AuditLog
from app.modules.audit.service import AuditService
from app.modules.staff.models import StaffInvite, StaffPermission
from app.modules.staff.service import AgentPermissions
from app.modules.staff.types import (
    ALL_PERMISSIONS,
    DEFAULT_AGENT_PERMISSIONS,
    Permission,
    sorted_permissions,
)
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import UserRole
from tests.audit_helpers import AuditRow, audit_rows, make_staff
from tests.conftest import Committed, backend_pid, make_settings
from tests.job_world import headers_for
from tests.test_devices_api import wait_until_blocking
from tests.test_staff_deactivation_api import reactivate
from tests.test_staff_invites_api import (
    ADMIN_EMAIL,
    EMAIL,
    PANEL,
    PASSWORD,
    PATH,
    FakeSender,
    accept,
    admin,
    invite_agent,
    link_token,
    login,
    user_by_email,
)

ME: Final = "/v1/admin/me"
DEFAULT_NAMES: Final = [
    "approve_pros",
    "edit_pro_fee",
    "manage_requests",
    "review_documents",
    "support_chat",
]
EVERY_NAME: Final = sorted(permission.value for permission in Permission)
ACTION: Final = "staff.set_permission"


@pytest.fixture
def settings() -> Settings:
    return make_settings(panel_invite_url=PANEL)


@pytest.fixture
def sender(app: FastAPI) -> Iterator[FakeSender]:
    fake = FakeSender()
    app.dependency_overrides[get_email_sender] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_email_sender, None)


def permission_path(agent_id: object, permission: str) -> str:
    return f"{PATH}/{agent_id}/permissions/{permission}"


async def put(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    agent_id: object,
    permission: str,
    granted: object = True,
) -> httpx.Response:
    return await client.put(
        permission_path(agent_id, permission), headers=headers, json={"granted": granted}
    )


def stop_the_change_at_the_agents_row(
    monkeypatch: pytest.MonkeyPatch, sessions: async_sessionmaker[AsyncSession]
) -> asyncio.Event:
    """On real commits: a permission's change (a deactivation too) stops once it holds the
    agent's users row, with nothing changed yet, and goes on when another backend waits for it,
    as Postgres reports. The event says that it holds the row."""
    lock = UserService.get_for_status_change
    holds_the_row = asyncio.Event()

    async def lock_then_wait(self: UserService, user_id: uuid.UUID) -> Any:
        account = await lock(self, user_id)
        holder = await backend_pid(self._session)
        holds_the_row.set()
        await wait_until_blocking(sessions, holder=holder)
        return account

    monkeypatch.setattr(UserService, "get_for_status_change", lock_then_wait)
    return holds_the_row


async def new_agent(
    client: httpx.AsyncClient, session: AsyncSession, sender: FakeSender
) -> tuple[dict[str, str], uuid.UUID]:
    """An admin and an agent they invited: the admin's headers and the agent's id."""
    headers = await admin(session)
    response = await invite_agent(client, headers)
    assert response.status_code == 201, response.text
    return headers, uuid.UUID(response.json()["id"])


async def stored(session: AsyncSession, agent_id: uuid.UUID) -> list[StaffPermission]:
    statement = (
        select(StaffPermission)
        .where(StaffPermission.user_id == agent_id)
        .order_by(StaffPermission.permission)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(statement)).all())


async def stored_names(session: AsyncSession, agent_id: uuid.UUID) -> list[str]:
    return [row.permission.value for row in await stored(session, agent_id)]


async def count_rows(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(StaffPermission)) or 0)


async def set_rows(session: AsyncSession, agent_id: uuid.UUID) -> list[AuditRow]:
    return [
        row
        for row in await audit_rows(session)
        if row.action == ACTION and row.entity_id == agent_id
    ]


async def make_agent(session: AsyncSession, email: str = "agent.723@example.com") -> uuid.UUID:
    """An agent with no permission: each test here gives the ones it is about."""
    return await make_staff(session, email=email, role=UserRole.AGENT, permissions=())


# --- the defaults ------------------------------------------------------------------------------


def test_the_defaults_are_everything_but_money_and_disputes() -> None:
    assert sorted(permission.value for permission in DEFAULT_AGENT_PERMISSIONS) == DEFAULT_NAMES
    assert frozenset(Permission) == ALL_PERMISSIONS
    assert len(Permission) == 7
    assert Permission.FINANCIAL_ACTIONS not in DEFAULT_AGENT_PERMISSIONS
    assert Permission.RESOLVE_DISPUTES not in DEFAULT_AGENT_PERMISSIONS


async def test_an_invited_agent_starts_with_the_defaults(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers = await admin(db_session)

    response = await invite_agent(db_client, headers)

    assert response.status_code == 201, response.text
    agent_id = uuid.UUID(response.json()["id"])
    rows = await stored(db_session, agent_id)
    assert [row.permission.value for row in rows] == DEFAULT_NAMES
    # A default has no one who granted it.
    assert all(row.granted_by is None for row in rows)
    listed = (await db_client.get(PATH, headers=headers)).json()["staff"]
    [member] = [m for m in listed if m["id"] == str(agent_id)]
    assert member["permissions"] == DEFAULT_NAMES


async def test_an_admin_has_every_permission_without_a_row(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    headers = await admin(db_session)

    me = await db_client.get(ME, headers=headers)
    team = (await db_client.get(PATH, headers=headers)).json()["staff"]

    assert me.status_code == 200, me.text
    assert me.json()["permissions"] == EVERY_NAME
    [admin_member] = [m for m in team if m["role"] == "admin"]
    assert admin_member["permissions"] == EVERY_NAME
    assert await count_rows(db_session) == 0


# --- GET /v1/admin/me --------------------------------------------------------------------------


async def test_me_answers_id_role_and_permissions(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    admin_id = await make_staff(db_session, email=ADMIN_EMAIL)
    agent_id = await make_agent(db_session)
    await AgentPermissions(db_session).grant_defaults(agent_id)

    as_admin = await db_client.get(ME, headers=headers_for(admin_id, UserRole.ADMIN))
    as_agent = await db_client.get(ME, headers=headers_for(agent_id, UserRole.AGENT))

    assert as_admin.status_code == 200
    assert as_admin.headers["cache-control"] == "no-store"
    assert as_admin.json() == {
        "id": str(admin_id),
        "role": "admin",
        "permissions": EVERY_NAME,
    }
    assert as_agent.json() == {
        "id": str(agent_id),
        "role": "agent",
        "permissions": DEFAULT_NAMES,
    }


async def test_an_agent_with_no_permission_gets_an_empty_list(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    agent_id = await make_agent(db_session)

    response = await db_client.get(ME, headers=headers_for(agent_id, UserRole.AGENT))

    assert (response.status_code, response.json()["permissions"]) == (200, [])


@pytest.mark.parametrize("role", [UserRole.CUSTOMER, UserRole.PRO])
async def test_me_is_for_staff_only(
    db_client: httpx.AsyncClient, db_session: AsyncSession, role: UserRole
) -> None:
    user_id = await make_staff(db_session, email="not.staff.723@example.com", role=role)

    response = await db_client.get(ME, headers=headers_for(user_id, role))

    assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")


async def test_me_needs_a_token(db_client: httpx.AsyncClient) -> None:
    response = await db_client.get(ME)

    assert (response.status_code, response.json()["error"]["code"]) == (401, "invalid_token")


async def test_me_reads_the_database_on_every_call(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """Nothing is cached: a toggle shows on the agent's very next call, with the same token."""
    headers, agent_id = await new_agent(db_client, db_session, sender)
    agent_headers = headers_for(agent_id, UserRole.AGENT)
    first = await db_client.get(ME, headers=agent_headers)

    await put(db_client, headers, agent_id, "financial_actions", True)
    granted = await db_client.get(ME, headers=agent_headers)
    await put(db_client, headers, agent_id, "financial_actions", False)
    await put(db_client, headers, agent_id, "support_chat", False)
    revoked = await db_client.get(ME, headers=agent_headers)

    assert first.json()["permissions"] == DEFAULT_NAMES
    assert granted.json()["permissions"] == sorted([*DEFAULT_NAMES, "financial_actions"])
    assert revoked.json()["permissions"] == [n for n in DEFAULT_NAMES if n != "support_chat"]


async def test_a_change_made_outside_the_app_is_seen_at_once(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """Even a row written straight to the table (a script, a restore) shows at the next call."""
    agent_id = await make_agent(db_session)
    headers = headers_for(agent_id, UserRole.AGENT)
    assert (await db_client.get(ME, headers=headers)).json()["permissions"] == []

    db_session.add(StaffPermission(user_id=agent_id, permission=Permission.RESOLVE_DISPUTES))
    await db_session.flush()

    assert (await db_client.get(ME, headers=headers)).json()["permissions"] == ["resolve_disputes"]


async def test_nobody_else_has_permissions(db_session: AsyncSession) -> None:
    permissions = AgentPermissions(db_session)
    for role in (UserRole.CUSTOMER, UserRole.PRO):
        user_id = await make_staff(db_session, email=f"{role.value}.723@example.com", role=role)
        # Even a stray row gives a customer nothing.
        db_session.add(StaffPermission(user_id=user_id, permission=Permission.SUPPORT_CHAT))
        await db_session.flush()
        account = await UserService(db_session).get_by_id(user_id)
        assert account is not None

        assert await permissions.of(account) == frozenset()


# --- PUT /v1/admin/agents/{id}/permissions/{permission} ----------------------------------------


async def test_granting_a_permission(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)
    admin_account = await user_by_email(db_session, ADMIN_EMAIL)
    assert admin_account is not None

    response = await put(db_client, headers, agent_id, "financial_actions", True)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    member = response.json()
    assert (member["id"], member["role"], member["status"]) == (str(agent_id), "agent", "active")
    assert member["permissions"] == sorted([*DEFAULT_NAMES, "financial_actions"])
    rows = await stored(db_session, agent_id)
    [granted] = [row for row in rows if row.permission is Permission.FINANCIAL_ACTIONS]
    assert granted.granted_by == admin_account.id
    [row] = await set_rows(db_session, agent_id)
    assert row.actor_user_id == admin_account.id
    assert (row.entity_type, row.entity_id) == ("user", agent_id)
    assert row.before == {"permissions": ",".join(DEFAULT_NAMES)}
    assert row.after == {"permissions": ",".join(sorted([*DEFAULT_NAMES, "financial_actions"]))}


async def test_revoking_a_permission_deletes_its_row(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)

    response = await put(db_client, headers, agent_id, "support_chat", False)

    assert response.status_code == 200, response.text
    remaining = [name for name in DEFAULT_NAMES if name != "support_chat"]
    assert response.json()["permissions"] == remaining
    assert await stored_names(db_session, agent_id) == remaining
    [row] = await set_rows(db_session, agent_id)
    assert row.before == {"permissions": ",".join(DEFAULT_NAMES)}
    assert row.after == {"permissions": ",".join(remaining)}


async def test_the_audited_sets_are_sorted_whatever_the_order_of_the_changes(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)

    await put(db_client, headers, agent_id, "resolve_disputes", True)
    await put(db_client, headers, agent_id, "financial_actions", True)

    # In the order of what they hold.
    first, second = sorted(
        await set_rows(db_session, agent_id), key=lambda row: len(str(row.after["permissions"]))
    )
    for row in (first, second):
        for state in (row.before, row.after):
            names = str(state["permissions"]).split(",")
            assert names == sorted(names)
    assert second.after == {"permissions": ",".join(EVERY_NAME)}


@pytest.mark.parametrize("granted", [True, False])
async def test_asking_for_the_state_the_agent_is_in_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender, granted: bool
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)
    # Turn a permission on by hand so its granted_by is not the default's NULL.
    permission = "support_chat" if granted else "resolve_disputes"
    changed = await put(db_client, headers, agent_id, "financial_actions", True)
    assert changed.status_code == 200
    rows_before = [
        (r.id, r.permission, r.granted_by, r.updated_at) for r in await stored(db_session, agent_id)
    ]
    audit_before = len(await set_rows(db_session, agent_id))

    response = await put(db_client, headers, agent_id, permission, granted)

    assert response.status_code == 200, response.text
    assert response.json()["permissions"] == sorted([*DEFAULT_NAMES, "financial_actions"])
    assert [
        (r.id, r.permission, r.granted_by, r.updated_at) for r in await stored(db_session, agent_id)
    ] == rows_before
    assert len(await set_rows(db_session, agent_id)) == audit_before


async def test_granting_what_an_agent_has_keeps_who_granted_it(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)
    other_admin = await make_staff(db_session, email="second.admin.723@example.com")
    await put(db_client, headers, agent_id, "financial_actions", True)

    await put(
        db_client, headers_for(other_admin, UserRole.ADMIN), agent_id, "financial_actions", True
    )

    [row] = [
        r
        for r in await stored(db_session, agent_id)
        if r.permission is Permission.FINANCIAL_ACTIONS
    ]
    assert row.granted_by != other_admin


async def test_a_second_agent_is_not_touched(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)
    other = await make_agent(db_session)
    await AgentPermissions(db_session).grant_defaults(other)

    await put(db_client, headers, agent_id, "support_chat", False)

    assert await stored_names(db_session, other) == DEFAULT_NAMES


async def test_every_permission_can_be_toggled(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)

    for permission in Permission:
        assert (await put(db_client, headers, agent_id, permission.value, True)).status_code == 200
    assert await stored_names(db_session, agent_id) == EVERY_NAME
    for permission in Permission:
        assert (await put(db_client, headers, agent_id, permission.value, False)).status_code == 200
    assert await stored_names(db_session, agent_id) == []
    listed = (await db_client.get(PATH, headers=headers)).json()["staff"]
    assert [m["permissions"] for m in listed if m["id"] == str(agent_id)] == [[]]


async def test_an_unknown_permission_is_a_422(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)
    audit_before = len(await audit_rows(db_session))

    response = await put(db_client, headers, agent_id, "launch_rockets", True)

    assert (response.status_code, response.json()["error"]["code"]) == (
        422,
        "validation_error",
    )
    assert await stored_names(db_session, agent_id) == DEFAULT_NAMES
    assert len(await audit_rows(db_session)) == audit_before


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"granted": "maybe"},
        {"granted": "true"},
        {"granted": 1},
        {"granted": None},
        {"granted": True, "role": "admin"},
    ],
)
async def test_the_body_is_one_boolean(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    payload: dict[str, Any],
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)

    response = await db_client.put(
        permission_path(agent_id, "support_chat"), headers=headers, json=payload
    )

    assert response.status_code == 422
    assert await stored_names(db_session, agent_id) == DEFAULT_NAMES


async def test_the_target_must_be_an_agent(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    admin_id = await make_staff(db_session, email=ADMIN_EMAIL)
    headers = headers_for(admin_id, UserRole.ADMIN)
    other_admin = await make_staff(db_session, email="other.admin.723@example.com")
    customer = await make_staff(
        db_session, email="customer.723@example.com", role=UserRole.CUSTOMER
    )
    pro = await make_staff(db_session, email="pro.723@example.com", role=UserRole.PRO)

    for target in (admin_id, other_admin, customer, pro, uuid.uuid4()):
        response = await put(db_client, headers, target, "support_chat", True)
        assert (response.status_code, response.json()["error"]["code"]) == (404, "not_found")

    assert await count_rows(db_session) == 0
    assert await set_rows(db_session, customer) == []


@pytest.mark.parametrize("role", [UserRole.AGENT, UserRole.CUSTOMER, UserRole.PRO])
async def test_only_an_admin_can_toggle(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender, role: UserRole
) -> None:
    _, agent_id = await new_agent(db_client, db_session, sender)
    caller = await make_staff(db_session, email="caller.723@example.com", role=role)

    response = await put(db_client, headers_for(caller, role), agent_id, "financial_actions", True)

    assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")
    assert await stored_names(db_session, agent_id) == DEFAULT_NAMES


async def test_an_agent_cannot_promote_themselves(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    _, agent_id = await new_agent(db_client, db_session, sender)

    response = await put(
        db_client, headers_for(agent_id, UserRole.AGENT), agent_id, "financial_actions", True
    )

    assert response.status_code == 403
    assert "financial_actions" not in await stored_names(db_session, agent_id)


async def test_toggling_needs_a_token(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    _, agent_id = await new_agent(db_client, db_session, sender)

    response = await db_client.put(
        permission_path(agent_id, "support_chat"), json={"granted": False}
    )

    assert response.status_code == 401


async def test_a_suspended_admin_cannot_toggle(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The admin's status is re-read inside the writing transaction (#433), as for every other
    staff action: a token that outlives the admin's role refuses, and nothing is written."""
    headers, agent_id = await new_agent(db_client, db_session, sender)

    async def demoted(self: AuditService, user_id: uuid.UUID) -> bool:
        return False

    monkeypatch.setattr(AuditService, "active_admin", demoted)
    response = await put(db_client, headers, agent_id, "support_chat", False)

    assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")
    assert await stored_names(db_session, agent_id) == DEFAULT_NAMES


async def test_a_suspended_agents_permissions_can_be_set_and_are_kept(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)
    assert (
        await db_client.post(f"{PATH}/{agent_id}/deactivate", headers=headers)
    ).status_code == 200

    toggled = await put(db_client, headers, agent_id, "financial_actions", True)
    reactivated = await reactivate(db_client, headers, agent_id)

    assert toggled.status_code == 200
    assert toggled.json()["status"] == "suspended"
    assert reactivated.json()["permissions"] == sorted([*DEFAULT_NAMES, "financial_actions"])


async def test_deactivation_answers_carry_the_permissions(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)

    deactivated = await db_client.post(f"{PATH}/{agent_id}/deactivate", headers=headers)

    assert deactivated.json()["permissions"] == DEFAULT_NAMES


async def test_the_audit_row_holds_no_personal_data(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)

    await put(db_client, headers, agent_id, "financial_actions", True)

    [row] = await set_rows(db_session, agent_id)
    text = f"{row.before} {row.after} {row.reason}"
    assert EMAIL not in text
    assert ADMIN_EMAIL not in text
    assert row.reason is None


# --- the team list -----------------------------------------------------------------------------


async def test_the_team_list_shows_each_members_permissions(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, agent_id = await new_agent(db_client, db_session, sender)
    never_invited = await make_agent(db_session, email="cli.agent.723@example.com")
    await put(db_client, headers, agent_id, "resolve_disputes", True)

    team = {m["id"]: m for m in (await db_client.get(PATH, headers=headers)).json()["staff"]}

    assert team[str(agent_id)]["permissions"] == sorted([*DEFAULT_NAMES, "resolve_disputes"])
    # An agent with no rows (made before the defaults existed and not backfilled) shows none.
    assert team[str(never_invited)]["permissions"] == []
    [admin_member] = [m for m in team.values() if m["role"] == "admin"]
    assert admin_member["permissions"] == EVERY_NAME


async def test_the_team_list_reads_permissions_in_one_statement(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    headers, _ = await new_agent(db_client, db_session, sender)
    for number in range(4):
        agent_id = await make_agent(db_session, email=f"extra.{number}.723@example.com")
        await AgentPermissions(db_session).grant_defaults(agent_id)
    seen: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        seen.append(statement)

    connection = (await db_session.connection()).sync_connection
    assert connection is not None
    event.listen(connection, "before_cursor_execute", record)
    try:
        response = await db_client.get(PATH, headers=headers)
    finally:
        event.remove(connection, "before_cursor_execute", record)

    assert response.status_code == 200
    assert len([s for s in seen if "FROM staff_permissions" in s]) == 1


# --- the defaults are idempotent ---------------------------------------------------------------


async def test_granting_the_defaults_twice_makes_one_row_each(db_session: AsyncSession) -> None:
    agent_id = await make_agent(db_session)
    await AgentPermissions(db_session).grant_defaults(agent_id)
    await AgentPermissions(db_session).grant_defaults(agent_id)  # twice: still one row each

    assert await stored_names(db_session, agent_id) == DEFAULT_NAMES


# --- real commits: two admins at once ----------------------------------------------------------


CONCURRENT: Final = "%.723.concurrent@example.com"


@pytest.fixture
async def committed_admin(
    committed: Committed, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, str]]:
    """An admin with real commits, and the audit writes recorded, not written (audit_log is
    append-only: a committed row could never be deleted). The agents the tests make (emails
    ending `.723.concurrent@example.com`) and everything of theirs are deleted afterwards."""

    async def recorded(self: AuditService, *args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(AuditService, "record", recorded)
    async with committed.sessions() as session:
        admin_id = await make_staff(session, email=committed.email)
    try:
        yield headers_for(admin_id, UserRole.ADMIN)
    finally:
        async with committed.sessions() as session:
            agents = select(User.id).where(User.email.like(CONCURRENT))
            await session.execute(
                delete(StaffPermission).where(StaffPermission.user_id.in_(agents))
            )
            await session.execute(delete(StaffInvite).where(StaffInvite.user_id.in_(agents)))
            await session.execute(delete(User).where(User.id.in_(agents)))
            await session.execute(delete(AuditLog).where(AuditLog.actor_user_id == admin_id))
            await session.execute(delete(User).where(User.id == admin_id))
            await session.commit()


async def committed_agent(committed: Committed) -> uuid.UUID:
    async with committed.sessions() as session:
        agent_id = await make_agent(session, email=f"{uuid.uuid4().hex}.723.concurrent@example.com")
        await AgentPermissions(session).grant_defaults(agent_id)
        await session.commit()
    return agent_id


async def test_the_defaults_are_granted_in_the_accounts_own_transaction(
    committed: Committed,
    committed_admin: dict[str, str],
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The audit row is written last: when it fails, the account, its invite and its
    permissions all go, none is left behind."""
    email = "atomic.723.concurrent@example.com"

    async def refuses(self: AuditService, *args: object, **kwargs: object) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(AuditService, "record", refuses)
    async with committed.sessions() as session:
        before = await count_rows(session)

    response = await invite_agent(committed.client, committed_admin, email=email)

    assert response.status_code == 500
    async with committed.sessions() as session:
        assert await user_by_email(session, email) is None
        assert await count_rows(session) == before
    assert sender.sent == []


async def test_two_admins_granting_the_same_permission_at_once_make_one_row(
    committed: Committed, committed_admin: dict[str, str]
) -> None:
    """The agent's users row is locked first: the second request waits, then sees the grant
    and changes nothing. Without the lock both insert, and the unique constraint turns one of
    them into a 500."""
    headers, agent_id = committed_admin, await committed_agent(committed)

    responses = await asyncio.gather(
        *(put(committed.client, headers, agent_id, "financial_actions", True) for _ in range(8))
    )

    assert [r.status_code for r in responses] == [200] * 8
    async with committed.sessions() as session:
        rows = await stored(session, agent_id)
    assert [row.permission.value for row in rows] == sorted([*DEFAULT_NAMES, "financial_actions"])


async def test_a_grant_and_a_revoke_of_one_permission_end_in_one_of_the_two_states(
    committed: Committed, committed_admin: dict[str, str]
) -> None:
    headers, agent_id = committed_admin, await committed_agent(committed)

    responses = await asyncio.gather(
        *(
            put(committed.client, headers, agent_id, "support_chat", bool(number % 2))
            for number in range(8)
        )
    )

    assert [r.status_code for r in responses] == [200] * 8
    async with committed.sessions() as session:
        names = await stored_names(session, agent_id)
    assert names.count("support_chat") <= 1
    assert sorted(set(names)) == names


async def test_a_toggle_and_a_deactivation_at_once_both_finish(
    committed: Committed, committed_admin: dict[str, str]
) -> None:
    """Both take the agent's row FOR NO KEY UPDATE: they run one after the other, no deadlock."""
    headers, agent_id = committed_admin, await committed_agent(committed)

    responses = await asyncio.gather(
        put(committed.client, headers, agent_id, "financial_actions", True),
        committed.client.post(f"{PATH}/{agent_id}/deactivate", headers=headers),
        put(committed.client, headers, agent_id, "support_chat", False),
        reactivate(committed.client, headers, agent_id),
    )

    assert {r.status_code for r in responses} <= {200, 409}
    toggle_on, _, toggle_off, _ = responses
    assert (toggle_on.status_code, toggle_off.status_code) == (200, 200)


async def test_the_login_of_an_accepted_agent_is_unchanged(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """Permissions are not in the token: an agent's login answers as before."""
    await new_agent(db_client, db_session, sender)
    assert (await accept(db_client, link_token(sender.sent[-1]))).status_code == 204

    signed_in = await login(db_client, EMAIL, PASSWORD)

    assert signed_in.status_code == 200
    assert "permissions" not in signed_in.text


def test_sorted_permissions_orders_by_name() -> None:
    assert [p.value for p in sorted_permissions(frozenset(Permission))] == EVERY_NAME
