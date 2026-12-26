"""Email received through Resend (#878): `app.integrations.resend_inbound`, alone: the event's
parsing and the content read, against the shapes Resend documents. No network: the reader runs
on an httpx mock transport."""

import asyncio
import json
import logging
import ssl
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.integrations.resend_inbound import (
    ATTACHMENTS_MAX,
    RECIPIENTS_MAX,
    InvalidPayloadError,
    ReceivedEmailGoneError,
    ReceivedEmailUnavailableError,
    ReceivedEmailUnreadableError,
    ResendReceivedEmailReader,
    parse_event,
)
from tests.conftest import make_settings

EMAIL_ID = "56761188-7520-42d8-8898-ff6fc54ce618"
API_KEY = "re_test_inbound_key_not_real"
SENTINEL = "zq878-content-sentinel"
# The event as https://resend.com/docs/webhooks/emails/received shows it.
EVENT: dict[str, Any] = {
    "type": "email.received",
    "created_at": "2026-12-23T23:41:12.126Z",
    "data": {
        "email_id": EMAIL_ID,
        "created_at": "2026-12-23T23:41:11.894719+00:00",
        "from": "ana.lima@example.com",
        "to": ["help+0123456789abcdef0123456789abcdef@support.example.com"],
        "bcc": [],
        "cc": ["copy@example.com"],
        "received_for": ["forwarded@example.com"],
        "message_id": "<111-222-333@email.example.com>",
        "subject": f"Re: Your account {SENTINEL}",
        "attachments": [
            {
                "id": "2a0c9ce0-3112-4728-976e-47ddcd16a318",
                "filename": "avatar.png",
                "content_type": "image/png",
                "content_disposition": "inline",
                "content_id": "img001",
            }
        ],
    },
}
# The email as https://resend.com/docs/api-reference/emails/retrieve-received-email shows it.
EMAIL: dict[str, Any] = {
    "object": "email",
    "id": EMAIL_ID,
    "to": ["help+0123456789abcdef0123456789abcdef@support.example.com"],
    "from": "ana.lima@example.com",
    "created_at": "2026-12-23T23:41:11.894Z",
    "subject": "Re: Your account",
    "html": f"<p>Hello {SENTINEL}</p>",
    "html_format": "cid",
    "text": f"Hello {SENTINEL}",
    "headers": {
        "From": "Ana Lima <ana.lima@example.com>",
        "return-path": "<ana.lima@example.com>",
        "Auto-Submitted": "no",
        "x-list": ["not", "a", "string"],
    },
    "bcc": [],
    "cc": [],
    "reply_to": [],
    "received_for": [],
    "authentication": None,
    "message_id": "<111-222-333@email.example.com>",
    "raw": None,
    "attachments": [
        {"id": "a", "filename": "a.png", "content_type": "image/png", "size": 4096},
        {"id": "b", "filename": "b.pdf", "content_type": "application/pdf", "size": 10},
    ],
}


def event(**data: object) -> bytes:
    return json.dumps({**EVENT, "data": {**EVENT["data"], **data}}).encode()


# --- The event --------------------------------------------------------------------------------


def test_the_documented_event_is_read() -> None:
    received = parse_event(json.dumps(EVENT).encode())

    assert received is not None
    assert received.email_id == EMAIL_ID
    assert received.sender == "ana.lima@example.com"
    assert received.recipients == (
        "help+0123456789abcdef0123456789abcdef@support.example.com",
        "copy@example.com",
        "forwarded@example.com",
    )
    assert received.received_at == datetime(2026, 12, 23, 23, 41, 11, 894719, tzinfo=UTC)
    assert received.attachment_count == 1
    # Nothing a stranger wrote shows when the event is printed.
    assert "example.com" not in repr(received)


@pytest.mark.parametrize("kind", ["email.sent", "email.bounced", "inbox.email.received", ""])
def test_an_event_of_another_type_is_none(kind: str) -> None:
    assert parse_event(json.dumps({**EVENT, "type": kind}).encode()) is None


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"[]",
        b'"email.received"',
        b"null",
        b"\xff\xfe",
        b'{"data": {}}',
        b'{"type": 7}',
        b'{"type": "email.received"}',
        b'{"type": "email.received", "data": []}',
        b'{"type": "email.received", "data": {}}',
        b"[" * 200_000,
        event(email_id=None),
        event(email_id=7),
        event(email_id=""),
        event(email_id="a/b"),
        event(email_id="../emails"),
        event(email_id="a?x=1"),
        event(email_id="a b"),
        event(email_id="x" * 65),
    ],
    ids=lambda body: f"{len(body)}:{body[:30]!r}",
)
def test_a_signed_body_that_is_not_an_event_is_refused(body: bytes) -> None:
    with pytest.raises(InvalidPayloadError) as refused:
        parse_event(body)
    assert refused.value.args == ()


