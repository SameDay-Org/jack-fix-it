"""A person's email answer (#878) against everything else that writes its ticket, on real commits
and separate connections: copies of itself, the caps, a staff reply, a resend, a status change and
the writer's account deletion, in both orders. The order of the locks is support.inbound's: the
ticket's row, then the hourly cap's advisory lock, and nothing else.

Nothing here sleeps: a request is paused on an event, and "it waits" is what Postgres reports
(pg_blocking_pids). audit_log is append-only, so a committed row could never be deleted: the audit
writes are recorded instead, and the two caps, which count audit rows, count the answers' table in
the tests that need them. tests/test_support_inbound_api.py proves that they count audit rows."""

import asyncio
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Coroutine
from datetime import timedelta
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction, AuditEntity, AuditState
from app.modules.support.erasure import erase_messages
from app.modules.support.models import (
    SupportTicket,
    SupportTicketInboundMessage,
    SupportTicketReply,
    TicketStatus,
)
from app.modules.support.repository import (
    NewInboundMessage,
    SupportInboundRepository,
    SupportReplyRepository,
    SupportTicketRepository,
)
from app.modules.users.service import UserService
from app.modules.users.types import ERASED_TEXT
from app.rate_limit import RedisRateLimiter, get_rate_limiter
from tests.conftest import (
    TEST_WEB_SERVICE_SETTINGS,
    Committed,
    backend_pid,
    make_settings,
    wait_until_blocked,
)
from tests.job_world import Party
from tests.test_account_deletion import World, delete_account, world
from tests.test_rate_limit import key_prefix, redis_client
from tests.test_support_inbound_api import (
    ANSWER,
    EMAIL_FROM,
    RECEIVED,
    REPLY_TO,
    SECRET,
    FakeReader,
    content,
    deliver,
    event,
    limiter,
    reader,
)
from tests.test_support_replies_api import (
    STAFF,
    VISITOR_EMAIL,
    FakeSender,
    committed_ticket,
    committed_world,
    failed_reply,
    sender,
)
from tests.test_support_reply_lock_order import (
    WAIT,
    Backends,
    Erasable,
    answers_of,
    erasable,
    hold_after_staff_count,
    other_staff,
    resend_by,
    send_by,
)

# Fixtures, used by name.
__all__ = [
    "committed_world",
    "erasable",
    "key_prefix",
    "limiter",
    "other_staff",
    "reader",
    "redis_client",
    "sender",
    "world",
]

COPIES: Final = 8
PER_TICKET: Final = 3
# Fewer than the connections the test's pool opens at first (5): the deliveries that count
# together, were nothing to hold them, are then more than the cap.
HOURLY: Final = 4
READS_PER_TICKET: Final = 3  # in the tests of the read budget, which ask for `few_reads`


@pytest.fixture
def settings() -> Settings:
    # Nothing but the two caps on stored answers is near: every other limit is far away. The
    # account deletion's second erasure runs at once, as in the deletion's own tests.
    return make_settings(
        **TEST_WEB_SERVICE_SETTINGS,
        support_reply_to=REPLY_TO,
        email_from=EMAIL_FROM,
        resend_api_key="re_test_sending_key_not_real",
        support_reply_max_per_ticket=50,
        support_reply_daily_limit_per_staff=50,
        support_reply_daily_cap=100,
        account_deletion_settle_seconds=0,
        rate_limit_timeout_seconds=10,  # a loaded machine is no outage of Redis
        support_inbound_enabled=True,
        support_inbound_webhook_secret=SECRET,
        support_inbound_api_key="re_test_inbound_key_not_real",
        support_inbound_max_per_ticket_per_day=PER_TICKET,
        support_inbound_hourly_cap=HOURLY,
        support_inbound_fetch_max_per_ticket_per_day=100,
        support_inbound_fetch_hourly_cap=1_000,
    )


Audited = list[tuple[AuditAction, uuid.UUID, AuditState, AuditState]]


@pytest.fixture(autouse=True)
def audited(monkeypatch: pytest.MonkeyPatch) -> Audited:
    """The answers' audit rows, recorded and not written."""
    rows: Audited = []

    async def record(
        self: AuditService,
        action: AuditAction,
        entity: AuditEntity,
        before: AuditState,
        after: AuditState,
    ) -> None:
        rows.append((action, entity.id, before, after))

    monkeypatch.setattr(AuditService, "record_system_event", record)
    return rows


