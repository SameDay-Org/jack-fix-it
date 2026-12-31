"""A person's email answer reaches its ticket (#878): POST /v1/webhooks/resend/inbound, the token
in the Reply-To of a staff reply, the answers in the ticket's detail and list, and the erasure.
The provider is a fake reader; the deliveries are signed as Svix signs them. Real commits and the
races are in tests/test_support_inbound_races.py."""

import base64
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html import escape
from types import SimpleNamespace
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.email import EmailRefusedError
from app.integrations.resend_inbound import (
    ReceivedContent,
    ReceivedEmailGoneError,
    ReceivedEmailUnavailableError,
    ReceivedEmailUnreadableError,
    get_received_email_reader,
)
from app.modules.audit.models import AuditLog
from app.modules.audit.types import AuditAction, AuditEntityType
from app.modules.support.erasure import erase_messages
from app.modules.support.inbound import Dropped, InboundConfig
from app.modules.support.models import (
    SupportTicket,
    SupportTicketInboundMessage,
    SupportTicketReply,
    TicketStatus,
)
from app.modules.users.models import User
from app.modules.users.types import UserStatus
from app.rate_limit import RateLimitResult, get_rate_limiter
from app.svix_signature import sign, signing_key
from tests.conftest import TEST_WEB_SERVICE_SETTINGS, InMemoryRateLimiter, make_settings
from tests.job_world import JobWorld
from tests.test_support_replies_api import (
    STAFF,
    FakeSender,
    audit_of,
    logged,
    reply,
    reply_path,
    sender,
    status_of,
    user_ticket,
    visitor_ticket,
    world,
)

__all__ = ["sender", "world"]  # fixtures, used by name

PATH: Final = "/v1/webhooks/resend/inbound"
RECEIVED: Final = {"received": True}
# Fixture values only: not the defaults, so the tests prove the values come from settings.
SECRET: Final = "whsec_" + base64.b64encode(b"zq878-signing-key-not-real-00000").decode()
KEY: Final = signing_key(SECRET)
OTHER_KEY: Final = signing_key(
    "whsec_" + base64.b64encode(b"zq878-another-key-not-real-00000").decode()
)
REPLY_TO: Final = "help-878@support.example.com"
EMAIL_FROM: Final = "John Got It <no-reply@mail.example.com>"
# SUPPORT_OWN_ADDRESSES (#986): the public mailbox, once SUPPORT_REPLY_TO is on a subdomain.
OWN_ADDRESSES: Final = "Support@Example.org, team-878@example.org"
PER_TICKET: Final = 3
HOURLY: Final = 5
READS_PER_TICKET: Final = 4
READS_HOURLY: Final = 8
WEBHOOK_RATE: Final = 40
DAY: Final = 86_400.0
MAX_BODY: Final = 8_192
PERSON: Final = "Person.zq878@Example.com"
SUBJECT: Final = "Re: Your account zq878-subject-sentinel"
ANSWER: Final = "It still closes when I open the map zq878-answer-sentinel."
QUOTED: Final = (
    f"{ANSWER}\n\nOn Tue, Dec 1, 2026 at 10:00 AM Support <no-reply@mail.example.com> wrote:\n"
    "> Thanks for writing zq878-quoted-sentinel.\n> We reset your sign-in."
)
RECEIVED_AT: Final = datetime(2026, 12, 1, 10, 0, 5, 250000, tzinfo=UTC)
TOKEN_ADDRESS: Final = re.compile(r"^help-878\+([0-9a-f]{32})@support\.example\.com$")
# A photo's name, as the event lists it and as a mail app may write it in the text.
FILENAME: Final = "IMG_2034-zq878-file.png"
# Everything a stranger wrote or that names them: none of it may reach a log.
PERSONAL: Final = (
    "zq878-answer",
    "zq878-quoted",
    "zq878-subject",
    "zq878-file",
    "person.zq878",
    "Person.zq878",
)


def content(
    text: str | None = QUOTED,
    html: str | None = None,
    headers: dict[str, str] | None = None,
    attachments: int | None = None,
) -> ReceivedContent:
    return ReceivedContent(
        text=text, html=html, headers=headers or {}, attachment_count=attachments
    )


@dataclass
class FakeReader:
    """The provider's content API: `answer` for every email unless `by_id` has its own."""

    answer: ReceivedContent = field(default_factory=content)
    by_id: dict[str, ReceivedContent] = field(default_factory=dict)
    error: Exception | None = None
    asked: list[str] = field(default_factory=list)
    on_read: Any = None  # an async hook called before each answer

    async def read(self, email_id: str) -> ReceivedContent:
        self.asked.append(email_id)
        if self.on_read is not None:
            await self.on_read()
        if self.error is not None:
            raise self.error
        return self.by_id.get(email_id, self.answer)


@pytest.fixture
def own_addresses() -> str:
    """SUPPORT_OWN_ADDRESSES as the environment has it; a test's parameter of this name is it."""
    return OWN_ADDRESSES


@pytest.fixture
def settings(own_addresses: str) -> Settings:
    return make_settings(
        **TEST_WEB_SERVICE_SETTINGS,
        support_reply_to=REPLY_TO,
        email_from=EMAIL_FROM,
        support_own_addresses=own_addresses,
        resend_api_key="re_test_sending_key_not_real",
        # Far away: no staff reply in these tests is refused.
        support_reply_max_per_ticket=20,
        support_reply_daily_limit_per_staff=50,
        support_reply_daily_cap=100,
        support_inbound_enabled=True,
        support_inbound_webhook_secret=SECRET,
        support_inbound_api_key="re_test_inbound_key_not_real",
        support_inbound_max_per_ticket_per_day=PER_TICKET,
        support_inbound_hourly_cap=HOURLY,
        support_inbound_fetch_max_per_ticket_per_day=READS_PER_TICKET,
        support_inbound_fetch_hourly_cap=READS_HOURLY,
        support_inbound_webhook_rate_limit=WEBHOOK_RATE,
        support_inbound_webhook_max_body_bytes=MAX_BODY,
    )


@pytest.fixture
def reader(app: FastAPI) -> Iterator[FakeReader]:
    fake = FakeReader()
    app.dependency_overrides[get_received_email_reader] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_received_email_reader, None)


def clock_at(seconds: float) -> Callable[[], float]:
    return lambda: seconds


STARTED: Final = 1_000.0  # the limiter's time until a test moves it


@pytest.fixture(autouse=True)
def limiter(app: FastAPI) -> InMemoryRateLimiter:
    """One window for the whole test: a count never starts again before the test moves the clock."""
    fixed = InMemoryRateLimiter(clock=clock_at(STARTED))
    app.dependency_overrides[get_rate_limiter] = lambda: fixed
    return fixed


def event(to: str | list[str], *, email_id: str | None = None, **data: Any) -> dict[str, Any]:
    """An `email.received` event as Resend documents it, to `to`, from the person."""
    return {
        "type": "email.received",
        "created_at": "2026-12-01T10:00:06.000Z",
        "data": {
            "email_id": email_id or str(uuid.uuid4()),
            "created_at": RECEIVED_AT.isoformat(),
            "from": PERSON,
            "to": [to] if isinstance(to, str) else to,
            "bcc": [],
            "cc": [],
            "received_for": [],
            "message_id": "<zq878-message-id@mail.example.com>",
            "subject": SUBJECT,
            "attachments": [],
            **data,
        },
    }


def signed_headers(
    body: bytes,
    *,
    key: bytes = KEY,
    timestamp: str | None = None,
    message_id: str | None = None,
) -> dict[str, str]:
    stamp = str(int(time.time())) if timestamp is None else timestamp
    delivery = message_id or f"msg_{uuid.uuid4().hex}"
    signature = base64.b64encode(sign(key, delivery, stamp, body)).decode()
    return {
        "content-type": "application/json",
        "svix-id": delivery,
        "svix-timestamp": stamp,
        "svix-signature": f"v1,{signature}",
    }


async def deliver(
    client: httpx.AsyncClient, payload: dict[str, Any] | bytes, **signing: Any
) -> httpx.Response:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return await client.post(PATH, content=body, headers=signed_headers(body, **signing))


async def answered(
    client: httpx.AsyncClient, world: JobWorld, sender: FakeSender, ticket_id: uuid.UUID
) -> str:
    """A staff reply to the ticket; the Reply-To its email carried (the ticket's address)."""
    response = await reply(client, world.agent, ticket_id)
    assert response.status_code == 201, response.text
    address = sender.sent[-1].reply_to
    assert address is not None
    assert TOKEN_ADDRESS.match(address), address
    return address


def token_of(address: str) -> str:
    matched = TOKEN_ADDRESS.match(address)
    assert matched is not None
    return matched.group(1)


async def inbound_of(session: AsyncSession, ticket_id: object) -> list[SupportTicketInboundMessage]:
    statement = (
        select(SupportTicketInboundMessage)
        .where(SupportTicketInboundMessage.ticket_id == ticket_id)
        .order_by(SupportTicketInboundMessage.created_at, SupportTicketInboundMessage.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(statement)).all())


async def stored(session: AsyncSession) -> int:
    """Every answer stored, on any ticket."""
    return int(
        await session.scalar(select(func.count()).select_from(SupportTicketInboundMessage)) or 0
    )


async def inbound_audits(session: AsyncSession, ticket_id: object | None = None) -> list[AuditLog]:
    statement = select(AuditLog).where(
        AuditLog.action == AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE.value
    )
    if ticket_id is not None:
        statement = statement.where(AuditLog.entity_id == ticket_id)
    return list((await session.scalars(statement)).all())


async def detail(client: httpx.AsyncClient, world: JobWorld, ticket_id: object) -> dict[str, Any]:
    response = await client.get(f"{STAFF}/{ticket_id}", headers=world.agent.headers)
    assert response.status_code == 200, response.text
    shown: dict[str, Any] = response.json()
    return shown


async def backdate(session: AsyncSession, model: Any, ticket_id: object, seconds: int) -> None:
    """Moves the ticket's rows of `model` back in time: the test database's clock stands still
    inside one test, so two rows written one after the other carry the same time."""
    await session.execute(
        update(model)
        .where(model.ticket_id == ticket_id)
        .values(created_at=model.created_at - timedelta(seconds=seconds))
    )
    await session.commit()


@pytest.fixture
async def thread(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, sender: FakeSender
) -> tuple[uuid.UUID, str]:
    """A visitor's ticket a staff member has answered: its id and its reply address."""
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    address = await answered(db_client, world, sender, ticket_id)
    return ticket_id, address


async def nothing_was_stored(session: AsyncSession, ticket_id: uuid.UUID) -> None:
    assert await stored(session) == 0
    assert await inbound_audits(session) == []
    # The staff reply left it in progress, and no mail moved it.
    assert await status_of(session, ticket_id) is TicketStatus.IN_PROGRESS


# --- 1. A valid webhook: one message, the ticket open again, one audit row --------------------


