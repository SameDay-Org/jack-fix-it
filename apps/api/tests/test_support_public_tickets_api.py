"""The public support form (#643): POST /v1/support/public-tickets, no sign-in. A visitor's ticket
has no user and keeps a contact; staff read it in the ticket's detail; a confirmation goes to
the email; a filled honeypot writes nothing; per-address and per-email limits that fail closed,
and an hourly and a daily cap on confirmation emails across all visitors (#714, #753)."""

import asyncio
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.email import EmailUnavailableError, get_email_sender
from app.modules.support.email_copy import TICKET_RECEIVED_COPY
from app.modules.support.models import SupportTicket, TicketRole, TicketStatus, TicketTopic
from app.observability import JsonFormatter
from app.rate_limit import RateLimitResult, get_rate_limiter
from tests.conftest import TEST_WEB_SERVICE_SETTINGS, make_settings
from tests.job_world import JobWorld, build_world
from tests.test_support_tickets_api import ITEM_KEYS, RATE_LIMITED, VALIDATION_ERROR

PATH: Final = "/v1/support/public-tickets"
STAFF: Final = "/v1/admin/support/tickets"
KEY: Final = str(TEST_WEB_SERVICE_SETTINGS["web_service_key"])
# Not the defaults (5 per 3600 s), so the tests prove the values come from settings.
LIMIT: Final = 2
WINDOW_SECONDS: Final = 900
NAME: Final = "Ana Lima-zqxj"
EMAIL: Final = "ana.lima.643@example.com"
SENTINEL: Final = "zqxj-public-ticket-sentinel"
MESSAGE: Final = f"I cannot sign in to my account {SENTINEL}. Call me at 305-555-0142."
LEAKS: Final = (NAME, EMAIL, SENTINEL, "305-555-0142")


@dataclass
class SentEmail:
    to: str
    subject: str
    text: str
    html: str
    key: str | None


@dataclass
class FakeSender:
    sent: list[SentEmail] = field(default_factory=list)
    error: Exception | None = None

    async def send(
        self,
        to: str,
        subject: str,
        text: str,
        html: str,
        *,
        idempotency_key: str | None = None,
        reply_to: str | None = None,
    ) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append(SentEmail(to, subject, text, html, idempotency_key))


@pytest.fixture
def settings() -> Settings:
    return make_settings(
        **TEST_WEB_SERVICE_SETTINGS,
        support_public_ticket_limit=LIMIT,
        support_public_ticket_window_seconds=WINDOW_SECONDS,
    )


CAP: Final = 2
DAY_CAP: Final = 3  # above CAP: the hour's cap is the one a test reaches, unless it says the day
UNAVAILABLE: Final = {
    "error": {
        "code": "support_unavailable",
        "message": "The support form is unavailable right now. Try again later.",
    }
}


CAPPED: Final = make_settings(
    **TEST_WEB_SERVICE_SETTINGS,
    support_public_ticket_limit=LIMIT,
    support_public_ticket_window_seconds=WINDOW_SECONDS,
    support_public_confirmation_hourly_cap=CAP,
    support_public_confirmation_daily_cap=DAY_CAP,
    rate_limit_timeout_seconds=0.2,
)
# The day's cap reached first: the hour's is far above it.
DAY_CAPPED: Final = make_settings(
    **TEST_WEB_SERVICE_SETTINGS,
    support_public_ticket_limit=LIMIT,
    support_public_ticket_window_seconds=WINDOW_SECONDS,
    support_public_confirmation_hourly_cap=DAY_CAP + 10,
    support_public_confirmation_daily_cap=DAY_CAP,
    rate_limit_timeout_seconds=0.2,
)


class RecordingLimiter:
    """A counting limiter that remembers every hit: (scope, window) in order."""

    def __init__(self) -> None:
        self.counts: dict[tuple[str, str], int] = {}
        self.windows: list[tuple[str, int]] = []

    def count(self, scope: str) -> int:
        return len([w for w in self.windows if w[0] == scope])

    async def hit(
        self, scope: str, identifier: str, *, limit: int, window_seconds: int
    ) -> RateLimitResult:
        self.windows.append((scope, window_seconds))
        seen = self.counts.get((scope, identifier), 0) + 1
        self.counts[(scope, identifier)] = seen
        return RateLimitResult(allowed=seen <= limit, retry_after_seconds=1)


