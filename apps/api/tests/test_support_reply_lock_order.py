"""The lock order of a support reply's writers, with real commits (#833).

Every writer of a reply takes its locks in ONE order: the row (the ticket's for a send, the
reply's for a resend), then the staff member's own users row, shared (#909: their permission is
asked again), then the staff member's budget, then the day's cap for all staff. A send and
a resend of the SAME staff member that took the last two in opposite orders would each hold one and
wait for the other: a deadlock, which Postgres ends by killing one request after a second (a 500).
The Vault's probe on PR #832 (N5): with the order reversed in the resend, 23 of 32 concurrent
requests died so, and no test noticed.

The tests below are deterministic, not a race to be lucky in: the first request is held right after
it counted its staff member's emails (so it holds the staff lock, and, in the order as written, not
the cap's yet), the second is started and waits until it is queued on a lock, and only then is the
first let go. With one order for both nothing waits in a circle; with either reversed, the held one
needs a lock the other already has. `tests/test_support_reply_followups.py` and
`test_support_replies_api.py` hold the same way to prove the limits are exact; the circle needs both
kinds of writer at once, which only these do.

The rest of the file is the wider contention #833 names, on real commits too, each case
synchronized on an event or on what Postgres reports (pg_blocking_pids), never on a pause:
- two staff members: one's held request does not stop the other's (the cap is taken last, so a
  paused request never holds it), on different tickets and on ONE ticket, and both as a crowd;
- the writer's account deletion, which erases the tickets and deletes the replies and takes no
  advisory lock: before, after and among a send and a resend of two staff members;
- another transaction holding the staff member's own users row while their send and resend start.
None of them ends in a deadlock or a 500, and what is left in the tables is one consistent
outcome."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Coroutine
from dataclasses import dataclass
from typing import Any, Final

import httpx
import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.modules.audit.service import AuditService
from app.modules.support.erasure import erase_messages
from app.modules.support.models import (
    ReplyEmailStatus,
    SupportTicket,
    SupportTicketReply,
    TicketRole,
    TicketTopic,
)
from app.modules.support.repository import SupportReplyRepository, SupportTicketRepository
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import ERASED_TEXT, UserRole
from tests.audit_helpers import make_staff
from tests.conftest import (
    LOCK_WAIT_DEADLINE_SECONDS,
    TEST_WEB_SERVICE_SETTINGS,
    Committed,
    backend_pid,
    make_settings,
    wait_until_blocked,
)
from tests.job_world import Party, headers_for
from tests.staff_helpers import revoke_all
from tests.test_account_deletion import World, delete_account, world
from tests.test_support_replies_api import (
    REPLY,
    WRITER_MESSAGE,
    FakeSender,
    committed_ticket,
    committed_world,
    failed_reply,
    reply_path,
    sender,
)

__all__ = ["committed_world", "sender", "world"]  # fixtures, used by name

WAIT: Final = 10  # seconds: far above what a request that is not deadlocked takes


@pytest.fixture
def settings() -> Settings:
    # The limits are far away: nothing in these tests is refused, so every answer must succeed.
    # The account deletion's second erasure runs at once, as in the deletion's own tests.
    return make_settings(
        **TEST_WEB_SERVICE_SETTINGS,
        support_reply_max_per_ticket=50,
        support_reply_daily_limit_per_staff=50,
        support_reply_daily_cap=100,
        account_deletion_settle_seconds=0,
    )


async def advisory_locks(committed: Committed, *, granted: bool) -> int:
    async with committed.sessions() as session:
        return int(
            await session.scalar(
                # This database's only: another test run on the same server is not counted.
                text(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                    "AND granted = :granted AND database = "
                    "(SELECT oid FROM pg_database WHERE datname = current_database())"
                ),
                {"granted": granted},
            )
            or 0
        )


async def advisory_locks_waiting(committed: Committed) -> int:
    return await advisory_locks(committed, granted=False)


@pytest.mark.parametrize("held", ["send", "resend"])
async def test_a_send_and_a_resend_of_one_staff_member_never_wait_on_each_other_in_a_circle(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
    held: str,
) -> None:
    """`held` is the request that is paused holding the staff lock while the other one queues:
    a send held (the resend must wait for its lock) or a resend held (the send must). A reversed
    order in the resend is caught by the first case, in the send by the second."""
    staff, first_ticket = committed_world
    second_ticket = await committed_ticket(committed)
    failed_id = await failed_reply(committed, staff, second_ticket, sender)

    def send() -> Any:
        return committed.client.post(
            reply_path(first_ticket.id), json={"body": REPLY}, headers=staff.headers
        )

    def resend() -> Any:
        return committed.client.post(
            f"{reply_path(second_ticket.id)}/{failed_id}/resend", headers=staff.headers
        )

    counted = SupportReplyRepository.count_attempts_by_staff_since
    holding, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def pause_the_first_count(self: SupportReplyRepository, *args: Any) -> int:
        nonlocal calls
        result = await counted(self, *args)
        calls += 1
        if calls == 1:  # the request that holds the staff lock, before it asks for the cap's
            holding.set()
            await release.wait()
        return result

    monkeypatch.setattr(
        SupportReplyRepository, "count_attempts_by_staff_since", pause_the_first_count
    )

    first, second = (send, resend) if held == "send" else (resend, send)
    held_request = asyncio.create_task(first())
    other_request: asyncio.Task[httpx.Response] | None = None
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        other_request = asyncio.create_task(second())
        async with asyncio.timeout(WAIT):
            # ASYNC110: the database's lock table is polled; it has no event to wait on.
            while await advisory_locks_waiting(committed) < 1:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
    finally:
        release.set()
    started = [held_request] if other_request is None else [held_request, other_request]
    answers = await asyncio.wait_for(asyncio.gather(*started, return_exceptions=True), WAIT * 3)

    failures = [answer for answer in answers if not isinstance(answer, httpx.Response)]
    assert failures == [], f"a request died (a deadlock ends one with an error): {failures}"
    responses = [answer for answer in answers if isinstance(answer, httpx.Response)]
    by_name = {first.__name__: responses[0], second.__name__: responses[1]}
    assert [by_name[name].status_code for name in ("send", "resend")] == [201, 200]
    assert len(sender.sent) == 2  # the send's email and the resend's, once each


async def test_sends_and_resends_of_one_staff_member_at_once_all_get_through(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
) -> None:
    """The same, as a crowd with nothing held: several sends and several resends of one member
    started together. Any reversed order deadlocks some of them within the second."""
    staff, _ = committed_world
    failed: list[tuple[uuid.UUID, uuid.UUID]] = []
    for _ in range(4):
        ticket = await committed_ticket(committed)
        failed.append((ticket.id, await failed_reply(committed, staff, ticket, sender)))
    sends = [
        committed.client.post(
            reply_path((await committed_ticket(committed)).id),
            json={"body": REPLY},
            headers=staff.headers,
        )
        for _ in range(4)
    ]
    resends = [
        committed.client.post(f"{reply_path(ticket_id)}/{reply_id}/resend", headers=staff.headers)
        for ticket_id, reply_id in failed
    ]

    answers = await asyncio.wait_for(
        asyncio.gather(*sends, *resends, return_exceptions=True), WAIT * 3
    )

    failures = [answer for answer in answers if not isinstance(answer, httpx.Response)]
    assert failures == [], f"a request died (a deadlock ends one with an error): {failures}"
    statuses = sorted(a.status_code for a in answers if isinstance(a, httpx.Response))
    assert statuses == [200] * 4 + [201] * 4
    assert len(sender.sent) == 8


# --- Two or more staff members, an erase, a held staff row (#833) -----------------------------


def send_by(
    committed: Committed, staff: Party, ticket_id: uuid.UUID
) -> Coroutine[Any, Any, httpx.Response]:
    return committed.client.post(reply_path(ticket_id), json={"body": REPLY}, headers=staff.headers)


def resend_by(
    committed: Committed, staff: Party, ticket_id: uuid.UUID, reply_id: uuid.UUID
) -> Coroutine[Any, Any, httpx.Response]:
    return committed.client.post(
        f"{reply_path(ticket_id)}/{reply_id}/resend", headers=staff.headers
    )


async def answers_of(*requests: asyncio.Task[httpx.Response]) -> list[httpx.Response]:
    """Every request's answer, within the bound. One that died fails the test here."""
    answers = await asyncio.wait_for(asyncio.gather(*requests, return_exceptions=True), WAIT * 3)
    failures = [answer for answer in answers if not isinstance(answer, httpx.Response)]
    assert failures == [], f"a request died (a deadlock ends one with an error): {failures}"
    return [answer for answer in answers if isinstance(answer, httpx.Response)]


