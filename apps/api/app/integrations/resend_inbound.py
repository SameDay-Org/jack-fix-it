"""Email received through Resend (#878): the one place the support inbound path touches the
provider. Each part is typed at the edge:

- The webhook's signature is Svix's, checked on the raw body by `app.svix_signature`.
- `parse_event`: the `email.received` event (https://resend.com/docs/webhooks/emails/received).
  It carries metadata only ("Webhooks do not include the email body, headers, or attachments,
  only their metadata"): the provider's email id, the sender's address, the recipients and the
  attachments' descriptions.
- `ResendReceivedEmailReader`: the content, read with the API key from
  `GET /emails/receiving/{id}` (https://resend.com/docs/api-reference/emails/retrieve-received-email):
  `text` (null for an HTML-only mail), `html`, `headers` (an object, lower-case names) and
  `attachments`. `html_format=cid` keeps images as references instead of inlining them.

Nothing here logs or keeps a body, a subject, an address, a header value or a signature: the
errors carry nothing, and a log line has the status and a documented error name at most.
"""

import asyncio
import json
import logging
import re
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final, Protocol

import httpx
from starlette.requests import Request

from app.config import Settings
from app.integrations.email import provider_error_name

logger = logging.getLogger(__name__)

RECEIVED_EMAIL_URL: Final = "https://api.resend.com/emails/receiving/{email_id}"
EMAIL_RECEIVED: Final = "email.received"
# The provider's id of a received email, as it goes into the content URL's path: a UUID today.
_EMAIL_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
# The addresses of an event that are looked at, and the attachments counted, at most.
RECIPIENTS_MAX: Final = 100
ATTACHMENTS_MAX: Final = 999
# The longest sender taken from an event: an address is 254 characters at most (RFC 5321).
SENDER_MAX_LENGTH: Final = 320
_RECIPIENT_FIELDS: Final = ("to", "cc", "bcc", "received_for")


class InvalidPayloadError(Exception):
    """The body is signed but is not an event: not a JSON object with a string `type`, or an
    `email.received` without a usable `data.email_id`."""


@dataclass(frozen=True)
class ReceivedEvent:
    """An `email.received` event, as far as the api uses it. Every string is the provider's own
    and UNVERIFIED as to who wrote the mail: `sender` is the address the mail claims."""

    email_id: str
    sender: str | None = field(repr=False)
    # `to`, `cc`, `bcc` and `received_for` together, as sent.
    recipients: tuple[str, ...] = field(repr=False)
    received_at: datetime | None
    attachment_count: int


def parse_event(body: bytes) -> ReceivedEvent | None:
    """The event in a verified body; None for an event of another type (the endpoint may be
    subscribed to more than `email.received`). InvalidPayloadError when it is not an event."""
    try:
        event = json.loads(body)
    except (ValueError, RecursionError):  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        raise InvalidPayloadError from None
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise InvalidPayloadError
    if event["type"] != EMAIL_RECEIVED:
        return None
    data = event.get("data")
    if not isinstance(data, dict):
        raise InvalidPayloadError
    email_id = data.get("email_id")
    if not isinstance(email_id, str) or not _EMAIL_ID.fullmatch(email_id):
        raise InvalidPayloadError
    sender = data.get("from")
    recipients: list[str] = []
    for name in _RECIPIENT_FIELDS:
        value = data.get(name)
        if isinstance(value, list):
            recipients.extend(item for item in value if isinstance(item, str))
    attachments = data.get("attachments")
    return ReceivedEvent(
        email_id=email_id,
        sender=sender if isinstance(sender, str) and 0 < len(sender) <= SENDER_MAX_LENGTH else None,
        recipients=tuple(recipients[:RECIPIENTS_MAX]),
        received_at=_instant(data.get("created_at")),
        attachment_count=_count(attachments),
    )


