"""A person's email answer to a staff reply, stored on its ticket (#878).

A staff reply goes out by email (replies.py). While SUPPORT_INBOUND_ENABLED is on, its Reply-To
carries the ticket's token (`<local>+<token>@<domain>` of SUPPORT_REPLY_TO), the provider
receives the person's answer and tells the api with a signed `email.received` webhook
(POST /v1/webhooks/resend/inbound). `receive` is that webhook's whole handling.

- WHO MAY WRITE INTO A TICKET: whoever holds its token, and nobody else. A mail is matched ONLY
  by the token in one of its recipient addresses. The sender's address is never looked at for
  that (anyone can write any From), and is stored as what the mail claims: unverified.
- THE ORDER, cheapest and safest first:
  1. the signature on the raw body (`app.svix_signature`); then the event's shape;
  2. what the event alone decides, with no call to the provider: a delivery-system sender, our
     own address as sender or one that reads the same, no token or more than one, a token no
     ticket has, a ticket whose writer deleted their account, an email already stored, a ticket
     whose day is full;
  3. the read budget (Redis): the provider's API is asked for at most so many mails of a ticket a
     day, and at most so many times an hour for all, whatever the mails turn out to be;
  4. the content, read from the provider with NO transaction and NO lock held;
  5. what only the content decides: an automatic mail, one with no text and no file. A mail with
     files where no text of the person's was found (a photo sent alone, above the quote of our
     mail) is stored with no text and its number of files;
  6. the write, in one transaction: the ticket's row locked, the token compared again under the
     lock, the duplicate and the ticket's cap checked again and the hourly cap checked (exact
     now), the answer inserted, the ticket back to open, one audit row with no actor and no text.
- THE ANSWER to the provider: 200 for a stored mail AND for every mail that is dropped (one
  body: it never tells what happened to a mail, or whether a token exists); 401 for a signature
  that does not hold, 400 for a signed body that is not an event; 503 only when a later
  delivery may do better (the content could not be read, everyone's read budget is spent or could
  not be counted). A dropped mail stores NOTHING and stays in the support mailbox, which the
  provider keeps for 30 days (but for the text of one above its quota, which nobody gets). Nothing
  is ever sent back to the mail's sender: an automatic answer to a mail is how two mailboxes talk
  to each other forever.
- LOCKS: the ticket's row (as a reply and a status change take it first), then the hourly cap's
  advisory lock, last. No staff budget, no replies' cap, no reply's row: a send, a resend, a
  status change and an account deletion never wait for more than the ticket's row here, and
  this never waits in a circle with them. The deletion clears the token in the same UPDATE that
  erases the ticket, so an answer that waited for it finds no match under the lock.
- CAPS on stored answers: per ticket per rolling day and for all tickets per rolling hour, both
  counted from the audit log under the locks (exact; an erased answer gives no slot back). Over
  one, the mail is dropped. The hourly one is everyone's, so it can cost a person who did nothing
  wrong their place in the panel: it logs an ERROR, which Sentry shows (at most one per read of
  the provider), and the provider can send that event again by hand while it has the mail.

Never logged: the text, the subject, an address, the token, the signature. Logs carry the
provider's email id, a reason code and the ticket's id.
"""

import hmac
import logging
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from email.utils import parseaddr
from enum import StrEnum
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.resend_inbound import (
    InvalidPayloadError,
    ReceivedContent,
    ReceivedEmailGoneError,
    ReceivedEmailReader,
    ReceivedEmailUnavailableError,
    ReceivedEmailUnreadableError,
    ReceivedEvent,
    parse_event,
)
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction, AuditEntity, AuditEntityType
from app.modules.support.addresses import address_of, reads_as_ours, reply_tokens
from app.modules.support.errors import (
    InboundPayloadError,
    InboundSignatureError,
    InboundUnavailableError,
)
from app.modules.support.inbound_text import Thread, message_text
from app.modules.support.models import (
    INBOUND_BODY_MAX_LENGTH,
    INBOUND_SENDER_MAX_LENGTH,
    SupportTicket,
    TicketStatus,
)
from app.modules.support.repository import (
    NewInboundMessage,
    SupportInboundRepository,
    SupportTicketRepository,
)
from app.modules.users.service import UserService
from app.modules.users.types import UserStatus
from app.rate_limit import (
    AdmittingRateLimiter,
    RateLimitUnavailableError,
    admit_closed,
    hit_closed,
)
from app.svix_signature import InvalidSignatureError, signing_key, verify_signature

logger = logging.getLogger(__name__)

