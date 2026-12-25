"""The writer of a support ticket reads the team's answers in the app (#783): the ticket's own read
(GET /v1/support/tickets/{id}), the three fields of their list (GET .../mine), their read position
(POST .../{id}/read), and the push a new answer sends them (kind `support_reply`: fixed words, the
MESSAGES group, opening /support/tickets/<id>)."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.email import EmailRefusedError, EmailUnavailableError
from app.modules.devices.models import Device, DevicePlatform
from app.modules.notifications import catalog, deep_links
from app.modules.notifications.preferences import KIND_GROUP, PreferenceGroup
from app.modules.notifications.push_tasks import send_push
from app.modules.support.models import (
    ReplyEmailStatus,
    SupportTicket,
    SupportTicketReply,
    TicketRole,
    TicketStatus,
)
from app.modules.support.replies import ReplyConfig
from app.modules.support.repository import SupportReplyRepository
from app.modules.users.types import UserRole
from app.observability import JsonFormatter
from tests.conftest import make_settings
from tests.job_world import JobWorld, Party, _user, build_world
from tests.test_chat_push import Push, pushes
from tests.test_push_tasks import OK, prefix, redis, sessions_of
from tests.test_push_tasks import FakeSender as FakeExpo
from tests.test_quote_list_api import counted_statements
from tests.test_requests_api import RecordingQueue, queue
from tests.test_support_replies_api import (
    REPLY,
    SENTINEL,
    WRITER_MESSAGE,
    FakeSender,
    reply,
    reply_path,
    sender,
    settings,
    user_ticket,
    visitor_ticket,
)
from tests.test_support_tickets_api import FORBIDDEN, MINE, NOT_FOUND

__all__ = ["prefix", "queue", "redis", "sender", "settings"]  # fixtures, used by name

BASE: Final = "/v1/support/tickets"
FIRST: Final = f"We are looking into it {SENTINEL}."
SECOND: Final = "It works now. Close the app and open it again."
STAFF_EMAIL: Final = "lucia.staff.783@example.com"
INVALID_REPLY = {"error": {"code": "invalid_reply", "message": "The reply is not on this ticket."}}
LIST_KEYS: Final = {
    "id",
    "topic",
    "job_id",
    "status",
    "created_at",
    "closed_at",
    "reply_count",
    "last_reply_at",
    "has_unread_reply",
}


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_world(db_session)


@pytest.fixture
async def lucia(db_session: AsyncSession) -> Party:
    return await _user(
        db_session, UserRole.AGENT, email=STAFF_EMAIL, first_name="Lucía", last_name="Staff-783"
    )


async def answered(
    session: AsyncSession,
    ticket: SupportTicket,
    staff: Party,
    minutes: int,
    body: str = REPLY,
    status: ReplyEmailStatus = ReplyEmailStatus.SENT,
) -> SupportTicketReply:
    """An answer of the team, `minutes` after the ticket was written."""
    row = SupportTicketReply(
        ticket_id=ticket.id,
        staff_user_id=staff.id,
        body=body,
        email_status=status,
        created_at=ticket.created_at + timedelta(minutes=minutes),
    )
    session.add(row)
    await session.commit()
    return row


async def read(client: httpx.AsyncClient, party: Party, ticket_id: object) -> httpx.Response:
    return await client.get(f"{BASE}/{ticket_id}", headers=party.headers)


async def shown(client: httpx.AsyncClient, party: Party, ticket_id: object) -> dict[str, Any]:
    response = await read(client, party, ticket_id)
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


async def mark(
    client: httpx.AsyncClient, party: Party, ticket_id: object, up_to: object
) -> httpx.Response:
    return await client.post(
        f"{BASE}/{ticket_id}/read", json={"up_to": str(up_to)}, headers=party.headers
    )


async def marked(client: httpx.AsyncClient, party: Party, ticket_id: object, up_to: object) -> bool:
    """Marks the ticket read up to the answer; whether one is unread after that."""
    response = await mark(client, party, ticket_id, up_to)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert set(answer) == {"has_unread_reply"}
    return bool(answer["has_unread_reply"])


async def mine(client: httpx.AsyncClient, party: Party) -> dict[str, dict[str, Any]]:
    response = await client.get(MINE, headers=party.headers)
    assert response.status_code == 200, response.text
    return {item["id"]: item for item in response.json()["items"]}


async def stored(session: AsyncSession) -> list[tuple[Any, ...]]:
    """Every ticket's read position and last change, straight from the table."""
    rows = await session.execute(
        text("SELECT id, user_last_read_reply_at, updated_at FROM support_tickets ORDER BY id")
    )
    return [tuple(row) for row in rows]