def hold_after_staff_count(
    monkeypatch: pytest.MonkeyPatch, staff_id: uuid.UUID
) -> tuple[asyncio.Event, asyncio.Event]:
    """Pauses the first request of `staff_id` right after it counted that member's emails: it
    holds its row (the ticket's for a send, the reply's for a resend) and the member's budget
    lock, and, in the order as written, not the day's cap yet. Returns (holding, release)."""
    counted = SupportReplyRepository.count_attempts_by_staff_since
    holding, release = asyncio.Event(), asyncio.Event()

    async def pause(self: SupportReplyRepository, counted_id: uuid.UUID, *args: Any) -> int:
        result = await counted(self, counted_id, *args)
        if counted_id == staff_id and not holding.is_set():
            holding.set()
            await release.wait()
        return result

    monkeypatch.setattr(SupportReplyRepository, "count_attempts_by_staff_since", pause)
    return holding, release


class Backends:
    """The Postgres backend each request's transaction runs on, by the row it locks first (a
    send's ticket, a resend's reply), in the order the requests got there. Read inside the
    request's transaction, right before that lock: it keeps its connection to its end."""

    def __init__(self) -> None:
        self._pids: dict[uuid.UUID, list[int]] = {}
        self._arrived = asyncio.Condition()

    @classmethod
    def watching(cls, monkeypatch: pytest.MonkeyPatch) -> "Backends":
        """From now on: call it after the test's own setup sends."""
        backends = cls()
        lock_ticket = SupportTicketRepository.get_for_update
        lock_reply = SupportReplyRepository.get_for_update

        async def ticket_lock(self: SupportTicketRepository, ticket_id: uuid.UUID) -> Any:
            await backends._record(ticket_id, self._session)
            return await lock_ticket(self, ticket_id)

        async def reply_lock(self: SupportReplyRepository, reply_id: uuid.UUID) -> Any:
            await backends._record(reply_id, self._session)
            return await lock_reply(self, reply_id)

        monkeypatch.setattr(SupportTicketRepository, "get_for_update", ticket_lock)
        monkeypatch.setattr(SupportReplyRepository, "get_for_update", reply_lock)
        return backends

    async def _record(self, row_id: uuid.UUID, session: AsyncSession) -> None:
        pid = await backend_pid(session)
        async with self._arrived:
            self._pids.setdefault(row_id, []).append(pid)
            self._arrived.notify_all()

    async def of(self, row_id: uuid.UUID, nth: int = 0) -> int:
        """The backend of the nth request that reached this row's lock, once it has."""
        async with asyncio.timeout(WAIT), self._arrived:
            await self._arrived.wait_for(lambda: len(self._pids.get(row_id, [])) > nth)
        return self._pids[row_id][nth]