class BrokenLimiter:
    """Redis as an outage leaves it: every count raises, or hangs past the timeout. `only`
    breaks one scope and counts the others as allowed."""

    def __init__(self, *, hang: bool = False, only: str | None = None) -> None:
        self.hang = hang
        self.only = only

    async def hit(
        self, scope: str, identifier: str, *, limit: int, window_seconds: int
    ) -> RateLimitResult:
        if self.only is not None and scope != self.only:
            return RateLimitResult(allowed=True, retry_after_seconds=1)
        if self.hang:
            await asyncio.sleep(30)
        raise RedisConnectionError("Error connecting to redis:6379")


@pytest.fixture
def sender(app: FastAPI) -> Iterator[FakeSender]:
    fake = FakeSender()
    app.dependency_overrides[get_email_sender] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_email_sender, None)


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_world(db_session)


def body(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "name": NAME,
        "email": EMAIL,
        "topic": "account",
        "message": MESSAGE,
        "locale": "en",
    }
    values.update(overrides)
    return {key: value for key, value in values.items() if value is not ...}


def visitor(ip: str) -> dict[str, str]:
    """As the web's server calls: its key, and the visitor's address it forwards."""
    return {"x-jfi-web-key": KEY, "x-jfi-client-ip": ip}


async def tickets(session: AsyncSession) -> list[SupportTicket]:
    statement = select(SupportTicket).execution_options(populate_existing=True)
    return list((await session.scalars(statement)).all())


def logged(caplog: pytest.LogCaptureFixture) -> str:
    formatter = JsonFormatter()
    return "\n".join(formatter.format(record) for record in caplog.records)


