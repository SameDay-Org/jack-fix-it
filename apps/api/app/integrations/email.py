"""Transactional email through Resend (D4.3, #27).

Calls go to the Resend REST API with httpx (async, bearer auth, timeout from settings); no
Resend SDK. Nothing here logs an address, a subject, a body or a Resend response body (error
bodies can echo the request).
"""

import asyncio
import logging
from typing import Final, Protocol

import httpx
from starlette.requests import Request

from app.config import Settings

logger = logging.getLogger(__name__)

RESEND_EMAILS_URL: Final = "https://api.resend.com/emails"


# Every error the Resend API documents (https://resend.com/docs/api-reference/errors and
# .../dashboard/emails/idempotency-keys, read 2026-12-21), by its (status, `name`), and whether it
# PROVES the message of THIS request was not accepted (True: a refusal, for certain) or not
# (False: unknown). The rule: only a documented (status, name) listed True is a refusal. A 409
# idempotency answer says another request holds, or held, the key (it may have been delivered); a
# 5xx, a timeout, a lost connection, an unparseable body and a pair not listed here are unknown.
# A refusal of a RETRY does not undo an earlier unknown submission: the caller decides that.
RESEND_ERRORS: Final[dict[tuple[int, str], bool]] = {
    (400, "invalid_idempotency_key"): True,  # the key is not 1 to 256 characters
    (400, "validation_error"): True,  # a field in the request
    (401, "missing_api_key"): True,
    (401, "restricted_api_key"): True,
    (401, "validation_error"): True,  # the API key is invalid
    (403, "email_above_quota"): False,  # about retrieving an email: not an answer to a send
    (403, "invalid_permission"): True,
    (403, "restricted_api_key"): True,
    (403, "suspended_api_key"): True,
    (403, "validation_error"): True,  # an unverified domain, testing-address rules
    (404, "not_found"): True,
    (405, "method_not_allowed"): True,
    # 409: the key is held, or was used with another payload: the earlier request may have gone
    (409, "concurrent_idempotent_requests"): False,
    (409, "invalid_idempotent_request"): False,
    (409, "forge_not_enabled"): False,  # not a send's answers: never trusted as refusals
    (409, "resource_in_use"): False,
    (409, "resource_locked"): False,
    (422, "forge_unavailable"): False,
    (422, "invalid_attachment"): True,
    (422, "invalid_parameter"): True,
    (422, "missing_required_field"): True,
    (422, "missing_required_parameter"): True,
    (422, "return_path_unavailable"): False,
    # 429: refused before any acceptance, retry later
    (429, "daily_quota_exceeded"): True,
    (429, "daily_search_quota_exceeded"): False,  # not a send's answer
    (429, "monthly_quota_exceeded"): True,
    (429, "rate_limit_exceeded"): True,
    (429, "run_quota_exceeded"): False,  # not a send's answer
    # 500, 503: the provider failed; it may have accepted the message first
    (500, "application_error"): False,
    (500, "internal_server_error"): False,
    (503, "dns_lookup_failed"): False,
    (503, "service_unavailable"): False,
}
_LISTED_NAMES: Final = frozenset(name for _, name in RESEND_ERRORS)


class EmailUnavailableError(Exception):
    """Resend could not be reached, timed out, or did not accept the message. Whether it did NOT
    send is unknown here (a lost answer may follow an accepted message, a 409 says a request
    with the key exists, a 5xx may follow work); EmailRefusedError is the one that is certain."""


class EmailRefusedError(EmailUnavailableError):
    """Resend answered with a documented 4xx error that proves this request's message was not
    accepted (RESEND_ERRORS): nothing was sent by it, for certain."""


def provider_error_name(response: httpx.Response) -> str | None:
    """The documented error name of an error response, None when the body is not JSON with a
    string `name` (or a name this module does not list: an unlisted name is never logged)."""
    try:
        body = response.json()
    except ValueError:
        return None
    name = body.get("name") if isinstance(body, dict) else None
    return name if isinstance(name, str) and name in _LISTED_NAMES else None


def is_certain_refusal(response: httpx.Response) -> bool:
    """Whether the answer proves the message was not accepted: a documented (status, name) that
    RESEND_ERRORS lists as a refusal. Anything else is unknown."""
    name = provider_error_name(response)
    return name is not None and RESEND_ERRORS.get((response.status_code, name), False)


class EmailSender(Protocol):
    @property
    def send_budget_seconds(self) -> float:
        """The most wall-clock time one `send` can take before it gives up, an enforced cap (the
        adapter's total HTTP time, retries included: it makes none). A caller that must know a
        send is over by a deadline reads it from here, never from a constant."""
        ...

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
        """Sends one message. Raises EmailUnavailableError when it was not accepted. With
        `idempotency_key`, the provider sends a message under that key once, however many times
        it is asked (a retry after a lost answer, #62). With `reply_to`, the recipient's answer
        goes to that address instead of the sender's (#775): an address the server chose, never
        one a user typed."""
        ...


# httpx applies `timeout` to each of connect, write, read and pool separately: the worst case of
# an unbounded trickle is more than one `timeout`, so the whole send is capped on top of it.
HTTP_PHASES: Final = 4


class ResendEmailSender:
    def __init__(
        self,
        *,
        api_key: str,
        sender: str,
        timeout_seconds: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._sender = sender
        self._timeout = timeout_seconds
        self._transport = transport

    @property
    def send_budget_seconds(self) -> float:
        """The cap on one `send`: every HTTP phase's timeout in turn. There is no internal retry
        (one request per call), so this is the whole time a call can take; it is enforced."""
        return HTTP_PHASES * self._timeout

    @classmethod
    def from_settings(cls, settings: Settings) -> "ResendEmailSender":
        if settings.resend_api_key is None or settings.email_from is None:
            raise RuntimeError("RESEND_API_KEY and EMAIL_FROM are not set; email is unavailable")
        return cls(
            api_key=settings.resend_api_key.get_secret_value(),
            sender=settings.email_from,
            timeout_seconds=settings.resend_timeout_seconds,
        )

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
        payload = {"from": self._sender, "to": [to], "subject": subject, "text": text, "html": html}
        if reply_to is not None:
            payload["reply_to"] = reply_to
        # Resend keeps a key for 24 hours and answers a repeat without sending again.
        headers = (
            self._headers
            if idempotency_key is None
            else {**self._headers, "Idempotency-Key": idempotency_key}
        )
        try:
            async with (
                asyncio.timeout(self.send_budget_seconds),
                httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client,
            ):
                response = await client.post(RESEND_EMAILS_URL, json=payload, headers=headers)
        except (httpx.HTTPError, TimeoutError) as error:
            # The exception text may carry the request; log only its type.
            logger.error("email_unreachable", extra={"error": type(error).__name__})
            raise EmailUnavailableError from None
        if not response.is_success:
            logger.error(
                "email_rejected",
                extra={
                    "status_code": response.status_code,
                    "error_name": provider_error_name(response),
                },
            )
            if is_certain_refusal(response):
                raise EmailRefusedError
            raise EmailUnavailableError


def get_email_sender(request: Request) -> EmailSender:
    """FastAPI dependency: one sender per app, built on first use (tests override this).

    Missing settings raise: a generic, logged 500, never a crash at import or startup.
    """
    sender: EmailSender | None = getattr(request.app.state, "email_sender", None)
    if sender is None:
        sender = ResendEmailSender.from_settings(request.app.state.settings)
        request.app.state.email_sender = sender
    return sender
