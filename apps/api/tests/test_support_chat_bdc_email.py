"""The BDC's email for a new live chat request (#737): after a create commits, one
"support-chat-requested" email to BDC_ALERT_EMAIL through the Resend wrapper, with the key
`support-chat-requested:<chat id>`, in BDC_ALERT_LOCALE, in fixed words: never the subject, a name
or a message. No address: no email, and an info log names the chat. A send that fails is logged
with the chat id, and the create still answers 201. A refused create sends nothing."""

import logging
import uuid
from dataclasses import dataclass, field
from typing import Final

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.email_layout import NO_IDENTITY
from app.integrations.email import EmailRefusedError, EmailUnavailableError
from app.modules.support_chat.email_copy import (
    CHAT_REQUESTED,
    CHAT_REQUESTED_COPY,
    chat_requested_email,
)
from app.modules.support_chat.notify import ChatRequestAlert, SupportChatNotifier
from tests.conftest import DroppingQueue, InMemoryChatPresence, make_settings
from tests.job_world import JobWorld
from tests.test_support_chat_api import SUBJECT, TEXT_LEAKS, rows, start, world
from tests.test_support_public_tickets_api import FakeSender

__all__ = ["world"]  # a fixture, used by name

BDC: Final = "bdc-inbox@example.com"
ALERT: Final = {"bdc_alert_email": BDC}


@pytest.fixture
def settings(request: pytest.FixtureRequest) -> Settings:
    """BDC_ALERT_EMAIL set, unless the test gives its own settings."""
    overrides: dict[str, object] = getattr(request, "param", ALERT)
    return make_settings(**overrides)


@pytest.fixture
def sender(app: FastAPI) -> FakeSender:
    """The app's email account (get_email_sender keeps it on app.state): recorded."""
    fake = FakeSender()
    app.state.email_sender = fake
    return fake


def records(caplog: pytest.LogCaptureFixture, message: str) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.message == message]


def assert_fixed_words(text: str) -> None:
    for leak in (*TEXT_LEAKS, SUBJECT):
        assert leak not in text


