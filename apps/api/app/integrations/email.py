"""Transactional email through Resend (D4.3, #27).

Calls go to the Resend REST API with httpx (async, bearer auth, timeout from settings); no
Resend SDK. Nothing here logs an address, a subject, a body or a Resend response body (error
bodies can echo the request).
"""

import logging
from typing import Final, Protocol

import httpx
from starlette.requests import Request

from app.config import Settings

logger = logging.getLogger(__name__)

RESEND_EMAILS_URL: Final = "https://api.resend.com/emails"


class EmailUnavailableError(Exception):
    """Resend could not be reached, timed out, or refused the message. Whether it did NOT send
    is unknown here (a lost answer may follow an accepted message); EmailRefusedError is the
    one that is certain."""


class EmailRefusedError(EmailUnavailableError):
    """Resend answered with a client error (4xx): the message was not accepted, for certain."""


class EmailSender(Protocol):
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
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(RESEND_EMAILS_URL, json=payload, headers=headers)
        except httpx.HTTPError as error:
            # The exception text may carry the request; log only its type.
            logger.error("email_unreachable", extra={"error": type(error).__name__})
            raise EmailUnavailableError from None
        if not response.is_success:
            logger.error("email_rejected", extra={"status_code": response.status_code})
            # A 4xx is a refusal; a 5xx may follow work the provider did: not certain.
            if 400 <= response.status_code < 500:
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