async def test_a_visitor_writes_a_ticket_the_team_reads_with_the_contact(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    response = await db_client.post(
        PATH,
        json=body(name=f"  {NAME} ", email=f" {EMAIL.upper()} ", message=f"\n{MESSAGE}  "),
    )

    assert response.status_code == 201, response.text
    answer = response.json()
    assert set(answer) == {"id", "status", "created_at"}
    assert answer["status"] == "open"
    assert all(leak.lower() not in response.text.lower() for leak in LEAKS)
    [ticket] = await tickets(db_session)
    assert str(ticket.id) == answer["id"]
    assert (ticket.user_id, ticket.role, ticket.topic) == (
        None,
        TicketRole.VISITOR,
        TicketTopic.ACCOUNT,
    )
    # Trimmed, the email lowercased; the message as typed otherwise.
    assert (ticket.contact_name, ticket.contact_email, ticket.message) == (NAME, EMAIL, MESSAGE)
    assert (ticket.status, ticket.job_id, ticket.app_version, ticket.platform) == (
        TicketStatus.OPEN,
        None,
        None,
        None,
    )
    assert all(leak.lower() not in logged(caplog).lower() for leak in LEAKS)

    detail = await db_client.get(f"{STAFF}/{ticket.id}", headers=world.agent.headers)
    listed = await db_client.get(STAFF, headers=world.agent.headers)

    assert detail.status_code == 200, detail.text
    read = detail.json()
    assert (read["user_id"], read["user_first_name"], read["user_deleted"], read["role"]) == (
        None,
        None,
        False,
        "visitor",
    )
    assert (read["contact_name"], read["contact_email"], read["message"]) == (NAME, EMAIL, MESSAGE)
    assert listed.status_code == 200, listed.text
    [item] = listed.json()["items"]
    # The list carries neither the message nor the contact (#274, #643): the detail does.
    assert set(item) == ITEM_KEYS
    assert (item["id"], item["user_id"], item["role"]) == (answer["id"], None, "visitor")
    assert all(leak.lower() not in listed.text.lower() for leak in LEAKS)


@pytest.mark.parametrize("locale", ["en", "es"])
async def test_the_confirmation_goes_to_the_email_in_the_forms_language(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender, locale: str
) -> None:
    response = await db_client.post(PATH, json=body(locale=locale))

    assert response.status_code == 201, response.text
    [email] = sender.sent
    assert (email.to, email.subject) == (EMAIL, TICKET_RECEIVED_COPY[locale].subject)
    assert TICKET_RECEIVED_COPY[locale].received in email.text
    # One email per ticket, whatever the provider is asked again.
    assert email.key == f"support-ticket-received:{response.json()['id']}"
    # Fixed words only: nothing the visitor typed goes to an address anyone can type.
    for part in (email.subject, email.text, email.html):
        assert all(leak not in part for leak in (NAME, SENTINEL, "305-555-0142"))


async def test_a_failed_confirmation_is_logged_and_the_ticket_stands(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sender.error = EmailUnavailableError()
    caplog.set_level(logging.INFO)

    response = await db_client.post(PATH, json=body())

    assert response.status_code == 201, response.text
    [ticket] = await tickets(db_session)
    assert str(ticket.id) == response.json()["id"]
    unavailable = "support_ticket_confirmation_unavailable"
    [failure] = [record for record in caplog.records if record.message == unavailable]
    assert failure.levelno == logging.ERROR
    assert getattr(failure, "ticket_id", None) == str(ticket.id)
    assert all(leak.lower() not in logged(caplog).lower() for leak in LEAKS)


async def test_a_filled_honeypot_answers_as_usual_and_writes_and_sends_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)

    response = await db_client.post(PATH, json=body(website="https://spam.example"))

    assert response.status_code == 201, response.text
    answer = response.json()
    assert set(answer) == {"id", "status", "created_at"}
    assert answer["status"] == "open"
    assert await tickets(db_session) == []
    assert sender.sent == []
    assert "support_public_ticket_honeypot" in caplog.messages


async def test_the_limit_counts_each_visitor_address(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """LIMIT per address, whatever the email: the address the web's server forwards behind
    its key, so two visitors behind it never share one count."""
    sent = [
        await db_client.post(PATH, json=body(email=f"v{n}@example.com"), headers=visitor(ip))
        for n, ip in enumerate(["203.0.113.5"] * (LIMIT + 1) + ["203.0.113.6"])
    ]

    assert [r.status_code for r in sent] == [201] * LIMIT + [429, 201]
    assert sent[LIMIT].json() == RATE_LIMITED
    assert 0 < int(sent[LIMIT].headers["retry-after"]) <= WINDOW_SECONDS
    assert len(await tickets(db_session)) == LIMIT + 1


async def test_the_limit_counts_each_email_however_it_is_typed(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """LIMIT per email, from any address: a stranger cannot flood one inbox with
    confirmations. The email is counted as stored, trimmed and lowercased."""
    typed = [EMAIL, f" {EMAIL.upper()}", EMAIL.title(), "other.643@example.com"]
    sent = [
        await db_client.post(PATH, json=body(email=email), headers=visitor(f"203.0.113.{n}"))
        for n, email in enumerate(typed, start=10)
    ]

    assert [r.status_code for r in sent] == [201] * LIMIT + [429, 201]
    assert sent[LIMIT].json() == RATE_LIMITED
    assert [email.to for email in sender.sent] == [EMAIL] * LIMIT + ["other.643@example.com"]


@pytest.mark.parametrize(
    "change",
    [
        {"email": "not-an-email"},
        {"email": ""},
        {"email": "a" * 243 + "@example.com"},  # 255 characters
        {
            "email": "\u00fcser@example.com"
        },  # SMTPUTF8 local part (#829): the provider may refuse it
        {"email": "j\u0430ck@example.com"},  # a Cyrillic "a": a look-alike, not plain ASCII
        {"email": ...},
        {"message": ""},
        {"message": " \n\t "},
        {"message": "x" * 2001},
        {"message": "nul \x00 byte"},
        {"message": ...},
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 81},
        {"name": ...},
        {"topic": "billing"},
        {"topic": ...},
        {"locale": "pt"},
        {"website": "x" * 201},
        {"user_id": "00000000-0000-0000-0000-000000000000"},
        {"job_id": "00000000-0000-0000-0000-000000000000"},
    ],
    ids=lambda change: "+".join(f"{k}={str(v)[:12]!r}" for k, v in change.items()),
)
async def test_a_bad_body_is_refused_and_writes_and_sends_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    change: dict[str, Any],
) -> None:
    response = await db_client.post(PATH, json=body(**change))

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
    assert await tickets(db_session) == []
    assert sender.sent == []


async def test_a_bearer_token_changes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, sender: FakeSender
) -> None:
    """The form is for anyone: a signed-in caller writes a visitor's ticket all the same,
    never one on their account (the app's own route does that)."""
    response = await db_client.post(PATH, json=body(), headers=world.customer.headers)

    assert response.status_code == 201, response.text
    [ticket] = await tickets(db_session)
    assert (ticket.user_id, ticket.role, ticket.contact_email) == (None, TicketRole.VISITOR, EMAIL)


# #714: the limits fail closed, and the confirmations have an overall hourly cap.