def at(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


# --- The read --------------------------------------------------------------------------------


@pytest.mark.parametrize("writer", ["customer", "pro"])
async def test_the_writer_reads_their_message_and_the_answers_oldest_first(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    writer: str,
) -> None:
    party: Party = getattr(world, writer)
    ticket = await user_ticket(db_session, party.id, role=TicketRole(writer))
    # Written in the other order, by two of the team, one of them with no name; the email of the
    # second was refused: the app is the only way it reaches the writer.
    second = await answered(db_session, ticket, world.agent, 9, SECOND, ReplyEmailStatus.FAILED)
    first = await answered(db_session, ticket, lucia, 5, FIRST)

    response = await read(db_client, party, ticket.id)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "id": str(ticket.id),
        "topic": "payment",
        "job_id": None,
        "status": "open",
        "created_at": at(ticket.created_at),
        "closed_at": None,
        "reply_count": 2,
        "last_reply_at": at(second.created_at),
        "has_unread_reply": True,
        "message": WRITER_MESSAGE,
        "replies": [
            {
                "id": str(first.id),
                "body": FIRST,
                "staff_first_name": "Lucía",
                "created_at": at(first.created_at),
            },
            {
                "id": str(second.id),
                "body": SECOND,
                "staff_first_name": None,
                "created_at": at(second.created_at),
            },
        ],
    }
    for private in (STAFF_EMAIL, "Staff-783", str(lucia.id), str(world.agent.id), "email", "token"):
        assert private not in response.text


async def test_an_answer_whose_email_is_on_its_way_is_there_already(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, lucia: Party
) -> None:
    ticket = await user_ticket(db_session, world.customer.id)
    await answered(db_session, ticket, lucia, 5, FIRST, ReplyEmailStatus.SENDING)

    found = await shown(db_client, world.customer, ticket.id)

    assert [answer["body"] for answer in found["replies"]] == [FIRST]


@pytest.mark.parametrize("status", list(TicketStatus))
async def test_a_ticket_with_no_answer_says_so_in_every_status(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, status: TicketStatus
) -> None:
    ticket = await user_ticket(db_session, world.customer.id, status=status)

    found = await shown(db_client, world.customer, ticket.id)

    assert found["status"] == status.value
    assert (found["message"], found["replies"]) == (WRITER_MESSAGE, [])
    assert (found["reply_count"], found["last_reply_at"], found["has_unread_reply"]) == (
        0,
        None,
        False,
    )