async def test_a_chat_request_emails_the_bdc_once_under_its_key(
    db_client: httpx.AsyncClient,
    world: JobWorld,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        response = await start(db_client, world.pro)

    assert response.status_code == 201, response.text
    chat_id = response.json()["id"]
    assert [(email.to, email.key) for email in sender.sent] == [
        (BDC, f"support-chat-requested:{chat_id}")
    ]
    email, copy = sender.sent[0], CHAT_REQUESTED_COPY["en"]
    assert email.subject == copy.subject
    assert copy.waiting in email.text
    assert copy.accept in email.text
    assert '<html lang="en">' in email.html
    assert_fixed_words(email.subject + email.text + email.html)
    assert [
        record.__dict__["chat_id"] for record in records(caplog, "support_chat_alert_sent")
    ] == [chat_id]
    assert BDC not in caplog.text
    assert_fixed_words(caplog.text)


@pytest.mark.parametrize("settings", [{**ALERT, "bdc_alert_locale": "es"}], indirect=True)
async def test_the_email_speaks_the_bdc_alert_locale(
    db_client: httpx.AsyncClient, world: JobWorld, sender: FakeSender
) -> None:
    response = await start(db_client, world.pro)

    assert response.status_code == 201, response.text
    copy = CHAT_REQUESTED_COPY["es"]
    assert [email.subject for email in sender.sent] == [copy.subject]
    assert copy.waiting in sender.sent[0].text
    assert '<html lang="es">' in sender.sent[0].html


@pytest.mark.parametrize("settings", [{}, {"bdc_alert_email": ""}], indirect=True)
async def test_without_an_address_no_email_goes_and_an_info_log_names_the_chat(
    db_client: httpx.AsyncClient,
    world: JobWorld,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        response = await start(db_client, world.pro)

    assert response.status_code == 201, response.text
    assert sender.sent == []
    found = records(caplog, "support_chat_alert_skipped")
    assert [(r.levelno, r.__dict__["chat_id"], r.__dict__["reason"]) for r in found] == [
        (logging.INFO, response.json()["id"], "no_address")
    ]


@pytest.mark.parametrize(
    ("error", "reason"),
    [(EmailUnavailableError(), "unknown"), (EmailRefusedError(), "refused")],
)
async def test_a_failed_send_is_logged_with_the_chat_id_and_the_create_answers_201(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    reason: str,
) -> None:
    sender.error = error

    with caplog.at_level(logging.INFO):
        response = await start(db_client, world.pro)

    assert response.status_code == 201, response.text
    chat_id = response.json()["id"]
    assert [str(chat.id) for chat in await rows(db_session)] == [chat_id]
    found = records(caplog, "support_chat_alert_unavailable")
    assert [(r.levelno, r.__dict__["chat_id"], r.__dict__["reason"]) for r in found] == [
        (logging.ERROR, chat_id, reason)
    ]
    assert records(caplog, "support_chat_alert_sent") == []
    assert BDC not in caplog.text
    assert_fixed_words(caplog.text)


async def test_an_email_account_the_settings_cannot_build_never_fails_the_create(
    db_client: httpx.AsyncClient, world: JobWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """No RESEND_API_KEY or EMAIL_FROM (a local setup: deployed ones need both to start)."""
    with caplog.at_level(logging.INFO):
        response = await start(db_client, world.pro)

    assert response.status_code == 201, response.text
    found = records(caplog, "support_chat_alert_unavailable")
    assert [(r.__dict__["chat_id"], r.__dict__["reason"]) for r in found] == [
        (response.json()["id"], "email_not_configured")
    ]


async def test_a_refused_create_sends_no_email(
    db_client: httpx.AsyncClient, world: JobWorld, sender: FakeSender
) -> None:
    assert (await start(db_client, world.pro, "   ")).status_code == 422
    assert (await start(db_client, world.customer)).status_code == 403
    first = await start(db_client, world.pro)
    assert first.status_code == 201, first.text
    assert (await start(db_client, world.pro)).status_code == 409  # one active chat at a time

    assert [email.key for email in sender.sent] == [f"{CHAT_REQUESTED}:{first.json()['id']}"]


@dataclass
class AfterCommitSender(FakeSender):
    """Records, at each send, how many commits the request's session had made."""

    commits: list[str] = field(default_factory=list)
    at_send: list[int] = field(default_factory=list)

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
        self.at_send.append(len(self.commits))
        await super().send(to, subject, text, html, idempotency_key=idempotency_key)


async def test_the_email_goes_once_the_chat_is_committed(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sender = AfterCommitSender()
    app.state.email_sender = sender
    commit = AsyncSession.commit

    async def recorded_commit(self: AsyncSession) -> None:
        await commit(self)
        sender.commits.append("commit")

    monkeypatch.setattr(AsyncSession, "commit", recorded_commit)

    response = await start(db_client, world.pro)

    assert response.status_code == 201, response.text
    assert sender.at_send == [1]  # the create's one commit came first


async def test_the_key_names_the_chat_so_a_repeat_sends_once() -> None:
    """Asked twice for one chat, the provider gets the same key both times (Resend keeps it for
    24 hours and sends once); another chat has its own key."""
    sender = FakeSender()
    notifier = SupportChatNotifier(
        InMemoryChatPresence(),
        DroppingQueue(),
        email=lambda: sender,
        alert=ChatRequestAlert(address=BDC, locale="en", sender=NO_IDENTITY),
        enqueue_timeout_seconds=1.0,
    )
    chat, other = uuid.uuid4(), uuid.uuid4()

    await notifier.requested(chat)
    await notifier.requested(chat)
    await notifier.requested(other)

    assert [email.key for email in sender.sent] == [
        f"support-chat-requested:{chat}",
        f"support-chat-requested:{chat}",
        f"support-chat-requested:{other}",
    ]


def test_the_copy_is_fixed_words_in_english_and_spanish() -> None:
    assert set(CHAT_REQUESTED_COPY) == {"en", "es"}
    for locale in CHAT_REQUESTED_COPY:
        content = chat_requested_email(locale, sender=NO_IDENTITY)
        for text in (content.subject, content.text):
            assert "{" not in text
            assert "}" not in text
        assert f'<html lang="{locale}">' in content.html
    unknown = chat_requested_email("pt", sender=NO_IDENTITY)
    assert unknown.subject == CHAT_REQUESTED_COPY["en"].subject


# --- The settings ------------------------------------------------------------------------------


def test_the_alert_settings_and_their_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    assert (make_settings().bdc_alert_email, make_settings().bdc_alert_locale) == (None, "en")
    assert make_settings(bdc_alert_email="").bdc_alert_email is None
    assert make_settings(bdc_alert_locale="es").bdc_alert_locale == "es"
    # The variables' names, as Railway sets them.
    monkeypatch.setenv("BDC_ALERT_EMAIL", BDC)
    monkeypatch.setenv("BDC_ALERT_LOCALE", "es")
    assert (make_settings().bdc_alert_email, make_settings().bdc_alert_locale) == (BDC, "es")


@pytest.mark.parametrize(
    "value",
    [
        "a@example.com, b@example.com",  # a list
        "a@example.com; b@example.com",
        "BDC <a@example.com>",  # a display name
        "a@example.com\r\nBcc: victim@example.com",  # a header injection
        "a@example.com\n",
        " a@example.com",
        "bdc",  # no domain
        "a@localhost",
        "bdc@ex\N{LATIN SMALL LETTER A WITH DIAERESIS}mple.com",  # not ASCII
        "x" * 65 + "@example.com",  # a local part over 64 characters
    ],
)
def test_bdc_alert_email_must_be_exactly_one_plain_address(value: str) -> None:
    with pytest.raises(ValidationError, match="BDC_ALERT_EMAIL must be exactly one plain ASCII"):
        make_settings(bdc_alert_email=value)


@pytest.mark.parametrize("value", ["pt", "EN", ""])
def test_bdc_alert_locale_is_english_or_spanish(value: str) -> None:
    with pytest.raises(ValidationError, match="bdc_alert_locale"):
        make_settings(bdc_alert_locale=value)