async def test_valid_webhook_stores_one_message_reopens_the_ticket_and_audits_once(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    assert await status_of(db_session, ticket_id) is TicketStatus.IN_PROGRESS
    email_id = str(uuid.uuid4())

    response = await deliver(
        db_client, event(address, email_id=email_id, attachments=[{"id": "a"}, {"id": "b"}])
    )

    assert (response.status_code, response.json()) == (200, RECEIVED)
    [message] = await inbound_of(db_session, ticket_id)
    assert message.body == ANSWER  # the quoted history is not kept
    assert (message.sender_email, message.provider_email_id) == (PERSON, email_id)
    assert (message.truncated, message.attachment_count) == (False, 2)
    assert message.received_at == RECEIVED_AT
    assert await status_of(db_session, ticket_id) is TicketStatus.OPEN
    [audit] = await inbound_audits(db_session)
    assert (audit.actor_user_id, audit.reason) == (None, None)
    assert (audit.entity_type, audit.entity_id) == (
        AuditEntityType.SUPPORT_TICKET.value,
        ticket_id,
    )
    assert audit.before == {"status": "in_progress"}
    assert audit.after == {
        "status": "open",
        "inbound_message_id": str(message.id),
        "attachments": 2,
    }
    assert reader.asked == [email_id]
    assert len(sender.sent) == 1  # the staff reply's: nothing was sent back for the mail


async def test_the_answer_shows_in_the_ticket_detail_and_marks_the_ticket_in_the_list(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    other = await visitor_ticket(db_session)
    other_id = other.id
    await backdate(db_session, SupportTicketReply, ticket_id, 60)
    reader.answer = content(attachments=1)

    assert (await deliver(db_client, event(address))).status_code == 200

    shown = await detail(db_client, world, ticket_id)
    [message] = await inbound_of(db_session, ticket_id)
    assert shown["inbound_messages"] == [
        {
            "id": str(message.id),
            "body": ANSWER,
            "truncated": False,
            "sender_email": PERSON,
            "received_at": shown["inbound_messages"][0]["received_at"],
            "created_at": shown["inbound_messages"][0]["created_at"],
            "attachment_count": 1,
        }
    ]
    assert datetime.fromisoformat(shown["inbound_messages"][0]["received_at"]) == RECEIVED_AT
    assert (shown["status"], shown["inbound_count"], shown["needs_reply"]) == ("open", 1, True)
    assert len(shown["replies"]) == 1  # the staff reply is still there, unchanged
    listed = await db_client.get(STAFF, headers=world.agent.headers)
    items = {item["id"]: item for item in listed.json()["items"]}
    assert (items[str(ticket_id)]["inbound_count"], items[str(ticket_id)]["needs_reply"]) == (
        1,
        True,
    )
    assert (items[str(other_id)]["inbound_count"], items[str(other_id)]["needs_reply"]) == (
        0,
        False,
    )
    # The list never carries a text.
    assert "inbound_messages" not in items[str(ticket_id)]
    assert "zq878-answer" not in listed.text
    untouched = await detail(db_client, world, other_id)
    assert (untouched["inbound_messages"], untouched["needs_reply"]) == ([], False)


async def test_a_new_staff_reply_or_closing_the_ticket_ends_needs_reply(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    await backdate(db_session, SupportTicketReply, ticket_id, 120)
    assert (await deliver(db_client, event(address))).status_code == 200
    assert (await detail(db_client, world, ticket_id))["needs_reply"] is True

    closed = await db_client.patch(
        f"{STAFF}/{ticket_id}", json={"status": "closed"}, headers=world.agent.headers
    )
    assert (closed.status_code, closed.json()["needs_reply"]) == (200, False)
    reopened = await db_client.patch(
        f"{STAFF}/{ticket_id}", json={"status": "open"}, headers=world.agent.headers
    )
    assert reopened.json()["needs_reply"] is True

    # The staff member answers: the person no longer wrote last.
    await backdate(db_session, SupportTicketInboundMessage, ticket_id, 60)
    assert (await reply(db_client, world.agent, ticket_id)).status_code == 201
    shown = await detail(db_client, world, ticket_id)
    assert (shown["needs_reply"], shown["inbound_count"], shown["status"]) == (
        False,
        1,
        "in_progress",
    )


async def test_a_staff_reply_the_provider_refused_leaves_needs_reply(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    """It reached nobody: the person still wrote last, until a try of it is accepted."""
    ticket_id, address = thread
    await backdate(db_session, SupportTicketReply, ticket_id, 120)
    assert (await deliver(db_client, event(address))).status_code == 200
    await backdate(db_session, SupportTicketInboundMessage, ticket_id, 60)

    async def marks() -> tuple[bool, bool]:
        """The mark in the ticket's detail and in the list."""
        listed = await db_client.get(STAFF, headers=world.agent.headers)
        [item] = [item for item in listed.json()["items"] if item["id"] == str(ticket_id)]
        return (await detail(db_client, world, ticket_id))["needs_reply"], item["needs_reply"]

    sender.error = EmailRefusedError()
    refused = await reply(db_client, world.agent, ticket_id)
    assert (refused.status_code, refused.json()["email_status"]) == (201, "failed")
    assert await marks() == (True, True)

    sender.error = None
    again = await db_client.post(
        f"{reply_path(ticket_id)}/{refused.json()['id']}/resend", headers=world.agent.headers
    )
    assert (again.status_code, again.json()["email_status"]) == (200, "sent"), again.text
    assert await marks() == (False, False)


async def test_several_answers_show_oldest_first_between_the_replies(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    for number in (1, 2, 3):
        reader.answer = content(text=f"Answer number {number}")
        assert (await deliver(db_client, event(address))).status_code == 200
        await backdate(db_session, SupportTicketInboundMessage, ticket_id, 10)

    shown = await detail(db_client, world, ticket_id)

    assert [m["body"] for m in shown["inbound_messages"]] == [
        "Answer number 1",
        "Answer number 2",
        "Answer number 3",
    ]
    assert shown["inbound_count"] == 3
    assert len(await inbound_audits(db_session, ticket_id)) == 3


async def test_the_detail_keeps_the_newest_hundred_answers(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    start = datetime.now(UTC) - timedelta(days=3)
    db_session.add_all(
        SupportTicketInboundMessage(
            ticket_id=ticket_id,
            provider_email_id=f"email-{number:03d}",
            sender_email=PERSON,
            body=f"answer {number:03d}",
            truncated=False,
            attachment_count=0,
            received_at=start,
            created_at=start + timedelta(minutes=number),
        )
        for number in range(105)
    )
    await db_session.commit()

    shown = await detail(db_client, world, ticket_id)

    assert [message["body"] for message in shown["inbound_messages"]] == [
        f"answer {number:03d}" for number in range(5, 105)
    ]
    assert shown["inbound_count"] == 105


@pytest.mark.parametrize("before", [TicketStatus.CLOSED, TicketStatus.OPEN])
async def test_an_answer_reopens_a_closed_ticket_and_leaves_an_open_one_open(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    before: TicketStatus,
) -> None:
    ticket_id, address = thread
    moved = await db_client.patch(
        f"{STAFF}/{ticket_id}", json={"status": before.value}, headers=world.agent.headers
    )
    assert moved.status_code == 200, moved.text

    assert (await deliver(db_client, event(address))).status_code == 200

    ticket = (
        await db_session.scalars(
            select(SupportTicket)
            .where(SupportTicket.id == ticket_id)
            .execution_options(populate_existing=True)
        )
    ).one()
    assert (ticket.status, ticket.closed_at) == (TicketStatus.OPEN, None)
    [audit] = await inbound_audits(db_session, ticket_id)
    assert (audit.before, audit.after["status"]) == ({"status": before.value}, "open")
    assert len(await inbound_of(db_session, ticket_id)) == 1


async def test_an_answer_to_an_account_holders_ticket_is_stored_with_the_sender_as_seen(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
) -> None:
    """The ticket of a signed-in customer: the mail's From is not their account's address, and
    is stored as what the mail says (the panel shows it as unverified)."""
    ticket = await user_ticket(db_session, world.customer.id)
    ticket_id = ticket.id
    address = await answered(db_client, world, sender, ticket_id)

    response = await deliver(
        db_client, event(address, **{"from": "Someone Else <other.zq878@example.net>"})
    )

    assert response.status_code == 200
    [message] = await inbound_of(db_session, ticket_id)
    assert message.sender_email == "other.zq878@example.net"
    assert sender.sent[-1].to != message.sender_email


async def test_the_mail_is_matched_by_the_token_wherever_the_address_is_among_the_recipients(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    shouted = address.upper()
    variants: tuple[dict[str, Any], ...] = (
        {"to": ["someone@example.org"], "cc": [f"Support <{address}>"]},
        {"to": [], "bcc": [shouted]},
        {"to": ["x@example.org"], "received_for": [address]},
    )
    for position, recipients in enumerate(variants):
        others = {name: value for name, value in recipients.items() if name != "to"}
        response = await deliver(db_client, event(recipients["to"], **others))
        assert response.status_code == 200
        assert len(await inbound_of(db_session, ticket_id)) == position + 1


async def test_a_received_time_ahead_of_ours_or_missing_is_stored_as_now(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    now = await db_session.scalar(select(func.now()))

    for when in ("2099-01-01T00:00:00+00:00", None, "not a time"):
        assert (await deliver(db_client, event(address, created_at=when))).status_code == 200

    assert [m.received_at for m in await inbound_of(db_session, ticket_id)] == [now] * 3


async def test_a_long_answer_is_cut_at_the_cap_and_marked(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    reader.answer = content(text="word " * 4_000)

    assert (await deliver(db_client, event(address))).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    assert message.body is not None
    assert (len(message.body), message.truncated) == (9_999, True)
    shown = await detail(db_client, world, ticket_id)
    assert shown["inbound_messages"][0]["truncated"] is True


# --- 2. The same email twice ------------------------------------------------------------------


async def test_same_webhook_twice_stores_exactly_one_message(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    ticket_id, address = thread
    payload = json.dumps(event(address, email_id="email-zq878-1")).encode()
    headers = signed_headers(payload)
    caplog.set_level(logging.INFO)

    first = await db_client.post(PATH, content=payload, headers=headers)
    # The provider's retry (the same delivery), then its replay (a new delivery of the event).
    retry = await db_client.post(PATH, content=payload, headers=headers)
    replay = await deliver(db_client, payload)

    assert [r.status_code for r in (first, retry, replay)] == [200, 200, 200]
    assert first.content == retry.content == replay.content
    assert len(await inbound_of(db_session, ticket_id)) == 1
    assert len(await inbound_audits(db_session)) == 1
    # A copy is known from the event alone: the provider is not asked again.
    assert reader.asked == ["email-zq878-1"]
    reasons = [
        r.__dict__.get("reason") for r in caplog.records if r.msg == "support_inbound_dropped"
    ]
    assert reasons == [Dropped.DUPLICATE.value] * 2


async def body_delivered_twice(
    client: httpx.AsyncClient,
    session: AsyncSession,
    world: JobWorld,
    ticket: tuple[uuid.UUID, str],
) -> str:
    """The text of a mail that is delivered twice: stored once, with one audit row, and what staff
    read."""
    ticket_id, address = ticket
    payload = event(address)
    for _ in range(2):
        assert (await deliver(client, payload)).status_code == 200
    [message] = await inbound_of(session, ticket_id)
    assert len(await inbound_audits(session, ticket_id)) == 1
    [shown] = (await detail(client, world, ticket_id))["inbound_messages"]
    assert (shown["body"], shown["truncated"]) == (message.body, message.truncated)
    assert message.body is not None
    assert not message.truncated
    return message.body


@pytest.mark.parametrize("whose", ["this_ticket", "another_ticket"])
@pytest.mark.parametrize(
    "copied",
    [
        "help-878+{}{}@support.example.com",
        "help-878+<b>{}{}</b>@support.example.com",
        "help-878+<mark>{}{}</mark>@support.example.com",
        "help-878+{}<x-a>{}</x-a>@support.example.com",
        "help-878%2B<x-a>{}{}</x-a>@support.example.com",
        "<x-a>help-878</x-a>+{}{}@<x-a>support.example.com</x-a>",
        'help-878+<span style="display:block">{}{}</span>@support.example.com',
    ],
    ids=["plain", "bold", "marked", "in_two", "in_a_link", "name_and_host", "on_its_own_line"],
)
async def test_an_answer_beside_a_copied_reply_address_is_kept_without_the_token(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    copied: str,
    whose: str,
) -> None:
    """In a block that is read line by line, where a tag may start a line inside the address."""
    token = token_of(thread[1]) if whose == "this_ticket" else "fedcba9876543210" * 2
    said = f"{ANSWER}\nOr write to luis@example.com, or call 305-555-0142."
    header = f"&gt; To: {copied.format(token[:14], token[14:])}"
    reader.answer = content(text=None, html=f"<p>Hello.</p><pre>{header}\n{said}</pre>")
    caplog.set_level(logging.INFO)

    body = await body_delivered_twice(db_client, db_session, world, thread)

    assert body.startswith("Hello.\n\n> To:")
    assert "help-878" in body
    assert body.endswith(f"\n{said}")
    assert token not in re.sub("[^0-9a-z]", "", body)
    assert token not in logged(caplog)


@pytest.mark.parametrize("style", ["display:block", "display&#58;block", "display/**/:block"])
@pytest.mark.parametrize(
    ("block", "kept"),
    [
        (f'&gt; Which day?<span style="{{}}">{ANSWER}</span>', f"> Which day?\n{ANSWER}"),
        (f'<span style="{{}}">&gt; Which day?</span>{ANSWER}', f"> Which day?\n{ANSWER}"),
        (
            f'&gt; Which day?<span style="{{}}">{ANSWER}</span>&gt; What time?',
            f"> Which day?\n{ANSWER}\n> What time?",
        ),
        ('&gt; Which <span style="font-family: &quot;Segoe UI&quot;">day</span>?', None),
    ],
    ids=["under", "after_its_end", "between", "no_answer"],
)
async def test_an_answer_that_a_style_puts_under_a_quoted_line_is_kept(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    block: str,
    kept: str | None,
    style: str,
) -> None:
    """However the style is written. A quoted line that is only formatted goes with the quote."""
    opening = f"<p>Hello.</p><p>{escape(OURS_QUOTED.splitlines()[0])}</p>"
    reader.answer = content(text=None, html=f"{opening}<div>{block.format(style)}</div>")

    body = await body_delivered_twice(db_client, db_session, world, thread)

    if kept is None:
        assert body == "Hello."
    else:
        assert body.startswith("Hello.\n")
        assert body.endswith(f" wrote:\n\n{kept}")


async def test_one_email_addressed_to_a_second_ticket_later_is_stored_once(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    """The provider's email id is unique across tickets: an event that claims a stored email for
    another ticket writes nothing there."""
    ticket_id, address = thread
    second = await visitor_ticket(db_session)
    second_id = second.id
    second_address = await answered(db_client, world, sender, second_id)

    assert (await deliver(db_client, event(address, email_id="email-zq878-2"))).status_code == 200
    again = await deliver(db_client, event(second_address, email_id="email-zq878-2"))

    assert again.status_code == 200
    assert len(await inbound_of(db_session, ticket_id)) == 1
    assert await inbound_of(db_session, second_id) == []
    assert await status_of(db_session, second_id) is TicketStatus.IN_PROGRESS


# --- 3. A request that is not the provider's --------------------------------------------------


@pytest.mark.parametrize(
    "broken",
    [
        "no_signature",
        "no_id",
        "no_timestamp",
        "no_headers",
        "another_key",
        "another_body",
        "another_id",
        "another_timestamp",
        "stale",
        "ahead",
        "not_base64",
        "empty_signature",
        "v2_only",
    ],
)
async def test_bad_or_missing_signature_or_stale_timestamp_is_401_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    broken: str,
) -> None:
    ticket_id, address = thread
    body = json.dumps(event(address)).encode()
    now = int(time.time())
    headers = signed_headers(body)
    if broken == "no_signature":
        del headers["svix-signature"]
    elif broken == "no_id":
        del headers["svix-id"]
    elif broken == "no_timestamp":
        del headers["svix-timestamp"]
    elif broken == "no_headers":
        headers = {"content-type": "application/json"}
    elif broken == "another_key":
        headers = signed_headers(body, key=OTHER_KEY)
    elif broken == "another_body":
        headers = signed_headers(body + b" ")
    elif broken == "another_id":
        headers["svix-id"] = "msg_another"
    elif broken == "another_timestamp":
        headers["svix-timestamp"] = str(now - 1)
    elif broken == "stale":  # signed for real, six minutes ago
        headers = signed_headers(body, timestamp=str(now - 360))
    elif broken == "ahead":
        headers = signed_headers(body, timestamp=str(now + 360))
    elif broken == "not_base64":
        headers["svix-signature"] = "v1,!!!"
    elif broken == "empty_signature":
        headers["svix-signature"] = ""
    else:
        headers["svix-signature"] = headers["svix-signature"].replace("v1,", "v2,")
    caplog.set_level(logging.DEBUG)

    response = await db_client.post(PATH, content=body, headers=headers)

    assert response.status_code == 401, response.text
    # One answer for every reason: nothing tells which part was wrong.
    assert response.json()["error"]["code"] == "invalid_signature"
    assert set(response.json()["error"]) <= {"code", "message", "request_id"}
    assert reader.asked == []
    await nothing_was_stored(db_session, ticket_id)
    logs = logged(caplog)
    assert "support_inbound_signature_refused" in logs
    for leak in (*PERSONAL, token_of(address), headers.get("svix-signature") or "no-signature"):
        assert leak not in logs


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"",
        b"[]",
        b'{"type": "email.received"}',
        b'{"type": "email.received", "data": {"email_id": "../emails"}}',
        b'{"type": "email.received", "data": {"from": "person.zq878@example.com"}}',
    ],
)
async def test_malformed_json_signed_by_the_provider_is_400_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    body: bytes,
) -> None:
    ticket_id, _ = thread
    caplog.set_level(logging.DEBUG)

    response = await deliver(db_client, body)

    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "invalid_payload"
    assert reader.asked == []
    await nothing_was_stored(db_session, ticket_id)
    logs = logged(caplog)
    assert "support_inbound_payload_refused" in logs
    assert "person.zq878" not in logs


async def test_malformed_json_without_a_signature_is_401_not_400(
    db_client: httpx.AsyncClient, reader: FakeReader
) -> None:
    """The signature is looked at before the body is parsed: a stranger learns nothing of how
    a body is read."""
    response = await db_client.post(PATH, content=b"not json")
    assert response.status_code == 401


@pytest.mark.parametrize("declared", [True, False])
async def test_oversized_body_is_413_before_anything_is_read_of_it(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    declared: bool,
) -> None:
    caplog.set_level(logging.DEBUG)
    ticket_id, address = thread
    payload = event(address, subject="s" * MAX_BODY)
    body = json.dumps(payload).encode()
    assert len(body) > MAX_BODY
    headers = signed_headers(body)

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(body), 1_000):
            yield body[start : start + 1_000]

    # With its length declared, and streamed with no length at all.
    response = await db_client.post(PATH, content=body if declared else chunks(), headers=headers)

    assert response.status_code == 413, response.text
    assert response.json()["error"]["code"] == "payload_too_large"
    assert reader.asked == []
    await nothing_was_stored(db_session, ticket_id)
    logs = logged(caplog)
    for leak in (*PERSONAL, "sss", token_of(address)):
        assert leak not in logs


async def test_a_body_at_the_cap_is_taken(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    payload = event(address, subject="")
    room = MAX_BODY - len(json.dumps(payload).encode())
    body = json.dumps(event(address, email_id=payload["data"]["email_id"], subject="s" * room))
    assert len(body.encode()) == MAX_BODY

    assert (await deliver(db_client, body.encode())).status_code == 200
    assert len(await inbound_of(db_session, ticket_id)) == 1


async def test_too_many_deliveries_from_one_address_are_429_before_the_signature(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    for _ in range(WEBHOOK_RATE):
        assert (await db_client.post(PATH, content=b"{}")).status_code == 401

    unsigned = await db_client.post(PATH, content=b"{}")
    valid = await deliver(db_client, event(address))

    assert (unsigned.status_code, valid.status_code) == (429, 429)
    assert valid.json()["error"]["code"] == "rate_limited"
    assert int(valid.headers["retry-after"]) > 0
    await nothing_was_stored(db_session, ticket_id)


# --- 4. A mail that is acknowledged and stored nowhere ----------------------------------------


async def expect_dropped(
    client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
    payload: dict[str, Any],
    reason: Dropped,
) -> None:
    """The delivery is answered as a stored one is, and logs `reason` with the provider's email
    id and nothing a person wrote."""
    caplog.clear()
    caplog.set_level(logging.DEBUG)

    response = await deliver(client, payload)

    assert (response.status_code, response.json()) == (200, RECEIVED), response.text
    records = [
        record
        for record in caplog.records
        if record.msg in ("support_inbound_dropped", "support_inbound_over_cap")
    ]
    assert [record.__dict__["reason"] for record in records] == [reason.value]
    # Everyone's cap may cost a person who did nothing wrong their answer: Sentry shows it.
    assert records[0].levelno == (logging.ERROR if reason is Dropped.GLOBAL_CAP else logging.INFO)
    assert records[0].__dict__["provider_email_id"] == payload["data"]["email_id"]
    logs = logged(caplog)
    for leak in PERSONAL:
        assert leak not in logs
    assert "support_inbound_stored" not in logs


async def test_unknown_token_or_no_token_is_acknowledged_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    ticket_id, address = thread
    token = token_of(address)
    never_issued = "0" * 32 if token != "0" * 32 else "1" * 32
    cases: list[tuple[str | list[str], Dropped]] = [
        (f"help-878+{never_issued}@support.example.com", Dropped.UNKNOWN_TICKET),
        (REPLY_TO, Dropped.NO_TICKET_ADDRESS),  # the plain mailbox
        ([], Dropped.NO_TICKET_ADDRESS),
        ("someone@example.org", Dropped.NO_TICKET_ADDRESS),
        (f"help-878+{token}@example.org", Dropped.NO_TICKET_ADDRESS),  # another domain
        (f"other+{token}@support.example.com", Dropped.NO_TICKET_ADDRESS),  # another mailbox
        (f"help-878+{token[:-1]}@support.example.com", Dropped.NO_TICKET_ADDRESS),
        (f"help-878+{ticket_id.hex}@support.example.com", Dropped.UNKNOWN_TICKET),  # the id
        (f"help-878+{ticket_id}@support.example.com", Dropped.NO_TICKET_ADDRESS),
    ]

    for recipients, reason in cases:
        await expect_dropped(db_client, caplog, event(recipients), reason)
        assert token not in logged(caplog)

    assert reader.asked == []  # none of them cost a call to the provider
    await nothing_was_stored(db_session, ticket_id)


async def test_a_mail_to_two_tickets_is_stored_on_neither(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    ticket_id, address = thread
    second = await visitor_ticket(db_session)
    second_address = await answered(db_client, world, sender, second.id)

    await expect_dropped(
        db_client,
        caplog,
        event([address], cc=[second_address]),
        Dropped.SEVERAL_TICKET_ADDRESSES,
    )

    assert reader.asked == []
    await nothing_was_stored(db_session, ticket_id)


async def test_the_senders_address_never_matches_a_ticket(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A mail from the very address the staff reply went to, sent to the plain support mailbox:
    without the token it is nobody's answer."""
    ticket_id, _ = thread
    from tests.test_support_replies_api import VISITOR_EMAIL

    await expect_dropped(
        db_client,
        caplog,
        event(REPLY_TO, **{"from": VISITOR_EMAIL}),
        Dropped.NO_TICKET_ADDRESS,
    )

    await nothing_was_stored(db_session, ticket_id)


async def test_mail_for_an_erased_ticket_is_acknowledged_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Two ways a ticket's writer is gone: the account is marked deleted (the erasure has not
    run on this ticket yet: the token still matches), and the erasure has run (no token)."""
    ticket = await user_ticket(db_session, world.customer.id)
    ticket_id = ticket.id
    address = await answered(db_client, world, sender, ticket_id)
    await db_session.execute(
        update(User)
        .where(User.id == world.customer.id)
        .values(status=UserStatus.DELETED, deleted_at=func.now())
    )
    await db_session.commit()

    await expect_dropped(db_client, caplog, event(address), Dropped.ERASED_TICKET)

    await erase_messages(db_session, world.customer.id)
    await db_session.commit()
    await expect_dropped(db_client, caplog, event(address), Dropped.UNKNOWN_TICKET)
    assert reader.asked == []
    assert await stored(db_session) == 0
    assert await inbound_audits(db_session) == []


@pytest.mark.parametrize(
    "headers",
    [
        {"auto-submitted": "auto-replied"},
        {"auto-submitted": "auto-generated"},
        {"auto-submitted": "AUTO-REPLIED; owner-email=x"},
        {"auto-submitted": ""},
        {"precedence": "bulk"},
        {"precedence": "auto_reply"},
        {"precedence": " Junk "},
        {"precedence": "list"},
        {"return-path": "<>"},
        {"return-path": ""},
    ],
)
async def test_auto_reply_or_bulk_mail_is_acknowledged_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    headers: dict[str, str],
) -> None:
    ticket_id, address = thread
    reader.by_id = {
        "words": content(text="I am out of the office zq878-answer-sentinel", headers=headers),
        "a-file": content(text=None, headers=headers, attachments=1),  # a logo, and no words
    }

    for email_id in reader.by_id:
        await expect_dropped(
            db_client, caplog, event(address, email_id=email_id), Dropped.AUTOMATIC_MAIL
        )

    await nothing_was_stored(db_session, ticket_id)


@pytest.mark.parametrize(
    "headers",
    [
        {"auto-submitted": "no"},
        {"auto-submitted": " NO "},
        {"precedence": "first-class"},
        {"return-path": "<person.zq878@example.com>"},
        {"x-auto-response-suppress": "All", "list-unsubscribe": "<mailto:x@example.com>"},
    ],
)
async def test_a_persons_mail_with_ordinary_headers_is_stored(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    headers: dict[str, str],
) -> None:
    ticket_id, address = thread
    reader.answer = content(headers=headers)

    assert (await deliver(db_client, event(address))).status_code == 200
    assert len(await inbound_of(db_session, ticket_id)) == 1


@pytest.mark.parametrize(
    ("sender_address", "reason"),
    [
        ("MAILER-DAEMON@mx.example.net", Dropped.SYSTEM_SENDER),
        ("Mail Delivery System <mailer-daemon@example.net>", Dropped.SYSTEM_SENDER),
        ("postmaster@example.net", Dropped.SYSTEM_SENDER),
        (REPLY_TO, Dropped.OWN_SENDER),
        ("No-Reply@Mail.Example.com", Dropped.OWN_SENDER),  # EMAIL_FROM's address
        ("help-878+0123456789abcdef0123456789abcdef@support.example.com", Dropped.OWN_SENDER),
        # SUPPORT_OWN_ADDRESSES (#986): each entry, whatever the capitals, the name or the tag.
        ("support@example.org", Dropped.OWN_SENDER),
        ("SUPPORT@EXAMPLE.ORG", Dropped.OWN_SENDER),
        ("John Got It Support <Support@Example.org>", Dropped.OWN_SENDER),
        ("support+billing@example.org", Dropped.OWN_SENDER),
        ("Team-878@example.org", Dropped.OWN_SENDER),
        (None, Dropped.NO_SENDER),
        ("", Dropped.NO_SENDER),
        ("not an address", Dropped.NO_SENDER),
        ("a@b.co\r\nBcc: x@example.org", Dropped.NO_SENDER),
        (f"{'x' * 250}@example.org", Dropped.NO_SENDER),  # longer than an address may be
    ],
)
async def test_mail_from_a_delivery_system_from_us_or_from_nobody_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    sender_address: str | None,
    reason: Dropped,
) -> None:
    ticket_id, address = thread

    await expect_dropped(db_client, caplog, event(address, **{"from": sender_address}), reason)

    assert reader.asked == []
    await nothing_was_stored(db_session, ticket_id)


_NAME, _DOMAIN = REPLY_TO.split("@")


@pytest.mark.parametrize(
    "sender_address",
    [
        f"{_NAME}\u200b@{_DOMAIN}",
        f"{_NAME}\u2060@{_DOMAIN}",
        f"{_NAME}@{_DOMAIN[:7]}\u00ad{_DOMAIN[7:]}",
        f"\u200e{REPLY_TO}",
        f"\u061c{REPLY_TO}",
        f"{_NAME}\u034f@{_DOMAIN}",
        f"Ana Lima <{_NAME}\u3164@{_DOMAIN}>",
        f"{_NAME}\U000e0061@{_DOMAIN}",
        "no-reply\u200d@mail.example.com",
        f"{_NAME}+0123456789abcdef\u200b0123456789abcdef@{_DOMAIN}",
        "".join(chr(0x1D5BA - 97 + ord(c)) if c.isalpha() else c for c in REPLY_TO),
        "no\u2011reply@mail.example.com",
        "no-reply@mai\u0307l.example.com",
        f"Support <{_NAME}+team@{_DOMAIN}>",
        f"{_NAME}+0123456789abcdef0123456789abcde@{_DOMAIN}",
        f"{REPLY_TO}.",
    ],
    ids=[
        "zero_width_space",
        "word_joiner",
        "soft_hyphen",
        "left_to_right_mark",
        "arabic_letter_mark",
        "grapheme_joiner",
        "a_filler_and_a_name",
        "a_tag",
        "the_address_we_send_from",
        "a_tickets_address",
        "mathematical_letters",
        "another_hyphen",
        "a_dot_on_a_dot",
        "a_tag_of_our_mailbox",
        "almost_a_tickets_address",
        "a_final_dot",
    ],
)
async def test_a_sender_that_reads_as_our_own_address_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    sender_address: str,
) -> None:
    """The panel would show staff a stranger's words as written by the company."""
    ticket_id, address = thread
    own = event(address, **{"from": sender_address})

    await expect_dropped(db_client, caplog, own, Dropped.OWN_SENDER)

    assert reader.asked == []
    await nothing_was_stored(db_session, ticket_id)


# --- SUPPORT_OWN_ADDRESSES (#986): further addresses of ours -----------------------------------

PUBLIC_MAILBOX: Final = "support@example.org"
PUBLIC_QUOTED: Final = (
    f"{ANSWER}\n\nOn Tue, Dec 1, 2026 at 10:00 AM Support <Support@EXAMPLE.org> wrote:\n"
    "> Thanks for writing zq878-quoted-sentinel.\n> We reset your sign-in."
)


def test_our_addresses_are_the_two_settings_and_the_listed_ones(settings: Settings) -> None:
    ours = {REPLY_TO, "no-reply@mail.example.com"}

    assert InboundConfig.from_settings(settings).own_addresses == {
        *ours,
        PUBLIC_MAILBOX,
        "team-878@example.org",
    }
    none_listed = settings.model_copy(update={"support_own_addresses": []})
    assert InboundConfig.from_settings(none_listed).own_addresses == ours


@pytest.mark.parametrize("own_addresses", ["", " , ,"], ids=["empty", "blanks"])
async def test_with_no_address_listed_only_the_two_settings_are_ours(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Empty, the default: the two addresses are dropped as before, and the mailbox that the
    list is for is anybody's. That is what the list changes."""
    ticket_id, address = thread
    for own in (REPLY_TO, "no-reply@mail.example.com"):
        await expect_dropped(db_client, caplog, event(address, **{"from": own}), Dropped.OWN_SENDER)
    await nothing_was_stored(db_session, ticket_id)

    answer = event(address, **{"from": PUBLIC_MAILBOX})
    assert (await deliver(db_client, answer)).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    assert message.sender_email == PUBLIC_MAILBOX


@pytest.mark.parametrize(
    ("own_addresses", "kept"),
    [(OWN_ADDRESSES, ANSWER), ("", PUBLIC_QUOTED)],
    ids=["listed", "not_listed"],
)
async def test_a_quoted_mail_of_a_listed_address_is_ours(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    kept: str,
) -> None:
    """The same list tells the reader which quoted mail is ours: it goes, as the quote of a
    mail from EMAIL_FROM's address does. Not listed, it is a stranger's and stays."""
    ticket_id, address = thread
    reader.answer = content(text=PUBLIC_QUOTED)

    assert (await deliver(db_client, event(address))).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    assert message.body == kept


async def test_a_sender_is_stored_without_what_a_reader_does_not_see(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    """It may be a person's all the same: their answer is kept, with the address as it reads."""
    ticket_id, address = thread
    claimed = {"from": "Ana <\u200eAna.zq878\u200b@Example.com>"}

    assert (await deliver(db_client, event(address, **claimed))).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    assert message.sender_email == "Ana.zq878@Example.com"


@pytest.mark.parametrize(
    ("text", "html"),
    [
        (None, None),
        ("", ""),
        ("  \r\n\t ", None),
        ("\u200b\ufeff", "<p> </p>"),
        (None, "<img src='https://example.com/pixel.png'><script>x()</script>"),
        (None, '<img alt="alto > ancho" src="https://example.com/pixel.png">'),
        (f"[image: {FILENAME}]", None),  # a picture's place, and no picture
    ],
)
async def test_empty_body_is_acknowledged_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    text: str | None,
    html: str | None,
) -> None:
    ticket_id, address = thread
    reader.answer = content(text=text, html=html)

    await expect_dropped(db_client, caplog, event(address), Dropped.EMPTY_BODY)

    await nothing_was_stored(db_session, ticket_id)


async def test_a_mail_of_nothing_but_the_tickets_token_is_acknowledged_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The token is taken out of every text, and the table refuses the empty one that is left: a
    500, which the provider would bring again for hours."""
    ticket_id, address = thread
    token = address.partition("+")[2].partition("@")[0]
    for text, html in ((token, None), (f"{token.upper()}\u200b", None), (None, f"<p>{token}</p>")):
        reader.answer = content(text=text, html=html)
        await expect_dropped(db_client, caplog, event(address), Dropped.EMPTY_BODY)

    await nothing_was_stored(db_session, ticket_id)


OURS_QUOTED: Final = (
    "On Tue, Dec 1, 2026 at 10:00 AM Support <no-reply@mail.example.com> wrote:\n"
    "> Send us a photo zq878-quoted-sentinel."
)


@pytest.mark.parametrize(
    "mail",
    [
        content(text=None, attachments=2),  # shared from the phone's gallery
        content(text=" \n", html=f'<div><img src="cid:ii_1" alt="{FILENAME}"></div>'),
        content(text=None, html='<img alt="alto > ancho" src="cid:scan.png">'),
        content(text=None, html="<p title='a > b'><img alt='alto > ancho' src='cid:scan.png'></p>"),
        content(text=f"[image: {FILENAME}]\n[image: {FILENAME}]\n\n{OURS_QUOTED}"),  # Gmail
        content(text=f"Sent from my iPhone\n\n{OURS_QUOTED}", attachments=2),
        content(text=f"-- \nAna Lima\n305-555-0100\n\n{OURS_QUOTED}", attachments=2),
    ],
    ids=["nothing", "html", "html_double_quotes", "html_quotes", "gmail", "phone", "signature"],
)
async def test_photos_sent_alone_are_stored_without_text_and_with_their_number(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    mail: ReceivedContent,
) -> None:
    """No text is null, which the panel words in its reader's language; no name of a file is
    kept, served or logged."""
    ticket_id, address = thread
    await backdate(db_session, SupportTicketReply, ticket_id, 60)
    reader.answer = mail
    files = [{"id": f"file-{n}", "filename": FILENAME, "content_type": "image/png"} for n in "ab"]
    caplog.set_level(logging.DEBUG)

    assert (await deliver(db_client, event(address, attachments=files))).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    assert (message.body, message.truncated, message.attachment_count) == (None, False, 2)
    assert await status_of(db_session, ticket_id) is TicketStatus.OPEN
    [audit] = await inbound_audits(db_session, ticket_id)
    assert audit.after is not None
    assert audit.after["attachments"] == 2
    shown = await detail(db_client, world, ticket_id)
    assert (shown["needs_reply"], shown["inbound_count"]) == (True, 1)
    [served] = shown["inbound_messages"]
    assert (served["body"], served["truncated"], served["attachment_count"]) == (None, False, 2)
    assert "zq878-file" not in json.dumps(shown)
    assert "zq878-file" not in logged(caplog)


@pytest.mark.parametrize("whose", ["this_ticket", "another_ticket"])
@pytest.mark.parametrize(
    ("block", "joint"),
    [("<div>{}</div>", "<br>"), ("<p>{}</p>", "</p><p>"), ("<pre>{}</pre>", "\n")],
    ids=["breaks", "paragraphs", "one_block"],
)
async def test_photos_over_a_quoted_header_have_no_text_when_it_is_of_the_ticket(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    block: str,
    joint: str,
    whose: str,
) -> None:
    """The person's own last mail, quoted: the token in its "To:" says that it was to this ticket.
    Delivered twice, stored once. One to another ticket stays, without its token."""
    ticket_id, address = thread
    of_ticket = whose == "this_ticket"
    token = token_of(address) if of_ticket else "fedcba9876543210" * 2
    lines = [
        f"> From: Ana Lima <{PERSON}>",
        "> Sent: Tuesday, December 1, 2026",
        f"> To: John Got It <{address.replace(token_of(address), token)}>",
        "> Subject: Re: Your message",
        "> It leaks zq878-quoted-sentinel.",
    ]
    html = block.format(joint.join(map(escape, lines)))
    reader.answer = content(text=None, html=html, attachments=2)
    payload = event(address)
    caplog.set_level(logging.DEBUG)

    for _ in range(2):
        assert (await deliver(db_client, payload)).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    [audit] = await inbound_audits(db_session, ticket_id)
    [served] = (await detail(db_client, world, ticket_id))["inbound_messages"]
    assert (served["body"], served["attachment_count"]) == (message.body, 2)
    assert audit.after is not None
    assert audit.after["attachments"] == 2
    if of_ticket:
        assert message.body is None
    else:
        assert message.body is not None
        assert message.body.split() == "\n".join(lines).replace(f"+{token}", "").split()
    assert token not in logged(caplog)


@pytest.mark.parametrize("joint", ["<br>", "</p><p>", "\n"], ids=["breaks", "paragraphs", "lines"])
async def test_an_answer_that_names_another_tickets_address_is_kept_without_its_token(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    joint: str,
) -> None:
    """Whatever does not show in the address: neither the table nor the panel, for an agent or an
    admin, holds what gives the other ticket's token back."""
    ticket_id, address = thread
    other = await answered(db_client, world, sender, (await visitor_ticket(db_session)).id)
    token = token_of(other)
    assert token != token_of(address)
    copied = other.replace(token, f"{token[:16]}\u2060{token[16:]}")
    rows = ["> Earlier question", f"Come on Friday, {copied} says", "> Another question"]
    form = "<pre>{}</pre>" if joint == "\n" else "<p>{}</p>"
    html = f"<p>It still leaks.</p>{form.format(joint.join(map(escape, rows)))}"
    reader.answer = content(text=None, html=html)
    caplog.set_level(logging.DEBUG)

    assert (await deliver(db_client, event(address))).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    assert message.body is not None
    assert f"Come on Friday, {other.replace(f'+{token}', '')} says" in message.body
    texts = [message.body, logged(caplog)]
    for staff in (world.agent, world.admin):
        response = await db_client.get(f"{STAFF}/{ticket_id}", headers=staff.headers)
        [served] = response.json()["inbound_messages"]
        assert served["body"] == message.body
        texts.append(served["body"])
    for text in texts:
        assert token not in re.sub("[^0-9a-f]", "", text.lower())
        assert token[:16] not in text


async def test_a_photo_with_a_text_too_long_to_be_read_is_not_said_to_have_none(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    """The person's words may be under the quote, past what is read: the text stays, marked as
    cut."""
    ticket_id, address = thread
    long_quote = OURS_QUOTED + "\n> zq878-quoted" * 4_000
    reader.answer = content(text=f"{long_quote}\nIt leaks, see the photo.", attachments=1)

    assert (await deliver(db_client, event(address))).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    assert message.body is not None
    assert (len(message.body), message.truncated) == (10_000, True)
    assert message.attachment_count == 1


REPLY: Final = "Please call tomorrow morning."
# What uses up all that is read of a mail and shows nothing: 50,000 line breaks; 10,001 tags of a
# table with nothing in its cells; a style sheet of 510,000 characters.
BLANK_LINES: Final = "\n" * 50_000
EMPTY_TABLE: Final = "<table>" + ("<tr>" + "<td></td>" * 9 + "</tr>") * 500 + "</table>"
LONG_STYLE: Final = "<style>" + "p {color: navy;}\n" * 30_000 + "</style>"
LONG_QUOTE: Final = OURS_QUOTED + "\n> Old service information." * 2_300
# Nothing but the quote is found in what is read of it: it is kept, as far as a text is.
QUOTE_KEPT: Final = LONG_QUOTE[:10_000].rstrip()
INSIDE_THE_TAGS: Final = "<p></p>" * 4_998 + f"<p>{REPLY}</p>"  # 9,998 tags of the 10,000
# An HTML part with nothing of the person's: the line a phone adds, only the quote of our mail, or
# a signature.
PHONE_LINE: Final = "Sent from my iPhone"
PHONE_HTML: Final = f"<p>{PHONE_LINE}</p>"
QUOTE_HTML: Final = "<p>" + escape(OURS_QUOTED).replace("\n", "<br>") + "</p>"
SIGNATURE_HTML: Final = "<div>-- <br>Ana Lima<br>305-555-0100</div>"
SIGNATURE: Final = "--\nAna Lima\n305-555-0100"  # as it is read, when nothing else is there
# None is a signature: the dashes share their line with the answer, for a line break of the source
# shows as a space; they are an empty value of a table; or there are more lines under them than a
# signature has, with the blank ones of the mail.
SAME_LINE_HTML: Final = f"<p>-- \n{REPLY}</p>"
SAME_LINE_CRLF_HTML: Final = f"<div>-- \r\n  <strong>{REPLY}</strong></div>"
TABLE_HTML: Final = f"<table><tr><td><p>--&nbsp;</p></td></tr></table><p>{REPLY}</p>"
LINES: Final = ["Monday", "", "", *(f"Room {number}" for number in range(1, 10)), REPLY]  # 13
LINES_HTML: Final = "<div>-- </div>" + "".join(f"<div>{line or '<br>'}</div>" for line in LINES)
LINES_KEPT: Final = "\n".join(["-- ", *LINES]).replace("\n\n\n", "\n\n")


@pytest.mark.parametrize(
    ("mail", "body", "truncated"),
    [
        # The answer is past what is read, and nothing shows before it: no text, and cut.
        (content(text=BLANK_LINES + REPLY, attachments=1), None, True),
        (content(text=None, html=f"{EMPTY_TABLE}<p>{REPLY}</p>", attachments=1), None, True),
        (content(text=None, html=f"{LONG_STYLE}<p>{REPLY}</p>", attachments=1), None, True),
        (content(text=BLANK_LINES + REPLY), None, True),
        (content(text=None, html=f"{EMPTY_TABLE}<p>{REPLY}</p>"), None, True),
        (content(text=None, html=f"{LONG_STYLE}<p>{REPLY}</p>"), None, True),
        (content(text=BLANK_LINES + REPLY, html="<p> </p>"), None, True),
        # Something shows before it: that, and cut.
        (content(text=None, html=f"<p>Hi</p>{EMPTY_TABLE}{REPLY}", attachments=1), "Hi", True),
        (content(text=None, html=f"<p>Hi</p>{LONG_STYLE}{REPLY}", attachments=1), "Hi", True),
        (content(text=f"{LONG_QUOTE}\n{REPLY}", attachments=1), QUOTE_KEPT, True),
        (content(text=f"{LONG_QUOTE}\n{REPLY}"), QUOTE_KEPT, True),
        (content(text=f"Hi\n\n{LONG_QUOTE}\n{REPLY}"), "Hi", True),
        # Nothing shows in what is read of the text part, and the HTML part, read in its place, has
        # nothing of the person's: what it has, and cut.
        (content(text=BLANK_LINES + REPLY, html=PHONE_HTML, attachments=1), PHONE_LINE, True),
        (content(text=BLANK_LINES + REPLY, html=PHONE_HTML), PHONE_LINE, True),
        (content(text=BLANK_LINES + REPLY, html=QUOTE_HTML, attachments=1), OURS_QUOTED, True),
        (content(text=BLANK_LINES + REPLY, html=QUOTE_HTML), OURS_QUOTED, True),
        (content(text=BLANK_LINES + REPLY, html=SIGNATURE_HTML, attachments=1), SIGNATURE, True),
        (content(text=BLANK_LINES + REPLY, html=SIGNATURE_HTML), SIGNATURE, True),
        # All of it was read: the answer, whole.
        (content(text=REPLY, attachments=1), REPLY, False),
        (content(text=BLANK_LINES + REPLY, html=f"<p>{REPLY}</p>", attachments=1), REPLY, False),
        (content(text="\n" * (50_000 - len(REPLY)) + REPLY, attachments=1), REPLY, False),
        (content(text=None, html=INSIDE_THE_TAGS, attachments=1), REPLY, False),
        (content(text=BLANK_LINES + REPLY, html=f"<p>{REPLY}</p>{SIGNATURE_HTML}"), REPLY, False),
        (content(text=None, html=SAME_LINE_HTML, attachments=1), f"-- {REPLY}", False),
        (content(text=None, html=SAME_LINE_CRLF_HTML, attachments=1), f"-- {REPLY}", False),
        (content(text=BLANK_LINES + REPLY, html=SAME_LINE_HTML), f"-- {REPLY}", False),
        (content(text=None, html=f"<p>Hi</p>{SAME_LINE_HTML}"), f"Hi\n\n-- {REPLY}", False),
        (content(text=None, html=TABLE_HTML, attachments=1), f"--\n\n{REPLY}", False),
        (content(text=None, html=f"<p>Hi</p>{TABLE_HTML}"), f"Hi\n\n--\n\n{REPLY}", False),
        (content(text=None, html=LINES_HTML, attachments=1), LINES_KEPT, False),
        (content(text=None, html=f"<p>Hi</p>{LINES_HTML}"), f"Hi\n\n{LINES_KEPT}", False),
        # All of it was read, and nothing in it is the person's: a photo sent alone; with no file,
        # all of it.
        (content(text="\n" * 50_000, html=PHONE_HTML, attachments=1), None, False),
        (content(text="\n" * 50_000, html=SIGNATURE_HTML, attachments=1), None, False),
        (content(text="\n" * 50_000, html=QUOTE_HTML), OURS_QUOTED, False),
    ],
    ids=[
        "blank_lines",
        "empty_table",
        "long_style",
        "blank_lines_no_file",
        "empty_table_no_file",
        "long_style_no_file",
        "blank_lines_and_blank_html_no_file",
        "greeting_then_table",
        "greeting_then_style",
        "long_quote",
        "long_quote_no_file",
        "greeting_then_long_quote_no_file",
        "blank_lines_and_phone_line",
        "blank_lines_and_phone_line_no_file",
        "blank_lines_and_quote",
        "blank_lines_and_quote_no_file",
        "blank_lines_and_signature",
        "blank_lines_and_signature_no_file",
        "short",
        "blank_lines_and_html",
        "just_inside_the_text_limit",
        "just_inside_the_tags_limit",
        "blank_lines_and_signed_html_no_file",
        "dashes_on_the_line_of_the_answer",
        "dashes_on_the_line_of_the_answer_crlf",
        "blank_lines_and_dashes_on_the_line_of_the_answer_no_file",
        "greeting_then_dashes_on_the_line_of_the_answer_no_file",
        "dashes_in_a_table",
        "greeting_then_dashes_in_a_table_no_file",
        "dashes_and_thirteen_lines",
        "greeting_then_dashes_and_thirteen_lines_no_file",
        "whole_blank_text_and_phone_line",
        "whole_blank_text_and_signature",
        "whole_blank_text_and_quote_no_file",
    ],
)
async def test_an_answer_past_what_is_read_is_never_lost_in_silence(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    mail: ReceivedContent,
    body: str | None,
    truncated: bool,
) -> None:
    """Only a part of a mail is read. When the person's answer is not in it, the ticket still
    gets the mail, marked as cut, with files or without: staff know to open the mailbox. Never
    nothing at all, and never "a photo sent alone"."""
    ticket_id, address = thread
    reader.answer = mail
    payload = event(address)

    for _ in range(2):  # delivered again: still one
        assert (await deliver(db_client, payload)).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    assert len(await inbound_audits(db_session, ticket_id)) == 1
    files = mail.attachment_count or 0
    [served] = (await detail(db_client, world, ticket_id))["inbound_messages"]
    assert (message.body, message.truncated, message.attachment_count) == (body, truncated, files)
    assert (served["body"], served["truncated"], served["attachment_count"]) == (
        body,
        truncated,
        files,
    )


@pytest.mark.parametrize("lines", [12, 13])
@pytest.mark.parametrize(
    ("pair", "known"),
    [
        ("<div>Kitchen</div><div>Sink</div>", True),
        ("<p>Kitchen<br>Sink</p>", True),
        ("<pre>Kitchen\nSink</pre>", True),
        ('<p style="white-space:pre-line">Kitchen\nSink</p>', True),
        (
            '<p><span style="display:block">Kitchen</span>'
            '<span style="display:block">Sink</span></p>',
            False,
        ),
        ('<p>Kitchen<span style="display:block">Sink</span></p>', False),
        ("<center>Kitchen</center><center>Sink</center>", False),
    ],
    ids=["blocks", "break", "pre", "kept_break", "two_styles", "one_style", "centers"],
)
async def test_the_last_words_go_only_with_a_signature_whose_lines_are_known(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    pair: str,
    known: bool,
    lines: int,
) -> None:
    """A signature has 12 lines at most. Where a style or an element may give words a line of
    their own, their number is not known, and all of them stay."""
    ticket_id, address = thread
    rooms = "".join(f"<div>Room {number}</div>" for number in range(1, lines - 2))
    html = f"<p>It still leaks.</p><div>-- </div>{pair}{rooms}<div>{REPLY}</div>"
    reader.answer = content(text=None, html=html, attachments=1)
    payload = event(address)

    for _ in range(2):  # delivered again: still one
        assert (await deliver(db_client, payload)).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    assert len(await inbound_audits(db_session, ticket_id)) == 1
    assert (message.truncated, message.attachment_count) == (False, 1)
    body = message.body or ""
    goes = known and lines == 12
    assert (body == "It still leaks.") is goes
    assert goes or (body.startswith("It still leaks.\n\n--") and body.endswith(REPLY))
    [served] = (await detail(db_client, world, ticket_id))["inbound_messages"]
    assert (served["body"], served["truncated"], served["attachment_count"]) == (body, False, 1)


@pytest.mark.parametrize(
    ("text", "html"),
    [
        (f"It leaks here:\n[image: {FILENAME}]\nSince Monday.\n\n{OURS_QUOTED}", None),
        (
            None,
            f'<p title="A > B">It leaks here:</p><img alt="1 > 2 {FILENAME}" src="cid:ii_1">'
            "<p class='a > b'>Since Monday.</p>",
        ),
    ],
    ids=["text", "html"],
)
async def test_words_sent_with_a_photo_are_stored_without_its_name(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    text: str | None,
    html: str | None,
) -> None:
    ticket_id, address = thread
    reader.answer = content(text=text, html=html, attachments=1)

    assert (await deliver(db_client, event(address))).status_code == 200
    [message] = await inbound_of(db_session, ticket_id)
    assert (message.body, message.attachment_count) == ("It leaks here:\n\nSince Monday.", 1)


async def test_a_quote_is_known_by_our_name_and_by_the_persons_own_address(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    when = "On Tue, Dec 1, 2026 at 10:00 AM"
    reader.by_id = {
        "ours": content(text=f"One.\n\n{when}, John Got It wrote:\n> Which phone?"),
        "theirs": content(text=f"Two.\n\n{when} Ana <{PERSON}> wrote:\n> It fails."),
        "a-third-person": content(text=f"Three.\n\n{when} Luis <luis@example.com> wrote:\n> No."),
    }
    for email_id in reader.by_id:
        assert (await deliver(db_client, event(address, email_id=email_id))).status_code == 200

    messages = await inbound_of(db_session, ticket_id)
    assert {message.provider_email_id: message.body for message in messages} == {
        "ours": "One.",
        "theirs": "Two.",
        "a-third-person": f"Three.\n\n{when} Luis <luis@example.com> wrote:\n> No.",
    }


@pytest.mark.parametrize(
    "quote",
    [f"{OURS_QUOTED}\nNo.", f"{OURS_QUOTED} NO."],
    ids=["under_the_quote", "on_the_quoted_line"],
)
async def test_a_mail_that_is_only_the_quote_of_ours_keeps_its_text(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    quote: str,
) -> None:
    """Nothing above the quote: the answer may be written inside it, so the whole text stays."""
    ticket_id, address = thread
    reader.answer = content(text=quote)

    assert (await deliver(db_client, event(address))).status_code == 200
    [message] = await inbound_of(db_session, ticket_id)
    assert message.body == quote


async def test_an_event_of_another_type_is_acknowledged_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    payload = {**event(address), "type": "email.delivered"}

    response = await deliver(db_client, payload)

    assert (response.status_code, response.json()) == (200, RECEIVED)
    assert reader.asked == []
    await nothing_was_stored(db_session, ticket_id)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ReceivedEmailGoneError(), Dropped.CONTENT_GONE),
        (ReceivedEmailUnreadableError(), Dropped.CONTENT_UNREADABLE),
    ],
)
async def test_an_email_the_provider_cannot_give_is_acknowledged_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    reason: Dropped,
) -> None:
    ticket_id, address = thread
    reader.error = error

    await expect_dropped(db_client, caplog, event(address), reason)

    await nothing_was_stored(db_session, ticket_id)


async def test_a_provider_that_cannot_be_read_now_is_503_and_the_next_delivery_stores(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    ticket_id, address = thread
    payload = event(address)
    reader.error = ReceivedEmailUnavailableError()
    caplog.set_level(logging.DEBUG)

    failed = await deliver(db_client, payload)

    assert failed.status_code == 503, failed.text
    assert failed.json()["error"]["code"] == "inbound_unavailable"
    await nothing_was_stored(db_session, ticket_id)
    [record] = [r for r in caplog.records if r.msg == "support_inbound_content_unavailable"]
    assert record.levelno == logging.ERROR  # docs/railway.md: what to look for
    assert record.__dict__["provider_email_id"] == payload["data"]["email_id"]
    for leak in (*PERSONAL, token_of(address)):
        assert leak not in logged(caplog)

    reader.error = None
    again = await deliver(db_client, payload)
    assert again.status_code == 200
    assert len(await inbound_of(db_session, ticket_id)) == 1


async def test_every_acknowledged_delivery_gets_the_same_answer(
    db_client: httpx.AsyncClient,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    """Stored, a copy, an unknown token, no token: the caller cannot tell them apart, so a
    token cannot be tested for."""
    _, address = thread
    payload = event(address)
    answers = [
        await deliver(db_client, payload),
        await deliver(db_client, payload),
        await deliver(db_client, event(f"help-878+{'a' * 32}@support.example.com")),
        await deliver(db_client, event(REPLY_TO)),
    ]

    def shape(response: httpx.Response) -> tuple[int, bytes, list[str]]:
        names = sorted(name for name in response.headers if name != "x-request-id")
        return response.status_code, response.content, names

    assert len({(code, body, tuple(names)) for code, body, names in map(shape, answers)}) == 1


# --- 5. Caps ----------------------------------------------------------------------------------

# A photo sent alone takes a place as words do.
EITHER_ANSWER: Final = pytest.mark.parametrize(
    "mail", [content(), content(text=None, attachments=1)], ids=["words", "a_photo_alone"]
)


@EITHER_ANSWER
async def test_over_the_per_ticket_cap_is_acknowledged_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    mail: ReceivedContent,
) -> None:
    ticket_id, address = thread
    reader.answer = mail
    other = await visitor_ticket(db_session)
    other_id = other.id
    other_address = await answered(db_client, world, sender, other_id)
    for _ in range(PER_TICKET):
        assert (await deliver(db_client, event(address))).status_code == 200
    asked = len(reader.asked)

    await expect_dropped(db_client, caplog, event(address), Dropped.TICKET_CAP)

    assert "support_inbound_over_cap" in logged(caplog)
    assert len(await inbound_of(db_session, ticket_id)) == PER_TICKET
    assert len(await inbound_audits(db_session, ticket_id)) == PER_TICKET
    assert len(reader.asked) == asked  # a full ticket costs no call to the provider
    # The cap is the ticket's own: another ticket still takes its answers.
    assert (await deliver(db_client, event(other_address))).status_code == 200
    assert len(await inbound_of(db_session, other_id)) == 1


async def test_the_per_ticket_cap_is_a_rolling_day_and_erased_answers_still_count(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    ticket_id, address = thread

    async def audited(age: timedelta) -> None:
        await db_session.execute(
            insert(AuditLog).values(
                actor_user_id=None,
                action=AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE.value,
                entity_type=AuditEntityType.SUPPORT_TICKET.value,
                entity_id=ticket_id,
                before={},
                after={},
                created_at=func.now() - age,
            )
        )
        await db_session.commit()

    # A day and a minute ago: outside the window, however many.
    for _ in range(PER_TICKET + 2):
        await audited(timedelta(days=1, minutes=1))
    assert (await deliver(db_client, event(address))).status_code == 200
    assert len(await inbound_of(db_session, ticket_id)) == 1

    # Within the day: they count, though their answers are not in the table (erased ones).
    for _ in range(PER_TICKET - 1):
        await audited(timedelta(hours=23, minutes=59))
    await expect_dropped(db_client, caplog, event(address), Dropped.TICKET_CAP)
    assert len(await inbound_of(db_session, ticket_id)) == 1


@EITHER_ANSWER
async def test_over_the_hourly_cap_is_acknowledged_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    caplog: pytest.LogCaptureFixture,
    mail: ReceivedContent,
) -> None:
    """HOURLY answers on as many tickets (one each: no ticket is near its own cap); the next,
    on one more ticket, is dropped."""
    reader.answer = mail
    addresses: list[tuple[uuid.UUID, str]] = []
    for _ in range(HOURLY + 1):
        ticket = await visitor_ticket(db_session)
        addresses.append((ticket.id, await answered(db_client, world, sender, ticket.id)))
    for _, address in addresses[:HOURLY]:
        assert (await deliver(db_client, event(address))).status_code == 200
    last_id, last_address = addresses[-1]

    await expect_dropped(db_client, caplog, event(last_address), Dropped.GLOBAL_CAP)

    assert "support_inbound_over_cap" in logged(caplog)
    assert await stored(db_session) == HOURLY
    assert await inbound_of(db_session, last_id) == []
    assert await status_of(db_session, last_id) is TicketStatus.IN_PROGRESS
    assert len(await inbound_audits(db_session)) == HOURLY


async def test_the_hourly_cap_is_a_rolling_hour(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    ticket_id, address = thread

    async def audited(age: timedelta) -> None:
        await db_session.execute(
            insert(AuditLog).values(
                actor_user_id=None,
                action=AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE.value,
                entity_type=AuditEntityType.SUPPORT_TICKET.value,
                entity_id=uuid.uuid4(),  # any other ticket
                before={},
                after={},
                created_at=func.now() - age,
            )
        )
        await db_session.commit()

    for _ in range(HOURLY + 3):
        await audited(timedelta(minutes=61))
    assert (await deliver(db_client, event(address))).status_code == 200

    for _ in range(HOURLY - 1):
        await audited(timedelta(minutes=59))
    await expect_dropped(db_client, caplog, event(address), Dropped.GLOBAL_CAP)
    assert len(await inbound_of(db_session, ticket_id)) == 1


async def test_mails_that_are_never_stored_cannot_spend_more_reads_than_the_tickets_budget(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    limiter: InMemoryRateLimiter,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Automatic mails are known only once read, and are not stored: they would cost a call to
    the provider each, for ever. The ticket's read budget ends that, for a day."""
    ticket_id, address = thread
    other = await visitor_ticket(db_session)
    other_address = await answered(db_client, world, sender, other.id)
    reader.answer = content(headers={"auto-submitted": "auto-replied"})
    for _ in range(READS_PER_TICKET):
        await expect_dropped(db_client, caplog, event(address), Dropped.AUTOMATIC_MAIL)
    assert len(reader.asked) == READS_PER_TICKET

    await expect_dropped(db_client, caplog, event(address), Dropped.TICKET_READS)

    assert "support_inbound_over_cap" in logged(caplog)
    assert len(reader.asked) == READS_PER_TICKET
    # Even a person's real answer waits a day on this ticket; another ticket's is read,
    # however many mails of this one come: they take nothing from everyone's reads.
    reader.answer = content()
    for _ in range(READS_HOURLY):
        await expect_dropped(db_client, caplog, event(address), Dropped.TICKET_READS)
    assert (await deliver(db_client, event(other_address))).status_code == 200
    assert len(reader.asked) == READS_PER_TICKET + 1
    limiter.clock = clock_at(STARTED + DAY - 1)
    await expect_dropped(db_client, caplog, event(address), Dropped.TICKET_READS)
    assert await inbound_of(db_session, ticket_id) == []
    limiter.clock = clock_at(STARTED + DAY)
    assert (await deliver(db_client, event(address))).status_code == 200
    assert len(await inbound_of(db_session, ticket_id)) == 1


async def test_every_copy_of_a_mail_its_ticket_has_no_read_for_is_dropped_unread(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    limiter: InMemoryRateLimiter,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The provider may deliver one event more than once. A copy is refused as the first was: were
    the first remembered as seen, the next would pass for a mail that was let in before, and be
    read and stored over the ticket's budget."""
    ticket_id, address = thread
    other = await visitor_ticket(db_session)
    other_address = await answered(db_client, world, sender, other.id)
    automatic = content(headers={"auto-submitted": "auto-replied"})
    reader.answer = automatic
    for _ in range(READS_PER_TICKET):
        await expect_dropped(db_client, caplog, event(address), Dropped.AUTOMATIC_MAIL)
    reader.answer = content()
    late = event(address)

    for _ in range(READS_HOURLY):
        await expect_dropped(db_client, caplog, late, Dropped.TICKET_READS)

    assert late["data"]["email_id"] not in reader.asked
    assert await inbound_of(db_session, ticket_id) == []
    # No copy took one of everyone's reads: those left are all there for another ticket.
    reader.answer = automatic
    for _ in range(READS_HOURLY - READS_PER_TICKET):
        await expect_dropped(db_client, caplog, event(other_address), Dropped.AUTOMATIC_MAIL)
    assert len(reader.asked) == READS_HOURLY
    # Refused as long as the ticket is full: a day from the first of its reads (all at one instant
    # here), and not until midnight.
    reader.answer = content()
    limiter.clock = clock_at(STARTED + DAY - 1)
    await expect_dropped(db_client, caplog, late, Dropped.TICKET_READS)
    # Replayed by hand once there is room, the same event is read and stored.
    limiter.clock = clock_at(STARTED + DAY)
    assert (await deliver(db_client, late)).status_code == 200
    [message] = await inbound_of(db_session, ticket_id)
    assert message.provider_email_id == late["data"]["email_id"]


async def test_a_mail_delivered_again_after_an_outage_counts_once_against_its_ticket(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    limiter: InMemoryRateLimiter,
    thread: tuple[uuid.UUID, str],
) -> None:
    """The provider brings a mail again after every 503. Counted each time, two mails would spend
    their ticket's day during an outage, and be dropped once they can be read."""
    ticket_id, address = thread
    mails = [event(address), event(address)]
    reader.error = ReceivedEmailUnavailableError()
    for hour in (0, 2, 5):
        limiter.clock = clock_at(3_600.0 * hour)
        for mail in mails:
            assert (await deliver(db_client, mail)).status_code == 503
    assert len(reader.asked) == 6 > READS_PER_TICKET
    reader.error = None
    mails.append(event(address))  # a new one has room too: the outage took two of the ticket's

    for mail in mails:
        assert (await deliver(db_client, mail)).status_code == 200

    assert {message.provider_email_id for message in await inbound_of(db_session, ticket_id)} == {
        mail["data"]["email_id"] for mail in mails
    }


async def test_a_mail_that_was_let_in_keeps_its_place_as_long_as_the_provider_brings_it_again(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    reader: FakeReader,
    limiter: InMemoryRateLimiter,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The provider cannot give one mail for more than a day, over all the times it delivers it
    again (https://resend.com/docs/webhooks/retries-and-replays), and other mails take every place
    of the ticket that is free meanwhile. The mail was let in: once it can be read, it is stored."""
    ticket_id, address = thread
    waiting = event(address)
    waiting_id = waiting["data"]["email_id"]
    now = DAY - 60.0  # and midnight, where a day's count would start again, is a minute away

    async def the_ticket_fills_up() -> int:
        """Mails that are read and never stored, until the ticket takes no more."""
        for taken in range(READS_PER_TICKET + 1):
            asked = len(reader.asked)
            assert (await deliver(db_client, event(address))).status_code == 200
            if len(reader.asked) == asked:
                return taken
        raise AssertionError("the ticket has no limit")

    taken = []
    for wait in (0, 5, 5 * 60, 30 * 60, 2 * 3_600, 5 * 3_600, 10 * 3_600, 10 * 3_600):
        now += wait
        limiter.clock = clock_at(now)
        reader.error = ReceivedEmailUnavailableError()
        assert (await deliver(db_client, waiting)).status_code == 503
        reader.error, reader.answer = None, content(headers={"precedence": "bulk"})
        taken.append(await the_ticket_fills_up())
    # The other three places were taken at once, and again when their day was over.
    assert taken == [READS_PER_TICKET - 1, 0, 0, 0, 0, 0, 0, READS_PER_TICKET - 1]
    assert reader.asked.count(waiting_id) == 8
    reader.answer = content()
    await expect_dropped(db_client, caplog, event(address), Dropped.TICKET_READS)

    assert (await deliver(db_client, waiting)).status_code == 200

    [message] = await inbound_of(db_session, ticket_id)
    assert message.provider_email_id == waiting_id


@pytest.mark.parametrize("spent_by", ["automatic_mails", "an_outage_of_the_provider"])
async def test_when_everyones_reads_are_spent_a_mail_is_503_and_a_later_delivery_stores_it(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    limiter: InMemoryRateLimiter,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    spent_by: str,
) -> None:
    """The provider is read at most READS_HOURLY times an hour, and who spent the hour is not
    who comes next: that answer is not dropped, the provider brings it again. Its ticket let it
    in already, and other mails cannot take its place meanwhile."""
    ticket_id, address = thread
    outage = spent_by == "an_outage_of_the_provider"
    reader.answer = content(headers={"precedence": "bulk"})
    reader.error = ReceivedEmailUnavailableError() if outage else None
    others: list[str] = []
    for _ in range(3):
        ticket = await visitor_ticket(db_session)
        others.append(await answered(db_client, world, sender, ticket.id))
    for number in range(READS_HOURLY):
        response = await deliver(db_client, event(others[number % 3]))
        assert response.status_code == (503 if outage else 200)
    reader.answer, reader.error = content(), None
    waiting = event(address)
    caplog.clear()

    refused = await deliver(db_client, waiting)

    assert (refused.status_code, refused.json()["error"]["code"]) == (503, "inbound_unavailable")
    assert len(reader.asked) == READS_HOURLY
    [record] = [r for r in caplog.records if r.msg == "support_inbound_reads_spent"]
    assert record.levelno == logging.WARNING
    assert record.__dict__["provider_email_id"] == waiting["data"]["email_id"]
    await nothing_was_stored(db_session, ticket_id)

    # The same event, delivered again: within the hour, and in the next one, after other mails
    # took all the room its ticket had left.
    limiter.clock = clock_at(3_599.0)
    assert (await deliver(db_client, waiting)).status_code == 503
    limiter.clock = clock_at(3_600.0)
    reader.answer = content(headers={"precedence": "bulk"})
    for _ in range(READS_PER_TICKET - 1):
        await expect_dropped(db_client, caplog, event(address), Dropped.AUTOMATIC_MAIL)
    await expect_dropped(db_client, caplog, event(address), Dropped.TICKET_READS)
    reader.answer = content()
    assert (await deliver(db_client, waiting)).status_code == 200
    [message] = await inbound_of(db_session, ticket_id)
    assert message.provider_email_id == waiting["data"]["email_id"]


@pytest.mark.parametrize("uncounted", ["the_tickets", "everyones"])
async def test_a_read_budget_that_cannot_be_counted_is_503_and_reads_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    app: FastAPI,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
    caplog: pytest.LogCaptureFixture,
    uncounted: str,
) -> None:
    """Redis down, before the ticket's budget or between the two: the budget fails closed (no call
    to the provider that was not counted), and the provider delivers again later. The per-caller
    limit before it fails open, as everywhere: the signature is the credential."""
    ticket_id, address = thread

    class Failing(InMemoryRateLimiter):
        down = True

        async def admit(self, *args: Any, **kwargs: Any) -> bool:
            if self.down and uncounted == "the_tickets":
                raise ConnectionError("redis is down")
            return await super().admit(*args, **kwargs)

        async def hit(self, *args: Any, **kwargs: Any) -> RateLimitResult:
            if self.down:
                raise ConnectionError("redis is down")
            return await super().hit(*args, **kwargs)

    failing = Failing(clock=clock_at(STARTED))
    app.dependency_overrides[get_rate_limiter] = lambda: failing
    waiting = event(address)

    for _ in range(READS_PER_TICKET + 1):
        response = await deliver(db_client, waiting)
        assert response.status_code == 503, response.text
        assert response.json()["error"]["code"] == "inbound_unavailable"
    assert reader.asked == []
    await nothing_was_stored(db_session, ticket_id)

    # Redis is back. Whatever was counted of it, the mail is one of its ticket's, no more, no less.
    failing.down = False
    assert (await deliver(db_client, waiting)).status_code == 200
    assert len(await inbound_of(db_session, ticket_id)) == 1
    reader.answer = content(headers={"precedence": "bulk"})
    for _ in range(READS_PER_TICKET - 1):
        await expect_dropped(db_client, caplog, event(address), Dropped.AUTOMATIC_MAIL)
    await expect_dropped(db_client, caplog, event(address), Dropped.TICKET_READS)


# --- 7. The token in the Reply-To ------------------------------------------------------------


async def test_outbound_reply_carries_the_tickets_token_in_its_reply_to(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[int] = []

    def token_hex(size: int) -> str:
        made.append(size)
        return f"{len(made):x}" * size * 2

    monkeypatch.setattr("app.modules.support.replies.secrets", SimpleNamespace(token_hex=token_hex))
    first = await visitor_ticket(db_session)
    second = await visitor_ticket(db_session)
    first_id, second_id = first.id, second.id

    address = await answered(db_client, world, sender, first_id)
    again = await answered(db_client, world, sender, first_id)
    other = await answered(db_client, world, sender, second_id)

    token = token_of(address)
    assert again == address  # one token per ticket, made once
    # 128 bits each, as the system's generator gave them: nothing of the ticket is in it.
    assert (made, token, token_of(other)) == ([16, 16], "1" * 32, "2" * 32)
    stored_token = await db_session.scalar(
        select(SupportTicket.reply_token).where(SupportTicket.id == first_id)
    )
    assert stored_token == token
    assert len(address.partition("@")[0]) <= 64
    # In the header alone: never in what the person reads.
    for message in sender.sent:
        assert token not in message.text
        assert token not in message.html
        assert token not in message.subject


async def test_a_resend_carries_the_same_token_and_never_makes_one(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    from app.integrations.email import EmailRefusedError

    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sender.error = EmailRefusedError()
    failed = await reply(db_client, world.agent, ticket_id)
    assert (failed.status_code, failed.json()["email_status"]) == (201, "failed")
    token = await db_session.scalar(
        select(SupportTicket.reply_token).where(SupportTicket.id == ticket_id)
    )
    assert token is not None  # made with the reply, whatever became of its email
    sender.error = None

    resent = await db_client.post(
        f"{reply_path(ticket_id)}/{failed.json()['id']}/resend", headers=world.agent.headers
    )

    assert resent.status_code == 200, resent.text
    assert sender.sent[-1].reply_to == f"help-878+{token}@support.example.com"

    # A reply stored before the switch was on: its ticket has no token, and a resend, which
    # never writes the ticket, sends with the plain mailbox.
    await db_session.execute(
        update(SupportTicket).where(SupportTicket.id == ticket_id).values(reply_token=None)
    )
    await db_session.execute(
        update(SupportTicketReply)
        .where(SupportTicketReply.ticket_id == ticket_id)
        .values(email_status="failed")
    )
    await db_session.commit()
    older = await db_client.post(
        f"{reply_path(ticket_id)}/{failed.json()['id']}/resend", headers=world.agent.headers
    )
    assert older.status_code == 200, older.text
    assert sender.sent[-1].reply_to == REPLY_TO
    assert (
        await db_session.scalar(
            select(SupportTicket.reply_token).where(SupportTicket.id == ticket_id)
        )
    ) is None


async def test_the_token_is_in_no_answer_no_audit_row_and_no_log(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id
    sent = await reply(db_client, world.agent, ticket_id)
    address = sender.sent[-1].reply_to
    assert address is not None
    token = token_of(address)
    # The person's own last mail, quoted by Outlook over the answer: its "To:" is the address,
    # with the part before the @ as the name. Then the token as a mail app may break it.
    name = address.partition("@")[0]
    reader.answer = content(
        text=f"From: Ana <{PERSON}>\nSent: Tuesday, December 1, 2026\nTo: {name} <{address}>\n"
        f"Subject: {SUBJECT}\n\n{ANSWER}\n> {token[:20]}=\n> {token[20:]}"
    )
    delivered = await deliver(db_client, event(address))
    shown = await db_client.get(f"{STAFF}/{ticket_id}", headers=world.agent.headers)
    listed = await db_client.get(STAFF, headers=world.agent.headers)
    [message] = shown.json()["inbound_messages"]
    assert f"To: help-878 <{REPLY_TO}>\n" in message["body"]  # kept, without the token
    assert token not in re.sub(r"[^0-9a-f]", "", message["body"])

    assert delivered.status_code == 200
    for response in (sent, delivered, shown, listed):
        assert token not in response.text
        assert "reply_token" not in response.text
    for audit in await audit_of(db_session, ticket_id):
        assert token not in json.dumps([audit.before, audit.after, audit.reason])
    logs = logged(caplog)
    assert "support_inbound_stored" in logs
    for leak in (token, address, *PERSONAL):
        assert leak not in logs


# --- 8. What a stranger wrote is inert --------------------------------------------------------


async def test_html_script_giant_lines_and_header_injection_are_stored_inert(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    thread: tuple[uuid.UUID, str],
) -> None:
    ticket_id, address = thread
    second = await visitor_ticket(db_session)
    second_id = second.id
    second_address = await answered(db_client, world, sender, second_id)
    markup = '<script>alert("zq878")</script><img src=x onerror=alert(1)> <b>bold</b> {{7*7}}'
    cases = {
        "text-markup": content(text=markup),
        "html-only": content(
            text=None,
            html="<style>p{}</style><p>Hello <a href='https://evil.example/x'>click</a></p>"
            "<script>alert(1)</script><img src='https://evil.example/pixel.png'>",
        ),
        "giant-line": content(text="A" * 150_000),
        "controls": content(text="a\x00b\x1b[2Jc \u202edetrevni\u202c \U0001f600 \ud800 end"),
        # More digits than Python reads as a number: once an error on every delivery of the mail.
        "endless-number": content(text=None, html=f"<p>Hi &#{'1' * 4_301}; there</p>"),
    }
    reader.by_id = cases
    # The name a stranger gives themselves, in a header's form.
    names = [
        '"Evil <script>alert(1)</script>"',
        '"Evil\r\nBcc: victim@example.org"',
        "Evil\r\nBcc: victim@example.org\r\n\r\n",
        '"' + "A" * 5_000 + '"',
        "\u202eliVE\x00, victim@example.org",
    ]
    for number, email_id in enumerate(cases):  # two tickets: one may not take all four in a day
        response = await deliver(
            db_client,
            event(
                address if number % 2 == 0 else second_address,
                email_id=email_id,
                subject="x\r\nBcc: victim@example.org",
                **{"from": f"{names[number]} <attacker.zq878@example.org>"},
            ),
        )
        assert response.status_code == 200, response.text

    messages = [*await inbound_of(db_session, ticket_id), *await inbound_of(db_session, second_id)]
    bodies = {message.provider_email_id: message for message in messages}
    assert bodies["text-markup"].body == markup  # text stays text: the panel never renders it
    assert bodies["html-only"].body == "Hello click"
    assert (bodies["giant-line"].body, bodies["giant-line"].truncated) == ("A" * 10_000, True)
    assert bodies["controls"].body == "ab[2Jc detrevni \U0001f600  end"
    assert bodies["endless-number"].body == "Hi \ufffd there"
    for message in bodies.values():
        # The address alone, with no name, no line break and no bracket.
        assert message.sender_email == "attacker.zq878@example.org"
        assert message.body is not None
        assert len(message.body) <= 10_000
        assert "\x00" not in message.body
    shown = [await detail(db_client, world, each) for each in (ticket_id, second_id)]
    assert {m["body"] for each in shown for m in each["inbound_messages"]} == {
        message.body for message in bodies.values()
    }
    # The subject and the sender's name are never stored or shown.
    assert "victim@example.org" not in json.dumps(shown)
    assert "Evil" not in json.dumps(shown)


# --- 9. Erasure -------------------------------------------------------------------------------


async def test_erasing_the_ticket_removes_its_inbound_messages_and_its_token(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
) -> None:
    ticket = await user_ticket(db_session, world.customer.id)
    kept = await user_ticket(db_session, world.pro.id)
    ticket_id, kept_id = ticket.id, kept.id
    address = await answered(db_client, world, sender, ticket_id)
    kept_address = await answered(db_client, world, sender, kept_id)
    for _ in range(2):
        assert (await deliver(db_client, event(address))).status_code == 200
    assert (await deliver(db_client, event(kept_address))).status_code == 200
    assert len(await inbound_of(db_session, ticket_id)) == 2

    await erase_messages(db_session, world.customer.id)
    await db_session.commit()

    assert await inbound_of(db_session, ticket_id) == []
    token = await db_session.scalar(
        select(SupportTicket.reply_token).where(SupportTicket.id == ticket_id)
    )
    assert token is None
    # Another person's ticket keeps its answers and its token.
    assert len(await inbound_of(db_session, kept_id)) == 1
    assert (await deliver(db_client, event(kept_address))).status_code == 200
    assert len(await inbound_of(db_session, kept_id)) == 2
    # Nothing of the answers was ever in the audit log, which is never erased.
    for audit in await audit_of(db_session, ticket_id):
        assert "zq878-answer" not in json.dumps([audit.before, audit.after, audit.reason])
    shown = await detail(db_client, world, ticket_id)
    assert (shown["inbound_messages"], shown["inbound_count"], shown["needs_reply"]) == (
        [],
        0,
        False,
    )


async def test_an_erasure_while_the_provider_is_read_leaves_nothing_of_the_answer(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    reader: FakeReader,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The ticket matched, the content is on its way, and the account is erased meanwhile: the
    write reads the ticket again under its lock and finds no token."""
    ticket = await user_ticket(db_session, world.customer.id)
    ticket_id = ticket.id
    address = await answered(db_client, world, sender, ticket_id)

    async def erased_meanwhile() -> None:
        await erase_messages(db_session, world.customer.id)
        await db_session.commit()

    reader.on_read = erased_meanwhile

    await expect_dropped(db_client, caplog, event(address), Dropped.UNKNOWN_TICKET)

    assert len(reader.asked) == 1
    assert await stored(db_session) == 0
    assert await inbound_audits(db_session) == []