@pytest.mark.parametrize("limiter", [BrokenLimiter(), BrokenLimiter(hang=True)])
@pytest.mark.parametrize("settings", [CAPPED])
async def test_with_redis_down_or_slow_the_form_refuses_and_stores_and_sends_nothing(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    limiter: BrokenLimiter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    caplog.set_level(logging.INFO)

    responses = [
        await db_client.post(
            PATH, json=body(email=f"v{n}@example.com"), headers=visitor("203.0.113.9")
        )
        for n in range(LIMIT + 3)
    ]

    assert [r.status_code for r in responses] == [503] * (LIMIT + 3)
    assert all(r.json() == UNAVAILABLE for r in responses)
    assert await tickets(db_session) == []
    assert sender.sent == []
    [first, *_] = [r for r in caplog.records if r.message == "rate_limit_unavailable"]
    assert first.levelno == logging.ERROR
    assert all(leak.lower() not in logged(caplog).lower() for leak in LEAKS)


@pytest.mark.parametrize("settings", [CAPPED])
async def test_the_refusal_is_the_same_whichever_limit_cannot_be_counted(
    app: FastAPI, db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """The address count answers, the email count is the one that breaks: still a 503 with the
    one body, and nothing stored."""
    app.dependency_overrides[get_rate_limiter] = lambda: BrokenLimiter(
        only="support_public_ticket_email"
    )

    response = await db_client.post(PATH, json=body(), headers=visitor("203.0.113.9"))

    assert (response.status_code, response.json()) == (503, UNAVAILABLE)
    assert await tickets(db_session) == []
    assert sender.sent == []


@pytest.mark.parametrize("settings", [CAPPED])
async def test_past_the_hourly_cap_the_ticket_is_stored_and_no_confirmation_is_sent(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """CAP confirmations per hour across every visitor (other addresses and emails each time,
    so no per-visitor limit is involved); past it, the ticket is still stored and the visitor
    still gets the 201."""
    caplog.set_level(logging.INFO)
    emails = [f"v{n}.714@example.com" for n in range(CAP + 2)]

    responses = [
        await db_client.post(PATH, json=body(email=email), headers=visitor(f"203.0.113.{n}"))
        for n, email in enumerate(emails, start=20)
    ]

    assert [r.status_code for r in responses] == [201] * (CAP + 2)
    assert len(await tickets(db_session)) == CAP + 2
    assert [sent.to for sent in sender.sent] == emails[:CAP]
    reached = [r for r in caplog.records if r.message == "support_confirmation_cap_reached"]
    assert [r.levelno for r in reached] == [logging.WARNING] * 2
    assert all(leak.lower() not in logged(caplog).lower() for leak in (*LEAKS, *emails))
    assert {getattr(r, "ticket_id", None) for r in reached} == {
        response.json()["id"] for response in responses[CAP:]
    }
    assert {getattr(r, "window", None) for r in reached} == {"hour"}


@pytest.mark.parametrize("settings", [DAY_CAPPED])
async def test_past_the_daily_cap_the_ticket_is_stored_and_no_confirmation_is_sent(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The day's cap is reached while the hour's is not (#753): the ticket stands, the visitor
    gets the 201, no email goes, and the warning names the window and carries no address."""
    caplog.set_level(logging.INFO)
    emails = [f"d{n}.753@example.com" for n in range(DAY_CAP + 2)]

    responses = [
        await db_client.post(PATH, json=body(email=email), headers=visitor(f"203.0.113.{n}"))
        for n, email in enumerate(emails, start=120)
    ]

    assert [r.status_code for r in responses] == [201] * (DAY_CAP + 2)
    assert len(await tickets(db_session)) == DAY_CAP + 2
    assert [sent.to for sent in sender.sent] == emails[:DAY_CAP]
    reached = [r for r in caplog.records if r.message == "support_confirmation_cap_reached"]
    assert [getattr(r, "window", None) for r in reached] == ["day"] * 2
    assert {getattr(r, "ticket_id", None) for r in reached} == {
        response.json()["id"] for response in responses[DAY_CAP:]
    }
    assert all(leak.lower() not in logged(caplog).lower() for leak in (*LEAKS, *emails))


@pytest.mark.parametrize("settings", [CAPPED])
async def test_the_day_counts_only_the_emails_the_hour_let_through(
    app: FastAPI, db_client: httpx.AsyncClient, sender: FakeSender
) -> None:
    """Once the hour refuses, the day's counter is not touched: refused attempts must not use
    up the day for the legitimate visitors of the next hour."""
    limiter = RecordingLimiter()
    app.dependency_overrides[get_rate_limiter] = lambda: limiter

    for n in range(CAP + 3):
        await db_client.post(
            PATH, json=body(email=f"h{n}.753@example.com"), headers=visitor(f"203.0.114.{n}")
        )

    assert limiter.count("support_public_confirmation") == CAP + 3
    assert limiter.count("support_public_confirmation_day") == CAP
    assert len(sender.sent) == CAP


@pytest.mark.parametrize("settings", [CAPPED])
async def test_below_both_caps_one_slot_of_each_is_spent_per_confirmation(
    app: FastAPI, db_client: httpx.AsyncClient, sender: FakeSender
) -> None:
    limiter = RecordingLimiter()
    app.dependency_overrides[get_rate_limiter] = lambda: limiter

    response = await db_client.post(PATH, json=body(), headers=visitor("203.0.113.41"))

    assert response.status_code == 201
    assert [sent.to for sent in sender.sent] == [EMAIL]
    assert limiter.count("support_public_confirmation") == 1
    assert limiter.count("support_public_confirmation_day") == 1
    windows = {
        scope: window
        for scope, window in limiter.windows
        if scope.startswith("support_public_confirmation")
    }
    assert windows == {
        "support_public_confirmation": 3_600,
        "support_public_confirmation_day": 86_400,
    }


@pytest.mark.parametrize("settings", [CAPPED])
async def test_when_the_daily_cap_cannot_be_counted_no_email_goes(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only the day's count breaks (the hour's and the visitor limits answer): fails closed for
    the email, the ticket is stored."""
    app.dependency_overrides[get_rate_limiter] = lambda: BrokenLimiter(
        only="support_public_confirmation_day"
    )
    caplog.set_level(logging.INFO)

    response = await db_client.post(PATH, json=body(), headers=visitor("203.0.113.61"))

    assert response.status_code == 201
    assert len(await tickets(db_session)) == 1
    assert sender.sent == []
    [reached] = [r for r in caplog.records if r.message == "support_confirmation_cap_reached"]
    assert getattr(reached, "window", None) == "day"


@pytest.mark.parametrize("settings", [CAPPED])
async def test_below_the_hourly_cap_every_confirmation_goes(
    db_client: httpx.AsyncClient, sender: FakeSender
) -> None:
    response = await db_client.post(PATH, json=body(), headers=visitor("203.0.113.40"))

    assert response.status_code == 201
    assert [sent.to for sent in sender.sent] == [EMAIL]


@pytest.mark.parametrize("settings", [CAPPED])
async def test_a_filled_honeypot_takes_no_slot_of_either_cap(
    app: FastAPI, db_client: httpx.AsyncClient, sender: FakeSender
) -> None:
    default_limiter = app.dependency_overrides[get_rate_limiter]
    limiter = RecordingLimiter()
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    for n in range(CAP + 1):
        await db_client.post(
            PATH,
            json=body(website="https://spam.example", email=f"bot{n}@example.com"),
            headers=visitor(f"203.0.113.{n + 50}"),
        )
    assert limiter.count("support_public_confirmation") == 0
    assert limiter.count("support_public_confirmation_day") == 0
    app.dependency_overrides[get_rate_limiter] = default_limiter

    response = await db_client.post(PATH, json=body(), headers=visitor("203.0.113.99"))

    assert response.status_code == 201
    assert [sent.to for sent in sender.sent] == [EMAIL]


@pytest.mark.parametrize("settings", [CAPPED])
async def test_when_the_cap_cannot_be_counted_the_ticket_is_stored_and_no_email_goes(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
) -> None:
    """Only the cap's own count breaks (the visitor limits answer): fails closed for the
    email, which is what costs; the ticket is never lost."""
    app.dependency_overrides[get_rate_limiter] = lambda: BrokenLimiter(
        only="support_public_confirmation"
    )

    response = await db_client.post(PATH, json=body(), headers=visitor("203.0.113.60"))

    assert response.status_code == 201
    assert len(await tickets(db_session)) == 1
    assert sender.sent == []


async def test_an_ascii_address_with_a_non_ascii_domain_is_still_accepted(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """#829 is about the part before the @, the one the reply path cannot send to."""
    response = await db_client.post(PATH, json=body(email="ana.643@exa\u00e9mple.com"))

    assert response.status_code == 201, response.text
    assert len(await tickets(db_session)) == 1