async def blockers_once_settled(
    committed: Committed, request: asyncio.Task[httpx.Response], backend: int
) -> set[int]:
    """Returns once the request has answered or its backend waits on a lock, with the backends
    it waits for (none when it answered). Each poll is the query itself, on its own connection."""
    query = text("SELECT pg_blocking_pids(:pid)")
    async with committed.sessions() as monitor, asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
        while True:
            blocking = set(await monitor.scalar(query, {"pid": backend}) or [])
            if blocking or request.done():
                return blocking


async def replies_on(committed: Committed, ticket_ids: list[uuid.UUID]) -> list[ReplyEmailStatus]:
    async with committed.sessions() as session:
        statement = select(SupportTicketReply.email_status).where(
            SupportTicketReply.ticket_id.in_(ticket_ids)
        )
        return list((await session.scalars(statement)).all())


@pytest.fixture
async def other_staff(
    committed: Committed, committed_world: tuple[Party, SupportTicket]
) -> AsyncIterator[Party]:
    """A second staff member, with real commits. It depends on committed_world on purpose: it is
    torn down first, so this member's replies are gone before that fixture deletes the tickets."""
    async with committed.sessions() as session:
        staff_id = await make_staff(
            session, email=f"second-{uuid.uuid4().hex}@example.com", role=UserRole.AGENT
        )
    try:
        yield Party(staff_id, headers_for(staff_id, UserRole.AGENT))
    finally:
        async with committed.sessions() as session:
            await session.execute(
                delete(SupportTicketReply).where(SupportTicketReply.staff_user_id == staff_id)
            )
            await revoke_all(session, staff_id)
            await session.execute(delete(User).where(User.id == staff_id))
            await session.commit()