TICKET_WINDOW: Final = timedelta(days=1)
GLOBAL_WINDOW: Final = timedelta(hours=1)
FETCH_TICKET_SCOPE: Final = "support-inbound-read-ticket"
FETCH_GLOBAL_SCOPE: Final = "support-inbound-read"
# The senders that are a delivery system, never a person answering (RFC 3834, RFC 2142).
_SYSTEM_SENDERS: Final = frozenset({"mailer-daemon", "postmaster"})
# `Precedence` values of mail no person wrote to us.
_BULK_PRECEDENCE: Final = frozenset({"bulk", "junk", "list", "auto_reply"})


class Dropped(StrEnum):
    """Why a mail was acknowledged and not stored: a code for the log, never for the caller."""

    OTHER_EVENT = "other_event"
    NO_SENDER = "no_sender"
    SYSTEM_SENDER = "system_sender"
    OWN_SENDER = "own_sender"
    NO_TICKET_ADDRESS = "no_ticket_address"
    SEVERAL_TICKET_ADDRESSES = "several_ticket_addresses"
    UNKNOWN_TICKET = "unknown_ticket"
    ERASED_TICKET = "erased_ticket"
    DUPLICATE = "duplicate"
    TICKET_CAP = "ticket_cap"
    GLOBAL_CAP = "global_cap"
    TICKET_READS = "ticket_reads"
    CONTENT_GONE = "content_gone"
    CONTENT_UNREADABLE = "content_unreadable"
    AUTOMATIC_MAIL = "automatic_mail"
    EMPTY_BODY = "empty_body"


_OVER_A_CAP: Final = frozenset({Dropped.TICKET_CAP, Dropped.GLOBAL_CAP, Dropped.TICKET_READS})


@dataclass(frozen=True)
class SignatureHeaders:
    """The three headers a delivery is signed with, as sent (any may be missing)."""

    message_id: str | None
    timestamp: str | None
    signature: str | None = field(repr=False)


def is_automatic(headers: Mapping[str, str]) -> bool:
    """Whether the mail's own headers say no person wrote it to us: `Auto-Submitted` other than
    `no` (RFC 3834: an automatic reply, a generated notice), a bulk `Precedence`, or the empty
    `Return-Path` of a delivery report."""
    auto = headers.get("auto-submitted")
    if auto is not None and auto.split(";", 1)[0].strip().lower() != "no":
        return True
    precedence = headers.get("precedence")
    if precedence is not None and precedence.strip().lower() in _BULK_PRECEDENCE:
        return True
    return_path = headers.get("return-path")
    return return_path is not None and return_path.strip() in ("", "<>")


@dataclass(frozen=True)
class InboundConfig:
    key: bytes = field(repr=False)  # the webhook's signing key
    tolerance_seconds: int
    reply_to: str  # SUPPORT_REPLY_TO: the address the tokens are added to
    own_addresses: frozenset[str]  # ours: a mail from one is never a person's answer
    own_name: str | None  # ours, as a mail app shows it above a quote (EMAIL_FROM's name)
    max_per_ticket_per_day: int
    hourly_cap: int
    fetch_max_per_ticket_per_day: int
    fetch_hourly_cap: int
    rate_limit_timeout_seconds: float

    @classmethod
    def from_settings(cls, settings: Settings) -> "InboundConfig":
        secret = settings.support_inbound_webhook_secret
        if secret is None:  # Settings refuses this while the switch is on
            raise RuntimeError("SUPPORT_INBOUND_WEBHOOK_SECRET is not set")
        # SUPPORT_REPLY_TO's, EMAIL_FROM's and the further ones of SUPPORT_OWN_ADDRESSES (#986).
        own = {settings.support_reply_to.lower()}
        own.update(address.lower() for address in settings.support_own_addresses)
        sender = address_of(settings.email_from or "")
        if sender is not None:
            own.add(sender.lower())
        return cls(
            key=signing_key(secret.get_secret_value()),
            tolerance_seconds=settings.support_inbound_webhook_tolerance_seconds,
            reply_to=settings.support_reply_to,
            own_addresses=frozenset(own),
            own_name=parseaddr(settings.email_from or "")[0].strip().lower() or None,
            max_per_ticket_per_day=settings.support_inbound_max_per_ticket_per_day,
            hourly_cap=settings.support_inbound_hourly_cap,
            fetch_max_per_ticket_per_day=settings.support_inbound_fetch_max_per_ticket_per_day,
            fetch_hourly_cap=settings.support_inbound_fetch_hourly_cap,
            rate_limit_timeout_seconds=settings.rate_limit_timeout_seconds,
        )


@dataclass(frozen=True)
class _Matched:
    """A mail that names a ticket that may take it: read its content next."""

    ticket_id: uuid.UUID
    token: str = field(repr=False)
    sender: str = field(repr=False)