def test_what_the_event_lacks_is_read_as_missing_not_refused() -> None:
    received = parse_event(
        event(**{"from": None, "to": "not-a-list", "cc": [1, None, "a@b.co"]}, created_at="x")
    )
    assert received is not None
    assert (received.sender, received.received_at) == (None, None)
    assert received.recipients == ("a@b.co", "forwarded@example.com")

    bare = parse_event(json.dumps({"type": "email.received", "data": {"email_id": "e1"}}).encode())
    assert bare is not None
    assert (bare.sender, bare.recipients, bare.attachment_count) == (None, (), 0)


def test_a_sender_is_taken_whole_whatever_its_name_holds() -> None:
    sender = '"' + "A" * 5_000 + '\r\nBcc: x@y.z" <a@b.co>'
    received = parse_event(event(**{"from": sender}))
    assert received is not None
    assert received.sender == sender


@pytest.mark.parametrize("sender", [None, 7, ["a@b.co"], {"email": "a@b.co"}])
def test_a_sender_that_is_not_a_string_is_no_sender(sender: object) -> None:
    received = parse_event(event(**{"from": sender}))
    assert received is not None
    assert received.sender is None


def test_the_recipients_and_the_attachments_are_counted_up_to_a_bound() -> None:
    received = parse_event(
        event(to=[f"a{n}@b.co" for n in range(500)], attachments=[{}] * 5_000, created_at=None)
    )
    assert received is not None
    assert len(received.recipients) == RECIPIENTS_MAX
    assert received.attachment_count == ATTACHMENTS_MAX


@pytest.mark.parametrize(
    "when",
    [
        "2026-12-23T23:41:11",
        "tomorrow",
        "",
        1766533271,
        "9" * 60,
        # In UTC, before the first day and after the last one that a date can be.
        "0001-01-01T00:00:00+01:00",
        "9999-12-31T23:59:59-01:00",
        "0001-01-01T00:00:00Z",  # a program's "no time"
    ],
)
def test_a_time_without_an_offset_or_that_is_no_time_is_none(when: object) -> None:
    received = parse_event(event(created_at=when))
    assert received is not None
    assert received.received_at is None


# --- The content ------------------------------------------------------------------------------


def reader(handler: Any, *, max_bytes: int = 1_000_000, timeout: float = 5.0) -> Any:
    return ResendReceivedEmailReader(
        api_key=API_KEY,
        timeout_seconds=timeout,
        max_bytes=max_bytes,
        transport=httpx.MockTransport(handler),
    )


def answers(status: int, body: object) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(body, bytes):
            return httpx.Response(status, content=body)
        return httpx.Response(status, json=body)

    return handler


async def test_the_documented_email_is_read_with_the_key_and_no_inlined_images() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=EMAIL)

    content = await reader(handler).read(EMAIL_ID)

    [request] = seen
    assert request.method == "GET"
    assert str(request.url) == f"https://api.resend.com/emails/receiving/{EMAIL_ID}?html_format=cid"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    assert request.headers["user-agent"]  # Resend answers 403 without one
    assert request.headers["accept-encoding"] == "identity"  # the size cap counts what is read
    assert (content.text, content.html) == (f"Hello {SENTINEL}", f"<p>Hello {SENTINEL}</p>")
    # Names in lower case; a value that is not a string is left out.
    assert content.headers == {
        "from": "Ana Lima <ana.lima@example.com>",
        "return-path": "<ana.lima@example.com>",
        "auto-submitted": "no",
    }
    assert content.attachment_count == 2
    assert SENTINEL not in repr(content)
    assert "example.com" not in repr(content)


async def test_an_html_only_email_has_no_text_and_an_email_without_lists_no_count() -> None:
    bare = {"object": "email", "id": EMAIL_ID, "text": None, "html": "<p>x</p>"}
    content = await reader(answers(200, bare)).read(EMAIL_ID)
    assert (content.text, content.html, content.headers) == (None, "<p>x</p>", {})
    assert content.attachment_count is None