@pytest.mark.parametrize("held", ["send", "resend"])
async def test_a_held_request_of_one_staff_member_does_not_stop_another_members(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    other_staff: Party,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
    held: str,
) -> None:
    """Two staff members, different tickets. One member's request is paused holding its row and
    that member's own budget; the other member's send and resend need neither, and the day's cap
    is taken last, so they answer while the first is still paused. With the cap taken before the
    budget in the held path, the paused request would hold the cap and stop every member."""
    first, send_ticket = committed_world
    resend_ticket = await committed_ticket(committed)
    failed_id = await failed_reply(committed, first, resend_ticket, sender)
    others_send_ticket = await committed_ticket(committed)
    others_resend_ticket = await committed_ticket(committed)
    others_failed_id = await failed_reply(committed, other_staff, others_resend_ticket, sender)
    holding, release = hold_after_staff_count(monkeypatch, first.id)

    held_request = asyncio.create_task(
        send_by(committed, first, send_ticket.id)
        if held == "send"
        else resend_by(committed, first, resend_ticket.id, failed_id)
    )
    others: list[asyncio.Task[httpx.Response]] = []
    still_waiting: set[asyncio.Task[httpx.Response]] = set()
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        others = [
            asyncio.create_task(send_by(committed, other_staff, others_send_ticket.id)),
            asyncio.create_task(
                resend_by(committed, other_staff, others_resend_ticket.id, others_failed_id)
            ),
        ]
        # Not cancelled on the bound: a request still waiting is let go below and answers.
        _, still_waiting = await asyncio.wait(others, timeout=WAIT)
        answered_while_held = not held_request.done()
    finally:
        release.set()
    answers = await answers_of(held_request, *others)

    assert still_waiting == set(), "the other member's requests waited for the paused one"
    assert answered_while_held
    assert [answer.status_code for answer in answers] == [201 if held == "send" else 200, 201, 200]
    assert len(sender.sent) == 3  # each email once