@pytest.fixture
def counted_in_the_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """The two caps count the answers stored (the audit rows they count are not written here)."""

    async def of_ticket(
        self: SupportInboundRepository, ticket_id: uuid.UUID, window: timedelta
    ) -> int:
        return await _count(self._session, ticket_id)

    async def of_all(self: SupportInboundRepository, window: timedelta) -> int:
        return await _count(self._session, None)

    monkeypatch.setattr(SupportInboundRepository, "count_for_ticket_since", of_ticket)
    monkeypatch.setattr(SupportInboundRepository, "count_all_since", of_all)


@pytest.fixture(params=["redis", "in_memory"])
def few_reads(
    request: pytest.FixtureRequest,
    app: FastAPI,
    settings: Settings,
    limiter: object,
    redis_client: Redis,
    key_prefix: str,
) -> None:
    """A ticket has READS_PER_TICKET reads, counted by the real Redis too: there, calls at once
    really are."""
    settings.support_inbound_fetch_max_per_ticket_per_day = READS_PER_TICKET
    if request.param == "redis":
        real = RedisRateLimiter(redis_client, prefix=key_prefix, clock=lambda: 1_000.0)
        app.dependency_overrides[get_rate_limiter] = lambda: real


async def _count(session: AsyncSession, ticket_id: uuid.UUID | None) -> int:
    statement = select(func.count()).select_from(SupportTicketInboundMessage)
    if ticket_id is not None:
        statement = statement.where(SupportTicketInboundMessage.ticket_id == ticket_id)
    return int(await session.scalar(statement) or 0)


@pytest.fixture
async def visitor(
    committed: Committed, committed_world: tuple[Party, SupportTicket]
) -> AsyncIterator[tuple[Party, uuid.UUID]]:
    """A staff member and a visitor's ticket. Torn down before committed_world, which deletes
    the tickets: an answer would hold them."""
    staff, ticket = committed_world
    try:
        yield staff, ticket.id
    finally:
        async with committed.sessions() as session:
            tickets = select(SupportTicket.id).where(SupportTicket.contact_email == VISITOR_EMAIL)
            await session.execute(
                delete(SupportTicketInboundMessage).where(
                    SupportTicketInboundMessage.ticket_id.in_(tickets)
                )
            )
            await session.commit()


@pytest.fixture
async def writer(committed: Committed, erasable: Erasable) -> AsyncIterator[Erasable]:
    """A signed-up customer with two tickets; torn down before the tickets are deleted."""
    try:
        yield erasable
    finally:
        async with committed.sessions() as session:
            await session.execute(
                delete(SupportTicketInboundMessage).where(
                    SupportTicketInboundMessage.ticket_id.in_(erasable.ticket_ids)
                )
            )
            await session.commit()


async def address_of_ticket(committed: Committed, ticket_id: uuid.UUID) -> str:
    """Gives the ticket a token, as a staff reply does, and answers its reply address."""
    token = uuid.uuid4().hex
    async with committed.sessions() as session:
        await session.execute(
            update(SupportTicket).where(SupportTicket.id == ticket_id).values(reply_token=token)
        )
        await session.commit()
    return f"help-878+{token}@support.example.com"


async def answers_on(
    committed: Committed, ticket_id: uuid.UUID
) -> list[SupportTicketInboundMessage]:
    async with committed.sessions() as session:
        statement = select(SupportTicketInboundMessage).where(
            SupportTicketInboundMessage.ticket_id == ticket_id
        )
        return list((await session.scalars(statement)).all())


async def replies_to(committed: Committed, ticket_id: uuid.UUID) -> int:
    async with committed.sessions() as session:
        return int(
            await session.scalar(
                select(func.count())
                .select_from(SupportTicketReply)
                .where(SupportTicketReply.ticket_id == ticket_id)
            )
            or 0
        )


async def ticket_now(committed: Committed, ticket_id: uuid.UUID) -> SupportTicket:
    async with committed.sessions() as session:
        return (
            await session.scalars(select(SupportTicket).where(SupportTicket.id == ticket_id))
        ).one()


def set_status(
    committed: Committed, staff: Party, ticket_id: uuid.UUID, status: TicketStatus
) -> Coroutine[Any, Any, httpx.Response]:
    return committed.client.patch(
        f"{STAFF}/{ticket_id}", json={"status": status.value}, headers=staff.headers
    )