async def test_an_email_above_the_quota_is_gone_and_somebody_is_told(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The one answer that says the content will never be given. An ERROR: people's answers are
    lost to the panel until the plan is raised."""
    body = {"statusCode": 403, "name": "email_above_quota", "message": "above quota"}
    with caplog.at_level(logging.INFO), pytest.raises(ReceivedEmailGoneError):
        await reader(answers(403, body)).read(EMAIL_ID)
    [record] = [r for r in caplog.records if r.name == "app.integrations.resend_inbound"]
    assert (record.levelname, record.getMessage()) == ("ERROR", "received_email_gone")


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (401, {"name": "restricted_api_key", "message": "restricted to only send emails"}),
        (401, {"name": "missing_api_key"}),
        (403, {"name": "invalid_permission"}),
        (403, {"name": "restricted_api_key"}),
        (403, b"<html>forbidden</html>"),
        # Its own event announced the email: not there yet, or the key is of another account.
        (404, {"statusCode": 404, "name": "not_found", "message": "Email not found"}),
        (429, {"name": "rate_limit_exceeded"}),
        (500, {"name": "internal_server_error"}),
        (503, b""),
        pytest.param(500, b'{"name":' * 60_000, id="nested_too_deep_to_be_read"),
        (204, b""),
        (302, b""),
    ],
)
async def test_an_email_that_cannot_be_read_now_is_unavailable(status: int, body: object) -> None:
    with pytest.raises(ReceivedEmailUnavailableError):
        await reader(answers(status, body)).read(EMAIL_ID)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(
    "target",
    [
        f"https://api.resend.com/emails/receiving/{EMAIL_ID}/",
        "https://elsewhere.example/emails",
        "http://169.254.169.254/latest/meta-data/",
    ],
    ids=["same_host", "another_host", "an_internal_address"],
)
async def test_a_redirect_is_never_followed(status: int, target: str) -> None:
    """The request carries a key that can do anything in the provider's account, and what the
    other place answers would be stored as the person's words."""
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if len(asked) == 1:
            return httpx.Response(status, headers={"location": target})
        return httpx.Response(200, json=EMAIL)

    with pytest.raises(ReceivedEmailUnavailableError):
        await reader(handler).read(EMAIL_ID)

    assert len(asked) == 1


async def test_a_provider_that_is_not_reached_or_too_slow_is_unavailable() -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(ReceivedEmailUnavailableError):
        await reader(refused).read(EMAIL_ID)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200, json=EMAIL)

    started = asyncio.get_running_loop().time()
    with pytest.raises(ReceivedEmailUnavailableError):
        await reader(slow, timeout=0.05).read(EMAIL_ID)
    assert asyncio.get_running_loop().time() - started < 5


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'"x"',
        b'{"text": 7}',
        b'{"text": "ok", "html": ["x"]}',
        b"[" * 100_000,
    ],
    ids=lambda body: f"{len(body)}:{body[:20]!r}",
)
async def test_an_answer_that_is_not_the_documented_email_is_unreadable(body: bytes) -> None:
    with pytest.raises(ReceivedEmailUnreadableError):
        await reader(answers(200, body)).read(EMAIL_ID)


async def test_an_email_larger_than_the_cap_is_unreadable_and_not_read_whole() -> None:
    sent = 0

    async def chunks() -> Any:
        nonlocal sent
        for _ in range(1_000):
            sent += 1
            yield b"x" * 1_000

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=chunks())

    with pytest.raises(ReceivedEmailUnreadableError):
        await reader(handler, max_bytes=10_000).read(EMAIL_ID)
    assert sent < 100  # stopped soon after the cap, not at the end

    exact = json.dumps({"text": "ok"}).encode()
    content = await reader(answers(200, exact), max_bytes=len(exact)).read(EMAIL_ID)
    assert content.text == "ok"
    with pytest.raises(ReceivedEmailUnreadableError):
        await reader(answers(200, exact), max_bytes=len(exact) - 1).read(EMAIL_ID)


@pytest.mark.parametrize("email_id", ["a/b", "../x", "", "a?b", "x" * 65, "a b"])
async def test_an_id_that_is_not_one_never_reaches_the_url(email_id: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("the provider must not be asked")

    with pytest.raises(ReceivedEmailGoneError):
        await reader(handler).read(email_id)


async def test_nothing_of_an_answer_or_the_key_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    echo = {"name": "validation_error", "message": f"bad {SENTINEL} ana.lima@example.com"}
    raised: list[Exception] = []
    for status, body in (
        (200, EMAIL),
        (422, echo),
        (404, echo),
        (403, echo | {"name": "email_above_quota"}),
        (200, b"not json zq878"),
    ):
        try:
            await reader(answers(status, body)).read(EMAIL_ID)
        except (
            ReceivedEmailGoneError,
            ReceivedEmailUnavailableError,
            ReceivedEmailUnreadableError,
        ) as error:
            raised.append(error)
    assert [type(error) for error in raised] == [
        ReceivedEmailUnavailableError,
        ReceivedEmailUnavailableError,
        ReceivedEmailGoneError,
        ReceivedEmailUnreadableError,
    ]
    assert all(error.args == () for error in raised)
    logs = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    for leak in (SENTINEL, "ana.lima", API_KEY, "zq878", "Bearer"):
        assert leak not in logs
    # An unlisted error name is never logged; a listed one is.
    assert "validation_error" in logs


async def test_every_read_of_the_apps_reader_uses_one_tls_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A client that is given none builds its own, which stops the event loop for as long as the
    CA bundle takes to parse: with a few mails at once, long enough for other work to time out."""
    contexts: list[object] = []
    client = httpx.AsyncClient

    def recorded(**arguments: Any) -> httpx.AsyncClient:
        contexts.append(arguments["verify"])
        return client(**arguments | {"transport": httpx.MockTransport(answers(200, EMAIL))})

    monkeypatch.setattr(httpx, "AsyncClient", recorded)
    app_reader = ResendReceivedEmailReader.from_settings(
        make_settings(support_inbound_api_key=API_KEY)
    )

    for _ in range(2):
        await app_reader.read(EMAIL_ID)

    assert isinstance(contexts[0], ssl.SSLContext)
    assert contexts[0] is contexts[1]
    # It still checks who answers.
    assert contexts[0].verify_mode is ssl.CERT_REQUIRED
    assert contexts[0].check_hostname