async def test_two_staff_members_on_one_ticket_take_it_in_turn(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    other_staff: Party,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two staff members, ONE ticket. The first member's send is paused holding the ticket's
    row; the second member's send on the same ticket is seen waiting for it (as Postgres
    reports), with the second member's resend of a reply on that ticket in flight too. Let go,
    all three answer: nobody holds what another waits for."""
    first, ticket = committed_world
    failed_id = await failed_reply(committed, other_staff, ticket, sender)
    holding, release = hold_after_staff_count(monkeypatch, first.id)
    backends = Backends.watching(monkeypatch)

    requests = [asyncio.create_task(send_by(committed, first, ticket.id))]
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        requests.append(asyncio.create_task(send_by(committed, other_staff, ticket.id)))
        await wait_until_blocked(
            committed.sessions,
            waiter=await backends.of(ticket.id, 1),
            holder=await backends.of(ticket.id, 0),
        )
        requests.append(
            asyncio.create_task(resend_by(committed, other_staff, ticket.id, failed_id))
        )
    finally:
        release.set()
    answers = await answers_of(*requests)

    assert [answer.status_code for answer in answers] == [201, 201, 200]
    assert len(sender.sent) == 3
    # The ticket holds the three replies, every one of them sent once.
    assert await replies_on(committed, [ticket.id]) == [ReplyEmailStatus.SENT] * 3


async def test_two_staff_members_sending_and_resending_at_once_all_get_through(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    other_staff: Party,
    sender: FakeSender,
) -> None:
    """The crowd, with two members and nothing held: each sends on the ticket they share and
    on one of their own, and sends again a failed reply on the shared ticket and on another."""
    first, shared = committed_world
    requests: list[Coroutine[Any, Any, httpx.Response]] = []
    expected: list[int] = []
    for staff in (first, other_staff):
        shared_failed = [await failed_reply(committed, staff, shared, sender) for _ in range(2)]
        own = await committed_ticket(committed)
        own_failed = await failed_reply(committed, staff, own, sender)
        new = await committed_ticket(committed)
        requests += [send_by(committed, staff, shared.id) for _ in range(2)]
        requests.append(send_by(committed, staff, new.id))
        expected += [201] * 3
        requests += [resend_by(committed, staff, shared.id, reply_id) for reply_id in shared_failed]
        requests.append(resend_by(committed, staff, own.id, own_failed))
        expected += [200] * 3

    answers = await asyncio.wait_for(asyncio.gather(*requests, return_exceptions=True), WAIT * 3)

    failures = [answer for answer in answers if not isinstance(answer, httpx.Response)]
    assert failures == [], f"a request died (a deadlock ends one with an error): {failures}"
    assert [a.status_code for a in answers if isinstance(a, httpx.Response)] == expected
    assert len(sender.sent) == 12
    # The shared ticket: four replies that had failed and four new ones, all sent now.
    assert await replies_on(committed, [shared.id]) == [ReplyEmailStatus.SENT] * 8


# The staff member's users row, held by another transaction in each strength.
ROW_LOCKS: Final = {
    "FOR UPDATE": "SELECT id FROM users WHERE id = :id FOR UPDATE",
    "FOR NO KEY UPDATE": "SELECT id FROM users WHERE id = :id FOR NO KEY UPDATE",
}


@pytest.mark.parametrize("lock", list(ROW_LOCKS))
async def test_a_held_lock_on_the_staff_members_own_row_never_deadlocks_their_requests(
    committed: Committed,
    committed_world: tuple[Party, SupportTicket],
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
    lock: str,
) -> None:
    """Another transaction holds the staff member's users row while that member's send and
    resend start: FOR UPDATE (what an account deletion takes) or FOR NO KEY UPDATE (a
    deactivation, #722, and a permission's change, #723). Each asks for that row right after
    its own (#909), so each waits for the holder, as Postgres reports, with neither the
    member's budget nor the cap in hand: nobody else's email waits behind them. Nothing waits
    in a circle: the row let go, both answer."""
    staff, send_ticket = committed_world
    resend_ticket = await committed_ticket(committed)
    failed_id = await failed_reply(committed, staff, resend_ticket, sender)
    backends = Backends.watching(monkeypatch)

    requests: list[asyncio.Task[httpx.Response]] = []
    async with committed.sessions() as holder:
        await holder.execute(text(ROW_LOCKS[lock]), {"id": staff.id})
        holder_pid = await backend_pid(holder)
        try:
            requests.append(asyncio.create_task(send_by(committed, staff, send_ticket.id)))
            send_pid = await backends.of(send_ticket.id)
            send_waits_for = await blockers_once_settled(committed, requests[0], send_pid)
            requests.append(
                asyncio.create_task(resend_by(committed, staff, resend_ticket.id, failed_id))
            )
            resend_waits_for = await blockers_once_settled(
                committed, requests[1], await backends.of(failed_id)
            )
            in_hand = await advisory_locks(committed, granted=True)
        finally:
            await holder.rollback()
    answers = await answers_of(*requests)

    assert [answer.status_code for answer in answers] == [201, 200]
    assert len(sender.sent) == 2
    # The contention was real, and the resend did not queue behind the send.
    assert send_waits_for == resend_waits_for == {holder_pid}
    assert in_hand == 0  # neither had a budget or the cap


# --- The writer's account deletion: an erase takes no advisory lock ----------------------------


@dataclass(frozen=True)
class Erasable:
    """A customer who signed up for real, two tickets of theirs and two staff members."""

    first: Party
    second: Party
    send_ticket: SupportTicket
    resend_ticket: SupportTicket

    @property
    def ticket_ids(self) -> list[uuid.UUID]:
        return [self.send_ticket.id, self.resend_ticket.id]


@pytest.fixture
async def erasable(world: World, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Erasable]:
    """The replies on the tickets and the second staff member are deleted afterwards (the
    world's purge deletes the tickets and its own agent, and a reply would hold them). The staff
    audit writes are recorded nowhere: audit_log is append-only, so a committed row could never
    be deleted."""

    async def recorded(self: AuditService, *args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(AuditService, "record_staff_action", recorded)
    async with world.sessions() as session:
        tickets = [
            SupportTicket(
                user_id=world.customer.id,
                role=TicketRole.CUSTOMER,
                topic=TicketTopic.PAYMENT,
                message=WRITER_MESSAGE,
            )
            for _ in range(2)
        ]
        session.add_all(tickets)
        await session.flush()
        second_id = await make_staff(  # commits
            session, email=f"second-{uuid.uuid4().hex}@example.com", role=UserRole.AGENT
        )
    try:
        yield Erasable(
            first=Party(world.agent_id, headers_for(world.agent_id, UserRole.AGENT)),
            second=Party(second_id, headers_for(second_id, UserRole.AGENT)),
            send_ticket=tickets[0],
            resend_ticket=tickets[1],
        )
    finally:
        async with world.sessions() as session:
            await session.execute(
                delete(SupportTicketReply).where(
                    SupportTicketReply.ticket_id.in_([ticket.id for ticket in tickets])
                )
            )
            await revoke_all(session, second_id)
            await session.execute(delete(User).where(User.id == second_id))
            await session.commit()


async def nothing_is_left(committed: Committed, erasable: Erasable) -> None:
    """The erasure's outcome, whatever the order was: no reply on the writer's tickets, and
    their messages replaced."""
    assert await replies_on(committed, erasable.ticket_ids) == []
    async with committed.sessions() as session:
        messages = await session.scalars(
            select(SupportTicket.message).where(SupportTicket.id.in_(erasable.ticket_ids))
        )
        assert list(messages) == [ERASED_TEXT, ERASED_TEXT]


async def test_an_erase_waits_for_a_send_and_a_resend_in_flight_and_deletes_what_they_wrote(
    committed: Committed,
    world: World,
    erasable: Erasable,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One member's send has inserted and not committed (it holds its ticket's row); another
    member's resend is paused holding its reply's row. The writer's deletion then erases: its
    ticket UPDATE is seen waiting for the send; the send let go, its reply DELETE is seen
    waiting for the resend; the resend let go, the deletion ends. Each waits for the other in
    one direction only, so nothing is a deadlock, and no reply outlives the erasure."""
    failed_id = await failed_reply(committed, erasable.second, erasable.resend_ticket, sender)
    add, lock_for_deletion = SupportReplyRepository.add, UserService.get_for_update
    inserted, release_send, deletion_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
    deletion: dict[str, int] = {}

    async def held_add(repo: SupportReplyRepository, reply: SupportTicketReply) -> Any:
        added = await add(repo, reply)
        inserted.set()
        await release_send.wait()
        return added

    async def deleting(self: UserService, user_id: uuid.UUID) -> Any:
        # Read inside the transaction that will wait: it keeps its connection until its end.
        deletion["pid"] = await backend_pid(self._session)
        deletion_started.set()
        return await lock_for_deletion(self, user_id)

    monkeypatch.setattr(SupportReplyRepository, "add", held_add)
    monkeypatch.setattr(UserService, "get_for_update", deleting)
    holding, release_resend = hold_after_staff_count(monkeypatch, erasable.second.id)
    backends = Backends.watching(monkeypatch)

    requests = [asyncio.create_task(send_by(committed, erasable.first, erasable.send_ticket.id))]
    try:
        await asyncio.wait_for(inserted.wait(), WAIT)
        requests.append(
            asyncio.create_task(
                resend_by(committed, erasable.second, erasable.resend_ticket.id, failed_id)
            )
        )
        await asyncio.wait_for(holding.wait(), WAIT)
        send_pid = await backends.of(erasable.send_ticket.id)
        resend_pid = await backends.of(failed_id)
        requests.append(asyncio.create_task(delete_account(world.client, world.customer)))
        await asyncio.wait_for(deletion_started.wait(), WAIT)
        await wait_until_blocked(committed.sessions, waiter=deletion["pid"], holder=send_pid)
        release_send.set()
        await wait_until_blocked(committed.sessions, waiter=deletion["pid"], holder=resend_pid)
    finally:
        release_send.set()
        release_resend.set()
    sent, resent, deleted = await answers_of(*requests)

    assert deleted.status_code == 204, deleted.text
    # Each staff member's own answer is their reply, or a 404 when the deletion had removed it
    # before the request read it back: nothing here depends on which.
    assert sent.status_code in (201, 404), sent.text
    assert resent.status_code in (200, 404), resent.text
    # Both attempts were claimed and committed before the erasure reached them: both went out.
    assert len(sender.sent) == 2
    await nothing_is_left(committed, erasable)


async def test_a_send_and_a_resend_that_waited_for_an_erase_write_nothing(
    committed: Committed,
    world: World,
    erasable: Erasable,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other order: the deletion has erased the tickets and deleted the replies and not
    committed. One member's send and another's resend are both seen waiting for it (the
    ticket's row, the reply's row); then it commits. The send reads a deleted account (409),
    the resend finds no reply (404): no email, no reply, no deadlock."""
    failed_id = await failed_reply(committed, erasable.second, erasable.resend_ticket, sender)
    erased, both_waiting = asyncio.Event(), asyncio.Event()
    deletion: dict[str, int] = {}

    async def erasing(session: AsyncSession, user_id: uuid.UUID) -> int:
        count = await erase_messages(session, user_id)
        deletion["pid"] = await backend_pid(session)
        erased.set()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await both_waiting.wait()
        return count

    monkeypatch.setattr("app.modules.accounts.eraser.erase_messages", erasing)
    backends = Backends.watching(monkeypatch)

    requests = [asyncio.create_task(delete_account(world.client, world.customer))]
    try:
        await asyncio.wait_for(erased.wait(), WAIT)
        requests.append(
            asyncio.create_task(send_by(committed, erasable.first, erasable.send_ticket.id))
        )
        requests.append(
            asyncio.create_task(
                resend_by(committed, erasable.second, erasable.resend_ticket.id, failed_id)
            )
        )
        for row_id in (erasable.send_ticket.id, failed_id):
            await wait_until_blocked(
                committed.sessions, waiter=await backends.of(row_id), holder=deletion["pid"]
            )
    finally:
        both_waiting.set()
    deleted, sent, resent = await answers_of(*requests)

    assert deleted.status_code == 204, deleted.text
    assert (sent.status_code, sent.json()["error"]["code"]) == (409, "no_recipient")
    assert (resent.status_code, resent.json()["error"]["code"]) == (404, "reply_not_found")
    assert sender.sent == []
    await nothing_is_left(committed, erasable)


async def test_an_erase_among_sends_and_resends_of_two_staff_members_leaves_nothing_behind(
    committed: Committed, world: World, erasable: Erasable, sender: FakeSender
) -> None:
    """The crowd, with nothing held: the writer's deletion started together with both members'
    sends on both tickets and their resends. Whichever gets to a row first, every request
    answers (never a 500) and the tables end as the erasure leaves them."""
    failed = [
        (staff, await failed_reply(committed, staff, erasable.resend_ticket, sender))
        for staff in (erasable.first, erasable.second)
    ]
    sends = [
        send_by(committed, staff, ticket_id)
        for staff in (erasable.first, erasable.second)
        for ticket_id in erasable.ticket_ids
    ]
    resends = [
        resend_by(committed, staff, erasable.resend_ticket.id, reply_id)
        for staff, reply_id in failed
    ]

    answers = await asyncio.wait_for(
        asyncio.gather(
            delete_account(world.client, world.customer), *sends, *resends, return_exceptions=True
        ),
        WAIT * 3,
    )

    failures = [answer for answer in answers if not isinstance(answer, httpx.Response)]
    assert failures == [], f"a request died (a deadlock ends one with an error): {failures}"
    statuses = [answer.status_code for answer in answers if isinstance(answer, httpx.Response)]
    assert statuses[0] == 204
    # A send: its reply (201), the reply already deleted when read back (404), or no recipient
    # left (409). A resend: sent again (200), or its reply gone (404).
    assert set(statuses[1:5]) <= {201, 404, 409}, statuses
    assert set(statuses[5:]) <= {200, 404}, statuses
    await nothing_is_left(committed, erasable)