async def test_what_the_writer_answered_by_email_is_not_in_it(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """Nothing proves who wrote an email answer (#878): it is never shown as the writer's own."""
    ticket = await user_ticket(db_session, world.customer.id)
    await db_session.execute(
        text(
            "INSERT INTO support_ticket_inbound_messages"
            " (ticket_id, provider_email_id, sender_email, body, received_at)"
            " VALUES (:ticket, 'mail-783', 'stranger@example.com', 'a stranger wrote this', now())"
        ),
        {"ticket": ticket.id},
    )
    await db_session.commit()

    response = await read(db_client, world.customer, ticket.id)

    assert response.status_code == 200
    assert "stranger" not in response.text
    assert set(response.json()) == {*LIST_KEYS, "message", "replies"}


@pytest.mark.parametrize("call", ["read", "mark"])
@pytest.mark.parametrize("who", ["other_customer", "other_pro", "unknown", "visitor"])
async def test_a_ticket_that_is_not_theirs_is_one_that_does_not_exist(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    call: str,
    who: str,
) -> None:
    """Somebody else's, a visitor's (no account wrote it) and an unknown one: the same body."""
    ticket = (
        await visitor_ticket(db_session)
        if who == "visitor"
        else await user_ticket(db_session, world.customer.id)
    )
    answer = await answered(db_session, ticket, lucia, 5)
    party = world.other_pro if who == "other_pro" else world.other_customer
    ticket_id = uuid.uuid4() if who == "unknown" else ticket.id
    before = await stored(db_session)

    if call == "read":
        response = await read(db_client, party, ticket_id)
    else:
        response = await mark(db_client, party, ticket_id, answer.id)

    assert (response.status_code, response.json()) == (404, NOT_FOUND)
    assert await stored(db_session) == before


@pytest.mark.parametrize("who", ["agent", "admin", "nobody"])
async def test_only_the_apps_users_read_and_mark(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, lucia: Party, who: str
) -> None:
    """The team has its own routes. A ticket its writer left before they joined the team is not
    read here either: an agent uses the panel."""
    party = Party(uuid.uuid4(), {}) if who == "nobody" else getattr(world, who)
    owner = world.customer.id if who == "nobody" else party.id
    ticket = await user_ticket(db_session, owner)
    answer = await answered(db_session, ticket, lucia, 5)
    before = await stored(db_session)

    answers = [
        await read(db_client, party, ticket.id),
        await mark(db_client, party, ticket.id, answer.id),
    ]

    for response in answers:
        if who == "nobody":
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "invalid_token"
        else:
            assert (response.status_code, response.json()) == (403, FORBIDDEN)
    assert await stored(db_session) == before


async def test_the_read_marks_nothing_and_logs_no_text(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ticket = await user_ticket(db_session, world.customer.id)
    answer = await answered(db_session, ticket, lucia, 5, FIRST)
    before = await stored(db_session)

    with caplog.at_level(logging.DEBUG):
        await shown(db_client, world.customer, ticket.id)
        assert await stored(db_session) == before  # reading is not marking
        assert await marked(db_client, world.customer, ticket.id, answer.id) is False

    output = "\n".join(JsonFormatter().format(record) for record in caplog.records)
    for private in (SENTINEL, "zq775-ticket-sentinel", STAFF_EMAIL, "Lucía"):
        assert private not in output


# --- The list ---------------------------------------------------------------------------------


async def test_the_list_counts_the_answers_and_says_where_one_is_unread(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, lucia: Party
) -> None:
    waiting = await user_ticket(db_session, world.customer.id)
    seen = await user_ticket(db_session, world.customer.id)
    unread = await user_ticket(db_session, world.customer.id, status=TicketStatus.CLOSED)
    theirs = await user_ticket(db_session, world.other_customer.id)
    for ticket in (seen, unread, theirs):
        last = await answered(db_session, ticket, lucia, 7, SECOND, ReplyEmailStatus.FAILED)
        await answered(db_session, ticket, lucia, 3, FIRST)
        if ticket is seen:
            assert await marked(db_client, world.customer, ticket.id, last.id) is False

    response = await db_client.get(MINE, headers=world.customer.headers)

    assert response.headers["cache-control"] == "no-store"
    items = {item["id"]: item for item in response.json()["items"]}
    assert set(items) == {str(waiting.id), str(seen.id), str(unread.id)}
    assert all(set(item) == LIST_KEYS for item in items.values())
    said = {
        key: (item["reply_count"], item["last_reply_at"], item["has_unread_reply"])
        for key, item in items.items()
    }
    assert said == {
        str(waiting.id): (0, None, False),
        str(seen.id): (2, at(seen.created_at + timedelta(minutes=7)), False),
        str(unread.id): (2, at(unread.created_at + timedelta(minutes=7)), True),
    }
    # No list carries a text: not the message, not an answer, not who wrote it.
    for private in (SENTINEL, SECOND, WRITER_MESSAGE, "Lucía"):
        assert private not in response.text


async def test_the_list_costs_the_same_whatever_it_holds(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, lucia: Party
) -> None:
    for _ in range(2):
        await answered(db_session, await user_ticket(db_session, world.pro.id), lucia, 5)
    with counted_statements(db_session) as few:
        assert len(await mine(db_client, world.pro)) == 2
    for _ in range(6):
        ticket = await user_ticket(db_session, world.pro.id)
        for minutes in (1, 2, 3):
            await answered(db_session, ticket, lucia, minutes)
    with counted_statements(db_session) as many:
        assert len(await mine(db_client, world.pro)) == 8

    assert len(many) == len(few)


# --- The read position ------------------------------------------------------------------------


async def test_the_read_position_only_moves_forward_and_changes_nothing_else(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, lucia: Party
) -> None:
    ticket = await user_ticket(db_session, world.customer.id, status=TicketStatus.CLOSED)
    other = await user_ticket(db_session, world.customer.id)
    first, second, third = [await answered(db_session, ticket, lucia, n) for n in (1, 2, 3)]
    # Changed for the last time a day ago: in one transaction a new now() would look the same.
    await db_session.execute(
        text("UPDATE support_tickets SET updated_at = now() - interval '1 day'")
    )
    await db_session.commit()
    unmoved = {row[0]: row[2] for row in await stored(db_session)}
    positions: list[datetime | None] = []

    unread = []
    for answer in (second, second, first, third, first):
        unread.append(await marked(db_client, world.customer, ticket.id, answer.id))
        found = {row[0]: row[1] for row in await stored(db_session)}
        assert found[other.id] is None  # another ticket of theirs keeps its own
        positions.append(found[ticket.id])

    assert unread == [True, True, True, False, False]
    assert positions == [
        second.created_at,
        second.created_at,
        second.created_at,
        third.created_at,
        third.created_at,
    ]
    # Staff read `updated_at` as the ticket's last change: reading it is none.
    assert {row[0]: row[2] for row in await stored(db_session)} == unmoved
    assert (await mine(db_client, world.customer))[str(ticket.id)]["has_unread_reply"] is False


async def test_an_answer_that_comes_after_the_read_stays_unread(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, lucia: Party
) -> None:
    """The app marks what it showed, not "now": the answer that came meanwhile keeps its dot."""
    ticket = await user_ticket(db_session, world.customer.id)
    await answered(db_session, ticket, lucia, 1, FIRST)
    on_screen = await shown(db_client, world.customer, ticket.id)
    late = await answered(db_session, ticket, lucia, 2, SECOND)

    assert await marked(db_client, world.customer, ticket.id, on_screen["replies"][-1]["id"])

    assert (await mine(db_client, world.customer))[str(ticket.id)]["has_unread_reply"] is True
    again = await shown(db_client, world.customer, ticket.id)
    assert again["has_unread_reply"] is True
    assert await marked(db_client, world.customer, ticket.id, late.id) is False


async def test_an_answer_that_comes_during_the_read_is_counted_and_unread(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Between the read's two statements: never listed as read, so the app reads again."""
    ticket = await user_ticket(db_session, world.customer.id)
    first = await answered(db_session, ticket, lucia, 1, FIRST)
    assert await marked(db_client, world.customer, ticket.id, first.id) is False
    of_tickets = SupportReplyRepository.stats_for_tickets
    newest = SupportReplyRepository.newest_for_ticket
    reads: list[str] = []

    async def meanwhile(read: str) -> None:
        reads.append(read)
        if len(reads) == 2:
            await answered(db_session, ticket, lucia, 2, SECOND)

    async def count(self: SupportReplyRepository, ids: Any) -> Any:
        await meanwhile("count")
        return await of_tickets(self, ids)

    async def listed(self: SupportReplyRepository, ticket_id: uuid.UUID, limit: int) -> Any:
        await meanwhile("list")
        return await newest(self, ticket_id, limit)

    monkeypatch.setattr(SupportReplyRepository, "stats_for_tickets", count)
    monkeypatch.setattr(SupportReplyRepository, "newest_for_ticket", listed)
    found = await shown(db_client, world.customer, ticket.id)

    assert sorted(reads) == ["count", "list"]
    assert [answer["id"] for answer in found["replies"]] == [str(first.id)]
    assert (found["reply_count"], found["has_unread_reply"]) == (2, True)


@pytest.mark.parametrize("which", ["another_ticket", "somebody_elses", "unknown"])
async def test_an_answer_that_is_not_on_the_ticket_marks_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    which: str,
) -> None:
    """The same answer whether it is on another ticket, of theirs or not, or nowhere."""
    ticket = await user_ticket(db_session, world.customer.id)
    await answered(db_session, ticket, lucia, 1)
    owner = world.other_customer if which == "somebody_elses" else world.customer
    elsewhere = await answered(db_session, await user_ticket(db_session, owner.id), lucia, 9)
    before = await stored(db_session)

    response = await mark(
        db_client, world.customer, ticket.id, uuid.uuid4() if which == "unknown" else elsewhere.id
    )

    assert (response.status_code, response.json()) == (422, INVALID_REPLY)
    assert await stored(db_session) == before


@pytest.mark.parametrize("body", [{}, {"up_to": None}, {"up_to": "last"}, {"up_to": 7}, "extra"])
async def test_a_mark_without_an_answer_is_a_422(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, lucia: Party, body: Any
) -> None:
    ticket = await user_ticket(db_session, world.customer.id)
    answer = await answered(db_session, ticket, lucia, 1)
    before = await stored(db_session)

    response = await db_client.post(
        f"{BASE}/{ticket.id}/read",
        json={"up_to": str(answer.id), "all": True} if body == "extra" else body,
        headers=world.customer.headers,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert await stored(db_session) == before


# --- The push ---------------------------------------------------------------------------------


def push_of(party: Party, ticket: SupportTicket, reply_id: str) -> Push:
    return (
        str(party.id),
        f"support_reply:{reply_id}",
        "push.support_reply.title",
        "push.support_reply.body",
        {},
        f"/support/tickets/{ticket.id}",
    )


@pytest.mark.parametrize("writer", ["customer", "pro"])
async def test_a_new_answer_pushes_its_writer_once_with_fixed_words(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    sender: FakeSender,
    queue: RecordingQueue,
    writer: str,
) -> None:
    party: Party = getattr(world, writer)
    ticket = await user_ticket(db_session, party.id, role=TicketRole(writer))

    first = await reply(db_client, lucia, ticket.id)
    second = await reply(db_client, lucia, ticket.id, SECOND)

    assert (first.status_code, second.status_code) == (201, 201)
    assert pushes(queue) == [
        push_of(party, ticket, first.json()["id"]),
        push_of(party, ticket, second.json()["id"]),
    ]
    queued = repr(queue.jobs)
    for private in (SENTINEL, SECOND, WRITER_MESSAGE, "Lucía", STAFF_EMAIL, "payment"):
        assert private not in queued


def test_the_words_the_group_and_the_link_are_decided_in_one_place() -> None:
    link = f"/support/tickets/{uuid.UUID(int=8)}"
    said = {
        locale: (texts["push.support_reply.title"], texts["push.support_reply.body"])
        for locale, texts in catalog.CATALOG.items()
    }

    assert said == {
        "en": ("New message from support", "The team answered your message."),
        "es": ("Nuevo mensaje de soporte", "El equipo respondió a tu mensaje."),
    }
    assert KIND_GROUP["support_reply"] is PreferenceGroup.MESSAGES
    assert deep_links.is_allowed(link)
    for path in (
        "/support/tickets",
        "/support/tickets/mine",
        f"{link}/",
        f"{link}/read",
        f"{link}?x",
    ):
        assert not deep_links.is_allowed(path), path


@pytest.mark.parametrize("error", [EmailRefusedError(), EmailUnavailableError()])
async def test_the_push_goes_whatever_became_of_the_email_and_a_resend_adds_none(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    sender: FakeSender,
    queue: RecordingQueue,
    error: Exception,
) -> None:
    ticket = await user_ticket(db_session, world.customer.id)
    sender.error = error

    answer = await reply(db_client, lucia, ticket.id)

    assert (answer.status_code, sender.sent) == (201, [])
    once = [push_of(world.customer, ticket, answer.json()["id"])]
    assert pushes(queue) == once
    sender.error = None
    queue.jobs.clear()  # so that a second push of the same answer would show
    await db_client.post(
        f"{reply_path(ticket.id)}/{answer.json()['id']}/resend", headers=lucia.headers
    )
    assert pushes(queue) == []


@pytest.mark.parametrize("was_read", [False, True], ids=["unread", "read"])
@pytest.mark.parametrize("later", ["remembered", "forgotten", "two-days-old"])
async def test_a_retried_answer_never_pushes_again(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    sender: FakeSender,
    queue: RecordingQueue,
    settings: Settings,
    redis: Redis,
    prefix: str,
    later: str,
    was_read: bool,
) -> None:
    """Only the request that wrote the answer queues its push. The worker (the real task, over
    Redis) forgets a message after PUSH_TICKET_TTL_SECONDS: one queued by a retry would reach the
    phone again, for an answer that may be old and read. A new answer still pushes."""
    phone = FakeExpo()
    worker: dict[str, Any] = {
        "settings": settings,
        "session_factory": sessions_of(db_session),
        "push_sender": phone,
        "redis": redis,
        "push_key_prefix": prefix,
        "push_queue": queue,
        "job_try": 1,
    }

    async def work() -> list[Push]:
        """The worker sends what is queued, and the queue forgets it, as ARQ does."""
        queued = pushes(queue)
        queue.jobs.clear()
        for push in queued:
            await send_push(worker, *push)
        return queued

    writer = world.customer
    ticket = await user_ticket(db_session, writer.id)
    db_session.add(
        Device(
            user_id=writer.id,
            expo_push_token=OK,
            platform=DevicePlatform.ANDROID,
            last_seen_at=datetime.now(UTC),
        )
    )
    await db_session.commit()
    key = uuid.uuid4()

    first = await reply(db_client, lucia, ticket.id, key=key)
    reply_id = first.json()["id"]
    assert await work() == [push_of(writer, ticket, reply_id)]
    assert len(phone.sent) == 1

    if later == "two-days-old":
        for table in (SupportTicket, SupportTicketReply):
            await db_session.execute(
                update(table).values(created_at=table.created_at - timedelta(days=2))
            )
        await db_session.commit()
    if was_read:
        assert not await marked(db_client, writer, ticket.id, reply_id)
    remembered = f"{prefix}:message:support_reply:{reply_id}"
    assert await redis.exists(remembered) == 1
    if later != "remembered":
        await redis.delete(remembered)

    again = await reply(db_client, lucia, ticket.id, key=key)

    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["id"] == reply_id
    assert await work() == []
    assert (len(phone.sent), len(sender.sent)) == (1, 1)

    new = await reply(db_client, lucia, ticket.id, SECOND)
    assert await work() == [push_of(writer, ticket, new.json()["id"])]
    assert len(phone.sent) == 2


async def test_an_answer_whose_emails_outcome_cannot_be_written_is_announced(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    sender: FakeSender,
    queue: RecordingQueue,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The database fails after the email went: the staff member gets the error, and the answer,
    committed before, is in the writer's app and announced there."""

    async def fail(self: SupportReplyRepository, *_: object) -> bool:
        raise RuntimeError("probe failure")

    monkeypatch.setattr(SupportReplyRepository, "finish_attempt", fail)
    ticket = await user_ticket(db_session, world.customer.id)

    answer = await reply(db_client, lucia, ticket.id)

    assert (answer.status_code, len(sender.sent)) == (500, 1)
    [stored] = (await shown(db_client, world.customer, ticket.id))["replies"]
    assert pushes(queue) == [push_of(world.customer, ticket, stored["id"])]


async def test_a_visitor_and_a_refused_answer_push_nobody(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    sender: FakeSender,
    queue: RecordingQueue,
) -> None:
    visitors = await visitor_ticket(db_session)
    ticket = await user_ticket(db_session, world.customer.id)

    statuses = [
        (await reply(db_client, lucia, visitors.id)).status_code,
        (await reply(db_client, lucia, ticket.id, " ")).status_code,
        (await reply(db_client, world.customer, ticket.id)).status_code,
        (await reply(db_client, lucia, uuid.uuid4())).status_code,
    ]

    assert statuses == [201, 422, 403, 404]
    assert pushes(queue) == []


@pytest.mark.parametrize("broken", ["down", "hung"])
async def test_a_queue_that_fails_never_fails_the_answer(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    sender: FakeSender,
    queue: RecordingQueue,
    caplog: pytest.LogCaptureFixture,
    broken: str,
) -> None:
    ticket = await user_ticket(db_session, world.customer.id)
    if broken == "down":
        queue.failure = RedisConnectionError("redis is down")
    else:
        queue.hang = True  # the setting's time limit ends the wait

    with caplog.at_level(logging.INFO):
        answer = await reply(db_client, lucia, ticket.id)

    assert (answer.status_code, answer.json()["email_status"]) == (201, "sent")
    assert len(sender.sent) == 1
    [record] = [r for r in caplog.records if r.message == "push_enqueue_failed"]
    assert record.__dict__["message_id"] == f"support_reply:{answer.json()['id']}"
    assert SENTINEL not in JsonFormatter().format(record)
    found = await shown(db_client, world.customer, ticket.id)
    assert (found["reply_count"], found["has_unread_reply"]) == (1, True)


async def test_the_push_is_queued_after_the_email_went(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    sender: FakeSender,
    queue: RecordingQueue,
) -> None:
    """Before it, a slow Redis would use up the time the email's dispatch has to start in, and the
    email would never go."""
    ticket = await user_ticket(db_session, world.customer.id)
    queued_before_the_email: list[int] = []

    async def look() -> None:
        queued_before_the_email.append(len(queue.jobs))

    sender.on_send = look
    answer = await reply(db_client, lucia, ticket.id)

    assert answer.status_code == 201
    assert queued_before_the_email == [0]
    assert len(pushes(queue)) == 1


# --- The contract -----------------------------------------------------------------------------


async def test_openapi_documents_the_two_routes(client: httpx.AsyncClient) -> None:
    paths = (await client.get("/openapi.json")).json()["paths"]
    one = paths[f"{BASE}/{{ticket_id}}"]["get"]
    marking = paths[f"{BASE}/{{ticket_id}}/read"]["post"]

    assert set(one["responses"]) == {"200", "401", "403", "404", "422"}
    assert set(marking["responses"]) == {"200", "401", "403", "404", "422"}
    assert "somebody else's answers the same" in one["responses"]["404"]["description"]
    assert "invalid_reply" in marking["responses"]["422"]["description"]


async def test_the_push_waits_as_long_as_every_other_one(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    lucia: Party,
    sender: FakeSender,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The staff member's request waits for the queue: never longer than for any other push."""
    ticket = await user_ticket(db_session, world.customer.id)
    waits: list[float] = []

    async def queue_it(_queue: object, *, timeout_seconds: float, **_event: object) -> None:
        waits.append(timeout_seconds)

    monkeypatch.setattr("app.modules.support.replies.push_support_reply", queue_it)
    await reply(db_client, lucia, ticket.id)

    assert waits == [settings.job_enqueue_timeout_seconds]
    config = ReplyConfig.from_settings(make_settings(job_enqueue_timeout_seconds=1.25))
    assert config.push_enqueue_timeout_seconds == 1.25