class SupportInboundService:
    def __init__(
        self,
        session: AsyncSession,
        config: InboundConfig,
        reader: ReceivedEmailReader,
        limiter: AdmittingRateLimiter,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._session = session
        self._config = config
        self._reader = reader
        self._limiter = limiter
        self._clock = clock
        self._tickets = SupportTicketRepository(session)
        self._inbound = SupportInboundRepository(session)
        self._users = UserService(session)
        self._audit = AuditService(session)

    async def receive(self, body: bytes, headers: SignatureHeaders) -> None:
        """Handles one delivery; see the module doc. Returns for a stored mail and for a dropped
        one alike. Raises InboundSignatureError (401), InboundPayloadError (400) or
        InboundUnavailableError (503: deliver it again)."""
        try:
            verify_signature(
                body,
                message_id=headers.message_id,
                timestamp=headers.timestamp,
                signature=headers.signature,
                key=self._config.key,
                tolerance_seconds=self._config.tolerance_seconds,
                now=self._clock(),
            )
        except InvalidSignatureError:
            logger.warning("support_inbound_signature_refused")
            raise InboundSignatureError from None
        try:
            event = parse_event(body)
        except InvalidPayloadError:
            logger.warning("support_inbound_payload_refused")
            raise InboundPayloadError from None
        if event is None:
            logger.info("support_inbound_dropped", extra={"reason": Dropped.OTHER_EVENT.value})
            return
        dropped = await self._take(event)
        if dropped is not None:
            # The provider's email id is its own name for the mail: not the person's data.
            logger.log(
                logging.ERROR if dropped is Dropped.GLOBAL_CAP else logging.INFO,
                "support_inbound_over_cap" if dropped in _OVER_A_CAP else "support_inbound_dropped",
                extra={"provider_email_id": event.email_id, "reason": dropped.value},
            )

    async def _take(self, event: ReceivedEvent) -> Dropped | None:
        """Stores the mail of `event` on its ticket; why not, when it does not."""
        matched = await self._match(event)
        # Nothing is held while the provider is asked: no transaction, no lock, no snapshot.
        await self._session.rollback()
        if isinstance(matched, Dropped):
            return matched
        if not await self._take_read(event, matched.ticket_id):
            return Dropped.TICKET_READS
        try:
            content = await self._reader.read(event.email_id)
        except ReceivedEmailUnavailableError:
            logger.error(
                "support_inbound_content_unavailable", extra={"provider_email_id": event.email_id}
            )
            raise InboundUnavailableError from None
        except ReceivedEmailGoneError:
            return Dropped.CONTENT_GONE
        except ReceivedEmailUnreadableError:
            return Dropped.CONTENT_UNREADABLE
        if is_automatic(content.headers):
            return Dropped.AUTOMATIC_MAIL
        thread = Thread(
            ours=self._config.own_addresses,
            name=self._config.own_name,
            person=matched.sender.lower(),
            reply_to=self._config.reply_to,
            token=matched.token,
        )
        text = message_text(
            content.text, content.html, thread=thread, max_chars=INBOUND_BODY_MAX_LENGTH
        )
        attachments = _attachments(event, content)
        if attachments and text is not None and not text.own:
            text = None  # files above the quote of our mail: no words of the person's were found
        if text is None and not attachments:
            return Dropped.EMPTY_BODY
        return await self._store(
            matched,
            NewInboundMessage(
                ticket_id=matched.ticket_id,
                provider_email_id=event.email_id,
                sender_email=matched.sender,
                # Empty: a limit came before anything that shows. No text, and `truncated`.
                body=None if text is None else text.body or None,
                truncated=text is not None and text.truncated,
                attachment_count=attachments,
                received_at=event.received_at,
            ),
        )

    async def _match(self, event: ReceivedEvent) -> _Matched | Dropped:
        """What the event alone decides: the ticket its token names, or why the mail is dropped
        before the provider is asked for anything. Plain reads: the write decides again."""
        if event.sender is None:
            return Dropped.NO_SENDER
        sender = address_of(event.sender)
        if sender is None or len(sender) > INBOUND_SENDER_MAX_LENGTH:
            return Dropped.NO_SENDER
        if sender.lower().rpartition("@")[0] in _SYSTEM_SENDERS:
            return Dropped.SYSTEM_SENDER
        if reads_as_ours(sender, self._config.own_addresses):
            return Dropped.OWN_SENDER
        tokens = reply_tokens(event.recipients, self._config.reply_to)
        if not tokens:
            return Dropped.NO_TICKET_ADDRESS
        if len(tokens) > 1:
            return Dropped.SEVERAL_TICKET_ADDRESSES
        [token] = tokens
        ticket = await self._tickets.by_reply_token(token)
        if ticket is None:
            return Dropped.UNKNOWN_TICKET
        if await self._erased(ticket):
            return Dropped.ERASED_TICKET
        if await self._inbound.exists(event.email_id):
            return Dropped.DUPLICATE
        if await self._ticket_is_full(ticket.id):
            return Dropped.TICKET_CAP
        return _Matched(ticket_id=ticket.id, token=token, sender=sender)

    async def _take_read(self, event: ReceivedEvent, ticket_id: uuid.UUID) -> bool:
        """Takes one read of the provider from the ticket's budget, then from everyone's.

        The ticket's is a number of MAILS in a rolling day, not of deliveries: a mail is let in or
        refused in one step, and one let in keeps its place while the provider brings it again (it
        goes on for about 28 hours after a 503, never 24 without a delivery). It would otherwise
        spend its ticket's day before it could be read. A refused one, False, leaves no trace: its
        copies, later or at the same time, are refused as it was for as long as the ticket is full,
        and none touches everyone's budget.

        Everyone's counts every read. When it is spent, InboundUnavailableError (the provider
        delivers again): other mails may have spent it, or an outage of the provider's own, whose
        failed reads count too. Fails CLOSED: InboundUnavailableError too when Redis cannot tell."""
        config = self._config
        try:
            let_in = await admit_closed(
                self._limiter,
                FETCH_TICKET_SCOPE,
                str(ticket_id),
                event.email_id,
                limit=config.fetch_max_per_ticket_per_day,
                window_seconds=int(TICKET_WINDOW.total_seconds()),
                timeout_seconds=config.rate_limit_timeout_seconds,
            )
            if not let_in:
                return False
            everyones = await hit_closed(
                self._limiter,
                FETCH_GLOBAL_SCOPE,
                "all",
                limit=config.fetch_hourly_cap,
                window_seconds=int(GLOBAL_WINDOW.total_seconds()),
                timeout_seconds=config.rate_limit_timeout_seconds,
            )
        except RateLimitUnavailableError:
            raise InboundUnavailableError from None
        if not everyones.allowed:
            logger.warning(
                "support_inbound_reads_spent", extra={"provider_email_id": event.email_id}
            )
            raise InboundUnavailableError
        return True

    async def _store(self, matched: _Matched, message: NewInboundMessage) -> Dropped | None:
        """The write, in one transaction; every refusal rolls it back and stores nothing."""
        dropped = await self._write(matched, message)
        if dropped is not None:
            await self._session.rollback()
        return dropped

    async def _write(self, matched: _Matched, message: NewInboundMessage) -> Dropped | None:
        ticket = await self._tickets.get_for_update(matched.ticket_id)
        # The token again, under the row's lock: an account deletion that this waited for has
        # cleared it. Compared in constant time, like any secret.
        if (
            ticket is None
            or ticket.reply_token is None
            or not hmac.compare_digest(ticket.reply_token, matched.token)
        ):
            return Dropped.UNKNOWN_TICKET
        if await self._erased(ticket):
            return Dropped.ERASED_TICKET
        if await self._inbound.exists(message.provider_email_id):
            return Dropped.DUPLICATE
        if await self._ticket_is_full(ticket.id):
            return Dropped.TICKET_CAP
        await self._inbound.lock_cap()
        if await self._inbound.count_all_since(GLOBAL_WINDOW) >= self._config.hourly_cap:
            return Dropped.GLOBAL_CAP
        message_id = await self._inbound.add(message)
        if message_id is None:  # stored meanwhile on another ticket's lock: the index decided
            return Dropped.DUPLICATE
        previous = ticket.status
        if previous is not TicketStatus.OPEN:
            await self._tickets.set_status(ticket.id, TicketStatus.OPEN)
        # In the answer's transaction: an audit write that fails rolls the answer back.
        await self._audit.record_system_event(
            AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE,
            AuditEntity(AuditEntityType.SUPPORT_TICKET, ticket.id),
            {"status": previous.value},
            {
                "status": TicketStatus.OPEN.value,
                "inbound_message_id": str(message_id),
                "attachments": message.attachment_count,
            },
        )
        ticket_id = ticket.id
        await self._session.commit()
        logger.info(
            "support_inbound_stored",
            extra={
                "ticket_id": str(ticket_id),
                "inbound_message_id": str(message_id),
                "provider_email_id": message.provider_email_id,
                "from_status": previous.value,
            },
        )
        return None

    async def _erased(self, ticket: SupportTicket) -> bool:
        """Whether the ticket's writer deleted their account (#97): its message is erased, and
        nothing more is kept on it. A visitor's ticket has no account."""
        if ticket.user_id is None:
            return False
        writer = await self._users.get_by_id(ticket.user_id)
        return writer is None or writer.status is UserStatus.DELETED

    async def _ticket_is_full(self, ticket_id: uuid.UUID) -> bool:
        stored = await self._inbound.count_for_ticket_since(ticket_id, TICKET_WINDOW)
        return stored >= self._config.max_per_ticket_per_day


def _attachments(event: ReceivedEvent, content: ReceivedContent) -> int:
    """How many files came with the mail: the content's list when it has one, else the event's."""
    return event.attachment_count if content.attachment_count is None else content.attachment_count
