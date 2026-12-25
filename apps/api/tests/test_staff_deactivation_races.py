"""A token refresh in flight when an admin deactivates the agent (#722, PR #784), on real
commits.

The refresh holds its token family's lock and then inserts its successor, a row that references
the agent's users row. The deactivation holds that row and then takes the family's lock. With
the row locked FOR UPDATE the two wait on each other: Postgres ends one of them after
deadlock_timeout and that request answers 500, which some of the time is the admin's, and the
agent keeps a working session. FOR NO KEY UPDATE (UserService.get_for_status_change) lets the
insert through, so both requests finish and the deactivation revokes what the refresh made.

It is still a writer's lock: a second status change waits for the first (the last test)."""

import asyncio
import uuid
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Final

import httpx
import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.modules.auth.models import RefreshToken
from app.modules.auth.repository import RefreshTokenRepository
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import UserStatus
from tests.conftest import (
    LOCK_WAIT_DEADLINE_SECONDS,
    Committed,
    backend_pid,
    make_settings,
    wait_until_blocked,
)
from tests.test_devices_api import wait_until_blocking
from tests.test_staff_deactivation_api import (
    PANEL_ROUTE,
    bearer,
    committed_admin,
    deactivate,
    reactivate,
    sender,
)
from tests.test_staff_invites_api import (
    PANEL,
    PASSWORD,
    FakeSender,
    accept,
    invite_agent,
    link_token,
    login,
)

__all__ = ["committed_admin", "sender"]  # fixtures, used by name

ROUNDS: Final = 6


@pytest.fixture
def settings() -> Settings:
    # Limits no test here reaches: each round signs in again and refreshes up to three times.
    return make_settings(
        panel_invite_url=PANEL, auth_rate_limit_requests=1_000, login_rate_limit_per_email=1_000
    )


async def refresh(client: httpx.AsyncClient, token: str) -> httpx.Response:
    return await client.post("/v1/auth/refresh", json={"refresh_token": token})


async def accepted_agent(
    committed: Committed, headers: dict[str, str], sender: FakeSender, email: str
) -> uuid.UUID:
    """An agent invited by the admin who accepted with PASSWORD. The address ends in
    .722.concurrent@example.com: committed_admin deletes those accounts afterwards."""
    created = await invite_agent(committed.client, headers, email=email)
    assert created.status_code == 201, created.text
    assert (await accept(committed.client, link_token(sender.sent[-1]))).status_code == 204
    return uuid.UUID(created.json()["id"])


async def sign_in(committed: Committed, email: str, password: str = PASSWORD) -> dict[str, Any]:
    signed_in = await login(committed.client, email, password)
    assert signed_in.status_code == 200, signed_in.text
    session: dict[str, Any] = signed_in.json()
    return session


async def state(committed: Committed, agent_id: uuid.UUID) -> tuple[UserStatus | None, int]:
    """The agent's committed status, and how many refresh tokens of theirs are not revoked."""
    async with committed.sessions() as session:
        status = await session.scalar(select(User.status).where(User.id == agent_id))
        live = await session.scalar(
            select(func.count())
            .select_from(RefreshToken)
            .where(RefreshToken.user_id == agent_id, RefreshToken.revoked_at.is_(None))
        )
    return status, live or 0


async def assert_refused(committed: Committed, session: dict[str, Any]) -> None:
    """Neither token of the session works any more."""
    spent = await refresh(committed.client, session["refresh_token"])
    assert (spent.status_code, spent.json()["error"]["code"]) == (401, "invalid_refresh_token")
    used = await committed.client.get(PANEL_ROUTE, headers=bearer(session))
    assert (used.status_code, used.json()["error"]["code"]) == (401, "invalid_token")