def _instant(value: object) -> datetime | None:
    """An ISO 8601 instant with its offset, in UTC; None for anything else, for one that UTC
    takes out of the calendar, and for the year 1 (a program's "no time")."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None:
            return None
        instant = instant.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    return instant if instant.year > 1 else None


def _count(attachments: object) -> int:
    return min(len(attachments), ATTACHMENTS_MAX) if isinstance(attachments, list) else 0


@dataclass(frozen=True)
class ReceivedContent:
    """What the provider holds of a received email, as far as the api reads it: untrusted text."""

    text: str | None = field(repr=False)
    html: str | None = field(repr=False)
    # Header names in lower case, each with its value as sent.
    headers: Mapping[str, str] = field(repr=False)
    # None when the answer does not list the attachments: the event's count stands.
    attachment_count: int | None


class ReceivedEmailUnavailableError(Exception):
    """The content could not be read NOW: the provider was not reached, timed out, failed (5xx),
    limited the rate (429), refused the API key (401, 403) or does not know the email that its
    own event announced (404: not there yet, or the key is of another account). A later try may
    read it."""


class ReceivedEmailGoneError(Exception):
    """The provider will never give this content: the email arrived above the plan's quota (403
    `email_above_quota`)."""


class ReceivedEmailUnreadableError(Exception):
    """The provider answered 200 with something that is not the documented email, or with more
    than the size the api reads."""


class ReceivedEmailReader(Protocol):
    async def read(self, email_id: str) -> ReceivedContent:
        """The content of one received email, by the provider's id. Raises one of the three
        errors above; never returns a partial read."""
        ...


class ResendReceivedEmailReader:
    def __init__(
        self,
        *,
        api_key: str,
        timeout_seconds: float,
        max_bytes: int,
        tls: ssl.SSLContext | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # Uncompressed, so that the size cap counts what is read: a mail of one repeated letter
        # shrinks a thousandfold, and one small compressed piece would unpack far past the cap.
        self._headers = {"Authorization": f"Bearer {api_key}", "Accept-Encoding": "identity"}
        self._timeout = timeout_seconds
        self._max_bytes = max_bytes
        self._tls = tls
        self._transport = transport

    @classmethod
    def from_settings(cls, settings: Settings) -> "ResendReceivedEmailReader":
        if settings.support_inbound_api_key is None:
            raise RuntimeError("SUPPORT_INBOUND_API_KEY is not set; received email is unreadable")
        return cls(
            api_key=settings.support_inbound_api_key.get_secret_value(),
            timeout_seconds=settings.support_inbound_fetch_timeout_seconds,
            max_bytes=settings.support_inbound_content_max_bytes,
            # One for every read: a client that builds its own parses the CA bundle, which holds
            # the event loop, and mails arrive together (a few at once made the read budget's
            # count time out).
            tls=httpx.create_ssl_context(),
        )

    async def read(self, email_id: str) -> ReceivedContent:
        if not _EMAIL_ID.fullmatch(email_id):  # it goes into the URL's path
            raise ReceivedEmailGoneError
        url = RECEIVED_EMAIL_URL.format(email_id=email_id)
        try:
            # One deadline for the whole exchange, the body included: httpx's own timeout is per
            # phase, and a slow body could otherwise outlast the webhook that waits for it.
            async with (
                asyncio.timeout(self._timeout),
                httpx.AsyncClient(
                    timeout=self._timeout,
                    transport=self._transport,
                    verify=True if self._tls is None else self._tls,
                ) as client,
                client.stream(
                    "GET", url, headers=self._headers, params={"html_format": "cid"}
                ) as response,
            ):
                raw = await self._body(response)
                status, name = response.status_code, _error_name(response, raw)
        except (httpx.HTTPError, TimeoutError) as error:
            # The exception text may carry the request; log only its type.
            logger.error("received_email_unreachable", extra={"error": type(error).__name__})
            raise ReceivedEmailUnavailableError from None
        if status == httpx.codes.OK:
            if raw is None:
                logger.error("received_email_too_large", extra={"max_bytes": self._max_bytes})
                raise ReceivedEmailUnreadableError
            return _content(raw)
        if status == httpx.codes.FORBIDDEN and name == "email_above_quota":
            # An ERROR: people's answers are lost to the panel for as long as the plan stays too
            # small, and nothing else says so.
            logger.error("received_email_gone", extra={"status_code": status, "error_name": name})
            raise ReceivedEmailGoneError
        logger.error("received_email_refused", extra={"status_code": status, "error_name": name})
        raise ReceivedEmailUnavailableError

    async def _body(self, response: httpx.Response) -> bytes | None:
        """The answer's body, counted as it is read; None past the cap (the rest is not read)."""
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > self._max_bytes:
                return None
        return bytes(body)


def _error_name(response: httpx.Response, raw: bytes | None) -> str | None:
    """The documented error name of an error answer (never an unlisted one, never its text)."""
    if response.is_success or raw is None:
        return None
    try:
        return provider_error_name(httpx.Response(response.status_code, content=raw))
    except RecursionError:  # JSON nested too deep to be read
        return None


def _content(raw: bytes) -> ReceivedContent:
    try:
        email = json.loads(raw)
    except (ValueError, RecursionError):
        logger.error("received_email_unreadable", extra={"why": "not_json"})
        raise ReceivedEmailUnreadableError from None
    if not isinstance(email, dict):
        logger.error("received_email_unreadable", extra={"why": "not_an_object"})
        raise ReceivedEmailUnreadableError
    text, html, headers = email.get("text"), email.get("html"), email.get("headers")
    if (text is not None and not isinstance(text, str)) or (
        html is not None and not isinstance(html, str)
    ):
        logger.error("received_email_unreadable", extra={"why": "body_type"})
        raise ReceivedEmailUnreadableError
    attachments = email.get("attachments")
    return ReceivedContent(
        text=text,
        html=html,
        headers=(
            {
                name.lower(): value
                for name, value in headers.items()
                if isinstance(name, str) and isinstance(value, str)
            }
            if isinstance(headers, dict)
            else {}
        ),
        attachment_count=_count(attachments) if isinstance(attachments, list) else None,
    )


def get_received_email_reader(request: Request) -> ReceivedEmailReader:
    """FastAPI dependency: one reader per app, built on first use (tests override this)."""
    reader: ReceivedEmailReader | None = getattr(request.app.state, "received_email_reader", None)
    if reader is None:
        reader = ResendReceivedEmailReader.from_settings(request.app.state.settings)
        request.app.state.received_email_reader = reader
    return reader