def together(reader: FakeReader, parties: int) -> None:
    """Every delivery waits in the provider's read until `parties` of them are there: all have
    passed the checks that come before the write, none has written."""
    barrier = asyncio.Barrier(parties)

    async def meet() -> None:
        async with asyncio.timeout(WAIT):
            await barrier.wait()

    reader.on_read = meet


def hold_the_answer_once_inserted(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[asyncio.Event, asyncio.Event]:
    """Pauses the first answer right after its insert: it holds the ticket's row and the hourly
    cap's lock, not committed. Returns (holding, release)."""
    add = SupportInboundRepository.add
    holding, release = asyncio.Event(), asyncio.Event()

    async def held_add(self: SupportInboundRepository, message: NewInboundMessage) -> Any:
        added = await add(self, message)
        if not holding.is_set():
            holding.set()
            await release.wait()
        return added

    monkeypatch.setattr(SupportInboundRepository, "add", held_add)
    return holding, release


def hold_the_mail_before_its_insert(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[asyncio.Event, asyncio.Event]:
    """Pauses the first mail with its ticket's row locked, before the hourly cap's lock and its
    insert. Returns (holding, release)."""
    lock_cap = SupportInboundRepository.lock_cap
    holding, release = asyncio.Event(), asyncio.Event()

    async def held_lock(self: SupportInboundRepository) -> None:
        if not holding.is_set():
            holding.set()
            await release.wait()
        await lock_cap(self)

    monkeypatch.setattr(SupportInboundRepository, "lock_cap", held_lock)
    return holding, release


# --- Copies of one email ----------------------------------------------------------------------


async def test_eight_concurrent_copies_of_one_webhook_store_exactly_one_message(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    reader: FakeReader,
    audited: Audited,
) -> None:
    _, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    payload = event(address, email_id=f"email-{uuid.uuid4().hex}")
    together(reader, COPIES)

    answers = await answers_of(
        *[asyncio.create_task(deliver(committed.client, payload)) for _ in range(COPIES)]
    )

    assert [(a.status_code, a.json()) for a in answers] == [(200, RECEIVED)] * COPIES
    assert len(reader.asked) == COPIES  # every copy got as far as the write
    [message] = await answers_on(committed, ticket_id)
    assert message.body == ANSWER
    assert len(audited) == 1
    assert audited[0][3]["inbound_message_id"] == str(message.id)


async def test_concurrent_events_that_name_one_email_for_many_tickets_store_it_once(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    reader: FakeReader,
    audited: Audited,
) -> None:
    """Each event locks a ticket of its own, so no row lock puts them in order, and all read
    "not stored" before any insert: the unique index decides, without an error."""
    tickets = [visitor[1]] + [(await committed_ticket(committed)).id for _ in range(4)]
    addresses = [await address_of_ticket(committed, ticket_id) for ticket_id in tickets]
    email_id = f"email-{uuid.uuid4().hex}"
    together(reader, len(tickets))
    exists, checked = SupportInboundRepository.exists, asyncio.Barrier(len(tickets))
    calls: Counter[int] = Counter()

    async def all_check_before_any_insert(self: SupportInboundRepository, checked_id: str) -> bool:
        found = await exists(self, checked_id)
        calls[id(self)] += 1
        if calls[id(self)] == 2:  # the check under the ticket's lock
            async with asyncio.timeout(WAIT):
                await checked.wait()
        return found

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SupportInboundRepository, "exists", all_check_before_any_insert)
        answers = await answers_of(
            *[
                asyncio.create_task(deliver(committed.client, event(address, email_id=email_id)))
                for address in addresses
            ]
        )

    assert [a.status_code for a in answers] == [200] * len(tickets)
    stored = [len(await answers_on(committed, ticket_id)) for ticket_id in tickets]
    assert sorted(stored) == [0] * (len(tickets) - 1) + [1]
    assert len(audited) == 1
    assert audited[0][1] == tickets[stored.index(1)]


# --- The ticket's reads under concurrency -----------------------------------------------------


@pytest.mark.usefixtures("few_reads")
@pytest.mark.parametrize("copies", [2, COPIES])
async def test_copies_at_once_of_a_mail_its_ticket_has_no_read_for_are_all_dropped(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    reader: FakeReader,
    audited: Audited,
    copies: int,
) -> None:
    """Whichever comes first is refused, and none of the others may take that for "let in"."""
    _, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    reader.answer = content(headers={"auto-submitted": "auto-replied"})
    for _ in range(READS_PER_TICKET):
        assert (await deliver(committed.client, event(address))).status_code == 200
    assert len(reader.asked) == READS_PER_TICKET
    reader.answer = content()
    payload = event(address)

    answers = await answers_of(
        *[asyncio.create_task(deliver(committed.client, payload)) for _ in range(copies)]
    )

    assert [(a.status_code, a.json()) for a in answers] == [(200, RECEIVED)] * copies
    assert len(reader.asked) == READS_PER_TICKET
    assert await answers_on(committed, ticket_id) == []
    assert audited == []


@pytest.mark.usefixtures("few_reads")
async def test_copies_at_once_share_the_last_read_of_their_ticket(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    reader: FakeReader,
    audited: Audited,
) -> None:
    """One place is left, and all the copies are of the mail that takes it: none is refused, one
    is stored, and there is none left for another mail."""
    _, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    reader.answer = content(headers={"auto-submitted": "auto-replied"})
    for _ in range(READS_PER_TICKET - 1):
        assert (await deliver(committed.client, event(address))).status_code == 200
    reader.answer = content()
    payload = event(address)
    together(reader, COPIES)

    answers = await answers_of(
        *[asyncio.create_task(deliver(committed.client, payload)) for _ in range(COPIES)]
    )

    assert [a.status_code for a in answers] == [200] * COPIES
    assert reader.asked.count(payload["data"]["email_id"]) == COPIES
    [message] = await answers_on(committed, ticket_id)
    assert message.provider_email_id == payload["data"]["email_id"]
    reader.on_read = None
    another = event(address)
    assert (await deliver(committed.client, another)).status_code == 200
    assert another["data"]["email_id"] not in reader.asked
    assert len(audited) == 1


@pytest.mark.usefixtures("few_reads")
async def test_mails_and_their_copies_at_once_never_pass_their_tickets_reads(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    reader: FakeReader,
    audited: Audited,
) -> None:
    _, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    mails = [event(address) for _ in range(COPIES)]

    answers = await answers_of(
        *[asyncio.create_task(deliver(committed.client, mail)) for mail in mails * 3]
    )

    assert [a.status_code for a in answers] == [200] * COPIES * 3
    assert len(set(reader.asked)) == READS_PER_TICKET
    # Each mail that was let in is stored, once; the copies of the others brought none of them in.
    kept = [message.provider_email_id for message in await answers_on(committed, ticket_id)]
    assert sorted(kept) == sorted(set(reader.asked))
    assert len(audited) == READS_PER_TICKET


# --- One transaction --------------------------------------------------------------------------


async def test_an_answer_whose_audit_fails_is_not_stored_and_the_next_delivery_stores_it(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    reader: FakeReader,
    audited: Audited,
) -> None:
    """The caps count audit rows: an answer stored without one would never be counted."""
    staff, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    closed = await set_status(committed, staff, ticket_id, TicketStatus.CLOSED)
    assert closed.status_code == 200
    payload = event(address)

    async def fails(self: AuditService, *args: object) -> None:
        raise RuntimeError("an audit write that fails")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(AuditService, "record_system_event", fails)
        refused = await deliver(committed.client, payload)

    assert refused.status_code == 500
    assert await answers_on(committed, ticket_id) == []
    assert (await ticket_now(committed, ticket_id)).status is TicketStatus.CLOSED

    assert (await deliver(committed.client, payload)).status_code == 200
    assert len(await answers_on(committed, ticket_id)) == 1
    assert (await ticket_now(committed, ticket_id)).status is TicketStatus.OPEN
    assert len(audited) == 1


# --- The caps under concurrency ---------------------------------------------------------------


@pytest.mark.usefixtures("counted_in_the_table")
async def test_concurrent_answers_never_pass_the_tickets_cap(
    committed: Committed, visitor: tuple[Party, uuid.UUID], reader: FakeReader, audited: Audited
) -> None:
    _, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    together(reader, COPIES)

    answers = await answers_of(
        *[asyncio.create_task(deliver(committed.client, event(address))) for _ in range(COPIES)]
    )

    assert [a.status_code for a in answers] == [200] * COPIES
    assert len(await answers_on(committed, ticket_id)) == PER_TICKET
    assert len(audited) == PER_TICKET


@pytest.mark.usefixtures("counted_in_the_table")
async def test_concurrent_answers_on_many_tickets_never_pass_the_hourly_cap(
    committed: Committed, visitor: tuple[Party, uuid.UUID], reader: FakeReader, audited: Audited
) -> None:
    """One answer per ticket: only the hourly cap, under its own lock, holds them back."""
    tickets = [visitor[1]] + [(await committed_ticket(committed)).id for _ in range(COPIES - 1)]
    addresses = [await address_of_ticket(committed, ticket_id) for ticket_id in tickets]
    together(reader, COPIES)

    answers = await answers_of(
        *[asyncio.create_task(deliver(committed.client, event(to))) for to in addresses]
    )

    assert [a.status_code for a in answers] == [200] * COPIES
    stored = [len(await answers_on(committed, ticket_id)) for ticket_id in tickets]
    assert sum(stored) == HOURLY
    assert max(stored) == 1
    assert len(audited) == HOURLY


@pytest.mark.usefixtures("counted_in_the_table")
async def test_an_answer_that_waited_for_the_hours_last_place_is_dropped(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    reader: FakeReader,
    audited: Audited,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hour has one place left. The answer that takes it is inserted and not committed: one
    on another ticket, whose row nobody holds, is seen waiting for the cap's lock. Without the
    lock it would count the committed answers alone, and take the same place."""
    tickets = [visitor[1]] + [(await committed_ticket(committed)).id for _ in range(3)]
    addresses = [await address_of_ticket(committed, ticket_id) for ticket_id in tickets]
    for address in [addresses[0]] * PER_TICKET + [addresses[1]] * (HOURLY - 1 - PER_TICKET):
        assert (await deliver(committed.client, event(address))).status_code == 200
    holding, release = hold_the_answer_once_inserted(monkeypatch)
    backends = Backends.watching(monkeypatch)
    requests = [asyncio.create_task(deliver(committed.client, event(addresses[2])))]
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        requests.append(asyncio.create_task(deliver(committed.client, event(addresses[3]))))
        await wait_until_blocked(
            committed.sessions,
            waiter=await backends.of(tickets[3]),
            holder=await backends.of(tickets[2]),
        )
    finally:
        release.set()
    last, late = await answers_of(*requests)

    assert (last.status_code, late.status_code) == (200, 200)
    assert len(await answers_on(committed, tickets[2])) == 1
    assert await answers_on(committed, tickets[3]) == []
    assert len(audited) == HOURLY


# --- Nothing is held while the provider is read -----------------------------------------------


async def test_no_transaction_and_no_lock_is_held_while_the_provider_is_read(
    committed: Committed, visitor: tuple[Party, uuid.UUID], reader: FakeReader
) -> None:
    _, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    open_transactions: list[int] = []

    async def look() -> None:
        async with committed.sessions() as other:
            # NOWAIT: a row anyone holds is an error here, not a wait.
            await other.execute(
                text("SELECT id FROM support_tickets WHERE id = :id FOR UPDATE NOWAIT"),
                {"id": ticket_id},
            )
            open_transactions.append(
                int(
                    await other.scalar(
                        text(
                            "SELECT count(*) FROM pg_stat_activity WHERE xact_start IS NOT NULL "
                            "AND datname = current_database() AND pid <> pg_backend_pid() "
                            "AND backend_type = 'client backend'"
                        )
                    )
                    or 0
                )
            )

    reader.on_read = look

    assert (await deliver(committed.client, event(address))).status_code == 200
    assert open_transactions == [0]
    assert len(await answers_on(committed, ticket_id)) == 1


# --- Against a staff reply --------------------------------------------------------------------


async def test_an_answer_that_waited_for_a_staff_reply_reopens_the_ticket(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    sender: FakeSender,
    reader: FakeReader,
    audited: Audited,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reply holds the ticket's row; the answer is seen waiting for it. The reply moves the
    ticket to in progress, then the answer moves it back to open: the last writer read what the
    other wrote (its audit row says so)."""
    staff, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    add = SupportReplyRepository.add
    holding, release = asyncio.Event(), asyncio.Event()

    async def held_add(self: SupportReplyRepository, reply: SupportTicketReply) -> Any:
        added = await add(self, reply)
        holding.set()
        await release.wait()
        return added

    monkeypatch.setattr(SupportReplyRepository, "add", held_add)
    backends = Backends.watching(monkeypatch)
    requests = [asyncio.create_task(send_by(committed, staff, ticket_id))]
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        requests.append(asyncio.create_task(deliver(committed.client, event(address))))
        await wait_until_blocked(
            committed.sessions,
            waiter=await backends.of(ticket_id, 1),
            holder=await backends.of(ticket_id, 0),
        )
    finally:
        release.set()
    sent, delivered = await answers_of(*requests)

    assert (sent.status_code, delivered.status_code) == (201, 200)
    assert await replies_to(committed, ticket_id) == 1
    assert len(await answers_on(committed, ticket_id)) == 1
    assert (await ticket_now(committed, ticket_id)).status is TicketStatus.OPEN
    assert [(before["status"], after["status"]) for _, _, before, after in audited] == [
        ("in_progress", "open")
    ]


async def test_a_staff_reply_that_waited_for_an_answer_keeps_both(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    sender: FakeSender,
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staff, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    holding, release = hold_the_answer_once_inserted(monkeypatch)
    backends = Backends.watching(monkeypatch)
    requests = [asyncio.create_task(deliver(committed.client, event(address)))]
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        requests.append(asyncio.create_task(send_by(committed, staff, ticket_id)))
        await wait_until_blocked(
            committed.sessions,
            waiter=await backends.of(ticket_id, 1),
            holder=await backends.of(ticket_id, 0),
        )
    finally:
        release.set()
    delivered, sent = await answers_of(*requests)

    assert (delivered.status_code, sent.status_code) == (200, 201)
    assert await replies_to(committed, ticket_id) == 1
    assert len(await answers_on(committed, ticket_id)) == 1
    assert (await ticket_now(committed, ticket_id)).status is TicketStatus.IN_PROGRESS
    # The ticket had a token already: the reply went out with that one.
    assert [message.reply_to for message in sender.sent] == [address]


@pytest.mark.parametrize("last", ["mail", "reply"])
async def test_who_wrote_last_is_who_committed_last(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    sender: FakeSender,
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
    last: str,
) -> None:
    """Each is held with the ticket's row locked and its own row not written yet, while the
    other's request begins and waits. Both take their time from the clock under that lock
    (#783): were one of them to keep its transaction's start, the one that waited would look
    older than the one it waited for, and `needs_reply` would be wrong."""
    staff, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    if last == "mail":
        holding, release = hold_after_staff_count(monkeypatch, staff.id)
    else:
        holding, release = hold_the_mail_before_its_insert(monkeypatch)
    backends = Backends.watching(monkeypatch)

    def send() -> Coroutine[Any, Any, httpx.Response]:
        return send_by(committed, staff, ticket_id)

    def arrive() -> Coroutine[Any, Any, httpx.Response]:
        return deliver(committed.client, event(address))

    first, second = (send, arrive) if last == "mail" else (arrive, send)
    requests = [asyncio.create_task(first())]
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        requests.append(asyncio.create_task(second()))
        await wait_until_blocked(
            committed.sessions,
            waiter=await backends.of(ticket_id, 1),
            holder=await backends.of(ticket_id, 0),
        )
    finally:
        release.set()
    answers = await answers_of(*requests)

    assert sorted(answer.status_code for answer in answers) == [200, 201]
    shown = await committed.client.get(f"{STAFF}/{ticket_id}", headers=staff.headers)
    assert (shown.json()["reply_count"], shown.json()["inbound_count"]) == (1, 1)
    assert shown.json()["needs_reply"] is (last == "mail")


async def test_two_first_replies_at_once_give_the_ticket_one_token(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    other_staff: Party,
    sender: FakeSender,
) -> None:
    """Were each to make its own, the first email's answers would find no ticket."""
    staff, ticket_id = visitor
    answers = await answers_of(
        *[
            asyncio.create_task(send_by(committed, who, ticket_id))
            for who in (staff, other_staff, staff, other_staff)
        ]
    )

    assert [answer.status_code for answer in answers] == [201] * 4
    token = (await ticket_now(committed, ticket_id)).reply_token
    assert token is not None
    assert {message.reply_to for message in sender.sent} == {
        f"help-878+{token}@support.example.com"
    }


# --- Against a status change ------------------------------------------------------------------


async def test_an_answer_that_waited_for_a_close_reopens_the_ticket(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    reader: FakeReader,
    audited: Audited,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staff, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    change = SupportTicketRepository.set_status
    holding, release = asyncio.Event(), asyncio.Event()

    async def held_close(self: SupportTicketRepository, row: uuid.UUID, to: TicketStatus) -> Any:
        written = await change(self, row, to)
        if to is TicketStatus.CLOSED:
            holding.set()
            await release.wait()
        return written

    monkeypatch.setattr(SupportTicketRepository, "set_status", held_close)
    backends = Backends.watching(monkeypatch)
    requests = [asyncio.create_task(set_status(committed, staff, ticket_id, TicketStatus.CLOSED))]
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        requests.append(asyncio.create_task(deliver(committed.client, event(address))))
        await wait_until_blocked(
            committed.sessions,
            waiter=await backends.of(ticket_id, 1),
            holder=await backends.of(ticket_id, 0),
        )
    finally:
        release.set()
    closed, delivered = await answers_of(*requests)

    assert (closed.status_code, delivered.status_code) == (200, 200)
    ticket = await ticket_now(committed, ticket_id)
    assert (ticket.status, ticket.closed_at) == (TicketStatus.OPEN, None)
    assert len(await answers_on(committed, ticket_id)) == 1
    assert [before["status"] for _, _, before, _ in audited] == ["closed"]


async def test_a_close_that_waited_for_an_answer_closes_the_ticket_and_keeps_it(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staff, ticket_id = visitor
    address = await address_of_ticket(committed, ticket_id)
    holding, release = hold_the_answer_once_inserted(monkeypatch)
    backends = Backends.watching(monkeypatch)
    requests = [asyncio.create_task(deliver(committed.client, event(address)))]
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        requests.append(
            asyncio.create_task(set_status(committed, staff, ticket_id, TicketStatus.CLOSED))
        )
        await wait_until_blocked(
            committed.sessions,
            waiter=await backends.of(ticket_id, 1),
            holder=await backends.of(ticket_id, 0),
        )
    finally:
        release.set()
    delivered, closed = await answers_of(*requests)

    assert (delivered.status_code, closed.status_code) == (200, 200)
    assert (await ticket_now(committed, ticket_id)).status is TicketStatus.CLOSED
    assert len(await answers_on(committed, ticket_id)) == 1
    # The member who closed it sees the answer that came first in the same response.
    assert [message["body"] for message in closed.json()["inbound_messages"]] == [ANSWER]


# --- Against the writer's account deletion ----------------------------------------------------


async def nothing_is_left(committed: Committed, ticket_id: uuid.UUID) -> None:
    """The erasure's outcome, whatever the order was."""
    ticket = await ticket_now(committed, ticket_id)
    assert (ticket.message, ticket.reply_token) == (ERASED_TEXT, None)
    assert await answers_on(committed, ticket_id) == []


async def test_a_deletion_that_waited_for_an_answer_deletes_it(
    committed: Committed,
    world: World,
    writer: Erasable,
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The answer is inserted and not committed: it holds the ticket's row. The deletion's
    UPDATE of the tickets is seen waiting for it, and its DELETE, which comes after, finds it.
    Answers deleted first would have been read without it, and it would outlive the erasure."""
    ticket_id = writer.send_ticket.id
    address = await address_of_ticket(committed, ticket_id)
    holding, release = hold_the_answer_once_inserted(monkeypatch)
    backends = Backends.watching(monkeypatch)
    lock_for_deletion, started = UserService.get_for_update, asyncio.Event()
    deletion: dict[str, int] = {}

    async def deleting(self: UserService, user_id: uuid.UUID) -> Any:
        deletion["pid"] = await backend_pid(self._session)
        started.set()
        return await lock_for_deletion(self, user_id)

    monkeypatch.setattr(UserService, "get_for_update", deleting)
    requests = [asyncio.create_task(deliver(committed.client, event(address)))]
    try:
        await asyncio.wait_for(holding.wait(), WAIT)
        requests.append(asyncio.create_task(delete_account(world.client, world.customer)))
        await asyncio.wait_for(started.wait(), WAIT)
        await wait_until_blocked(
            committed.sessions, waiter=deletion["pid"], holder=await backends.of(ticket_id)
        )
    finally:
        release.set()
    delivered, deleted = await answers_of(*requests)

    assert (delivered.status_code, deleted.status_code) == (200, 204)
    await nothing_is_left(committed, ticket_id)


async def test_an_answer_that_waited_for_the_deletion_stores_nothing(
    committed: Committed,
    world: World,
    writer: Erasable,
    reader: FakeReader,
    audited: Audited,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other order: the tickets are erased and not committed. The answer matched its token
    before that, and is seen waiting for the ticket's row; let go, it finds no token."""
    ticket_id = writer.send_ticket.id
    address = await address_of_ticket(committed, ticket_id)
    erased, release = asyncio.Event(), asyncio.Event()
    deletion: dict[str, int] = {}

    async def erasing(session: AsyncSession, user_id: uuid.UUID) -> int:
        count = await erase_messages(session, user_id)
        deletion["pid"] = await backend_pid(session)
        erased.set()
        async with asyncio.timeout(WAIT * 3):
            await release.wait()
        return count

    monkeypatch.setattr("app.modules.accounts.eraser.erase_messages", erasing)
    backends = Backends.watching(monkeypatch)
    requests = [asyncio.create_task(delete_account(world.client, world.customer))]
    try:
        await asyncio.wait_for(erased.wait(), WAIT)
        requests.append(asyncio.create_task(deliver(committed.client, event(address))))
        await wait_until_blocked(
            committed.sessions, waiter=await backends.of(ticket_id), holder=deletion["pid"]
        )
    finally:
        release.set()
    deleted, delivered = await answers_of(*requests)

    assert deleted.status_code == 204, deleted.text
    assert (delivered.status_code, delivered.json()) == (200, RECEIVED)
    assert len(reader.asked) == 1  # it had matched: only the write could refuse it
    assert audited == []
    await nothing_is_left(committed, ticket_id)


# --- Everything at once -----------------------------------------------------------------------


async def test_answers_sends_resends_and_status_changes_at_once_all_get_through(
    committed: Committed,
    visitor: tuple[Party, uuid.UUID],
    other_staff: Party,
    sender: FakeSender,
    reader: FakeReader,
) -> None:
    """The crowd on one ticket, nothing held. A lock taken in another order by any of them
    deadlocks some within the second, and a deadlock is a 500 here."""
    staff, ticket_id = visitor
    ticket = await ticket_now(committed, ticket_id)
    failed = [
        (who, await failed_reply(committed, who, ticket, sender))
        for who in (staff, other_staff)
        for _ in range(2)
    ]
    address = await address_of_ticket(committed, ticket_id)

    calls: list[tuple[int, Coroutine[Any, Any, httpx.Response]]] = []
    for who in (staff, other_staff):
        calls += [(201, send_by(committed, who, ticket_id)) for _ in range(2)]
        calls += [(200, deliver(committed.client, event(address))) for _ in range(3)]
        calls += [
            (200, set_status(committed, who, ticket_id, status))
            for status in (TicketStatus.CLOSED, TicketStatus.OPEN)
        ]
    calls += [(200, resend_by(committed, who, ticket_id, reply_id)) for who, reply_id in failed]

    answers = await answers_of(*[asyncio.create_task(call) for _, call in calls])

    assert [answer.status_code for answer in answers] == [expected for expected, _ in calls]
    assert await replies_to(committed, ticket_id) == 8
    # The audit rows the cap counts are not written here, so all six are stored.
    assert len(await answers_on(committed, ticket_id)) == 6


async def test_a_deletion_among_answers_sends_and_resends_leaves_nothing_behind(
    committed: Committed,
    world: World,
    writer: Erasable,
    sender: FakeSender,
    reader: FakeReader,
) -> None:
    ticket_ids = writer.ticket_ids
    failed_id = await failed_reply(committed, writer.first, writer.resend_ticket, sender)
    addresses = [await address_of_ticket(committed, ticket_id) for ticket_id in ticket_ids]
    calls = [
        delete_account(world.client, world.customer),
        *[deliver(committed.client, event(address)) for address in addresses for _ in range(4)],
        *[send_by(committed, writer.first, ticket_id) for ticket_id in ticket_ids],
        *[send_by(committed, writer.second, ticket_id) for ticket_id in ticket_ids],
        resend_by(committed, writer.first, writer.resend_ticket.id, failed_id),
    ]

    answers = await answers_of(*[asyncio.create_task(call) for call in calls])

    codes = [answer.status_code for answer in answers]
    assert codes[0] == 204, answers[0].text
    assert codes[1:9] == [200] * 8  # an answer is acknowledged whatever became of it
    assert set(codes[9:]) <= {200, 201, 404, 409}
    for ticket_id in ticket_ids:
        await nothing_is_left(committed, ticket_id)
        assert await replies_to(committed, ticket_id) == 0