async def test_a_refresh_in_flight_and_the_deactivation_both_succeed(
    committed: Committed, committed_admin: dict[str, str], sender: FakeSender
) -> None:
    # The order that deadlocked: the refresh holds its family's lock and its token row; the
    # deactivation holds the agent's users row and waits for that family; then the refresh
    # inserts its successor. With the row read by get_for_update the insert waits for it,
    # Postgres ends one of the two after a second and that request answers 500: this test then
    # fails on whichever status is not 200.
    email = "held.722.concurrent@example.com"
    agent_id = await accepted_agent(committed, committed_admin, sender, email)
    refreshing = await sign_in(committed, email)
    idle = await sign_in(committed, email)  # a second session, with a family of its own
    get = RefreshTokenRepository.get_by_hash_for_update
    revoke_all = RefreshTokenRepository.revoke_all_for_user
    pids: dict[str, int] = {}
    family_held = asyncio.Event()
    deactivation_revoking = asyncio.Event()
    is_refresh: ContextVar[bool] = ContextVar("is_refresh", default=False)

    async def get_then_hold(self: RefreshTokenRepository, token_hash: str) -> RefreshToken | None:
        row = await get(self, token_hash)
        if is_refresh.get():
            pids["refresh"] = await backend_pid(self._session)
            family_held.set()
            async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
                await deactivation_revoking.wait()
            await wait_until_blocked(
                committed.sessions, waiter=pids["deactivation"], holder=pids["refresh"]
            )
        return row

    async def recording_revoke_all(
        self: RefreshTokenRepository, user_id: uuid.UUID, now: datetime
    ) -> None:
        # Called with the users row already locked and the status written.
        pids["deactivation"] = await backend_pid(self._session)
        deactivation_revoking.set()
        await revoke_all(self, user_id, now)

    async def refresh_in_flight() -> httpx.Response:
        is_refresh.set(True)
        return await refresh(committed.client, refreshing["refresh_token"])

    async def deactivate_once_the_family_is_held() -> httpx.Response:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await family_held.wait()
        return await deactivate(committed.client, committed_admin, agent_id)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(RefreshTokenRepository, "get_by_hash_for_update", get_then_hold)
        patch.setattr(RefreshTokenRepository, "revoke_all_for_user", recording_revoke_all)
        rotated, deactivated = await asyncio.gather(
            refresh_in_flight(), deactivate_once_the_family_is_held()
        )

    assert rotated.status_code == 200, rotated.text
    assert deactivated.status_code == 200, deactivated.text
    assert deactivated.json()["status"] == "suspended"
    assert await state(committed, agent_id) == (UserStatus.SUSPENDED, 0)
    # The pair the refresh answered with died with the rest: the deactivation waited for the
    # family, so its revocation saw the successor.
    for session in (rotated.json(), refreshing, idle):
        await assert_refused(committed, session)


async def test_a_refresh_started_with_the_deactivation_never_keeps_a_session(
    committed: Committed, committed_admin: dict[str, str], sender: FakeSender
) -> None:
    # No forced order: both requests start at once, ROUNDS times. Whichever takes its locks
    # first, neither answers 500 and the agent ends suspended with no session.
    email = "together.722.concurrent@example.com"
    agent_id = await accepted_agent(committed, committed_admin, sender, email)
    password = PASSWORD

    for number in range(ROUNDS):
        session = await sign_in(committed, email, password)

        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            rotated, deactivated = await asyncio.gather(
                refresh(committed.client, session["refresh_token"]),
                deactivate(committed.client, committed_admin, agent_id),
            )

        assert deactivated.status_code == 200, deactivated.text
        # The refresh rotated before the revocation, or it found its token revoked.
        assert rotated.status_code in (200, 401), rotated.text
        assert await state(committed, agent_id) == (UserStatus.SUSPENDED, 0)
        if rotated.status_code == 200:
            await assert_refused(committed, rotated.json())
        else:
            assert rotated.json()["error"]["code"] == "invalid_refresh_token"
        await assert_refused(committed, session)
        password = f"temporary phrase {number} 885"  # each round's own: the last one is refused
        back = await reactivate(
            committed.client, committed_admin, agent_id, temporary_password=password
        )
        assert back.status_code == 200, back.text
        assert await state(committed, agent_id) == (UserStatus.ACTIVE, 0)


async def test_a_second_status_change_waits_for_the_first(
    committed: Committed, committed_admin: dict[str, str], sender: FakeSender
) -> None:
    # FOR NO KEY UPDATE is still a writer's lock: the second deactivation waits at its read of
    # the row, then finds the agent suspended. Under a share lock both would read "active" and
    # each write would wait for the other's lock (a deadlock, so a 500); with no lock both
    # would answer 200.
    email = "second.722.concurrent@example.com"
    agent_id = await accepted_agent(committed, committed_admin, sender, email)
    set_status = UserService.set_status
    row_held = asyncio.Event()
    second_done = asyncio.Event()
    is_first: ContextVar[bool] = ContextVar("is_first", default=False)

    async def set_status_once_waited_for(
        self: UserService, user_id: uuid.UUID, status: UserStatus
    ) -> None:
        # Called with the users row read and locked.
        if is_first.get():
            row_held.set()
            await wait_until_blocking(
                committed.sessions, holder=await backend_pid(self._session), or_until=second_done
            )
        await set_status(self, user_id, status)

    async def first() -> httpx.Response:
        is_first.set(True)
        return await deactivate(committed.client, committed_admin, agent_id)

    async def second() -> httpx.Response:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await row_held.wait()
        try:
            return await deactivate(committed.client, committed_admin, agent_id)
        finally:
            second_done.set()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(UserService, "set_status", set_status_once_waited_for)
        one, two = await asyncio.gather(first(), second())

    assert (one.status_code, two.status_code) == (200, 409), (one.text, two.text)
    assert two.json()["error"]["code"] == "agent_already_inactive"
    assert await state(committed, agent_id) == (UserStatus.SUSPENDED, 0)
