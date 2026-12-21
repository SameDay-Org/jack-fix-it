"""Staff answer a support ticket by email (#775).

- A reply is the staff member's own plain text, 1 to 2000 characters, stored on the ticket and
  sent to the person who wrote it: a visitor's `contact_email`, an app user's account email. The
  address is never stored on the reply. A writer who deleted their account (#97) has none: 409
  `no_recipient`, nothing stored or sent.
- The order is the point, for the first send and for a resend alike: the reply (or the resend's
  claim), the ticket's move to in_progress (an open ticket only: a closed one stays closed, and
  the reply is still allowed) and the audit rows are written and COMMITTED first, the reply
  already `sending`; only then does the email go, and its outcome is recorded after. A rolled-back
  reply, or an audit row that failed, never leaves a message behind.
- One send at a time, durably, and never a second copy by itself: `sending` is a claim any other
  request sees. The outcome of a try is `sent` (the provider accepted it), `failed` (a 4xx whose
  documented error name PROVES it was not accepted: `integrations.email.RESEND_ERRORS`) or still
  `sending`: not known (a lost answer, a timeout, a 5xx, a 409 idempotency answer, an unparseable
  or unlisted answer). A refusal of a RETRY of an unknown attempt is itself unknown: the earlier
  submission may have been accepted. The state machine, state x event -> next (email sent?):
  see the PR of #775 and the table below.
    sending, first try ok -> sent | refused -> failed | unknown -> sending
    failed,  resend       -> sending, NEW attempt (new key), email   (certain: not sent before)
    sending, resend < SUPPORT_REPLY_SENDING_TIMEOUT_SECONDS since the claim -> 409, no email
    sending, resend, older, inside SUPPORT_REPLY_DEDUP_WINDOW_SECONDS of the attempt's FIRST
             submission -> same attempt, SAME key, email (the provider sends a key once);
             ok -> sent | refused or unknown -> sending (still unknown)
    sending, resend, past the window -> unconfirmed (terminal), 409, no email
    unconfirmed, resend without confirm_may_duplicate -> 409, no email
    unconfirmed, resend with it -> sending, NEW attempt (new key), email, audited as confirmed
    sent, resend -> 409, no email
  Every resend runs under the reply's row lock with the status read again under it, and commits
  its claim and audit row before any email.
- A same-key retry must be RECEIVED while the provider still knows the key, not merely decided on
  in time. Two checks ask the same question, `_no_time_for_a_retry`: is the time the key has left
  (attempt_submitted_at + SUPPORT_REPLY_DEDUP_WINDOW_SECONDS - now, by the database's clock AT THAT
  CALL) less than the adapter's whole send budget (`send_budget_seconds`, read from the sender)
  plus SUPPORT_REPLY_DISPATCH_MARGIN_SECONDS? The first, in `resend`, before the claim. The second
  is the one that counts: in `_deliver`, immediately before the provider call, after every await
  (the claim's commit, the locks, the audit row). If there is no time, nothing is sent: the reply
  becomes `unconfirmed` (terminal) and answers 409 `reply_unconfirmed`. The adapter makes one
  request per send and no internal retry, and caps the whole send at its budget.
- A claim is (attempt, token): every claim, the first send, a retry of the same attempt and a new
  attempt, moves `claim_seq` by one. A try's outcome is recorded only while its own claim is still
  the current one (a compare-and-set on both); once a newer claim exists, a late answer of an older
  one, whatever it says (a refusal and a delivery alike), is dropped and logged, and nothing it
  says changes the newer claim's state. So a delayed first refusal cannot unlock a new key while a
  same-attempt retry is in flight. Every UPDATE of the row (`claim_attempt`, `mark_unconfirmed`,
  `finish_attempt`) carries that guard: `tests/test_support_reply_claim_guard.py` fails on any
  other.
- The ticket's row is locked first (as a status change does), so replies to one ticket and a
  status change run one after the other. Then the staff member's budget is locked (an advisory
  transaction lock keyed by the staff id), so the limits are counted and the reply inserted one
  staff member's send at a time, across tickets: at most SUPPORT_REPLY_MAX_PER_TICKET replies per
  ticket and SUPPORT_REPLY_DAILY_LIMIT_PER_STAFF per staff member per rolling day, exactly (429,
  each with its own code).
- An Idempotency-Key (a UUID, per staff member) makes a retried send answer the first reply (200,
  not 201) and send nothing; the same key from another text or another ticket is a 409.
- The email: From the configured sender, Reply-To the SUPPORT_REPLY_TO mailbox (a setting, never
  a typed value), the subject and the topic line fixed words by topic and language, the staff text
  in the body, escaped by the layout. No id, no staff email. The provider key is
  `support-ticket-reply:<reply id>:<attempt>`: stable per reply and attempt.
- Audit: one row per reply and one per resend (written with its claim, before the email), with the
  ticket, the reply and the attempt, never the text; a reply that moves the ticket writes the
  status change's row too.

Never logged: the body, the address. Logs carry the ids and the email status.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Final

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import violated_constraint
from app.email_layout import DEFAULT_LOCALE, SenderIdentity
from app.errors import ForbiddenError
from app.idempotency import body_fingerprint, same_body
from app.integrations.email import EmailRefusedError, EmailSender, EmailUnavailableError
from app.modules.audit.service import AuditService
from app.modules.audit.types import (
    ActorNotStaffError,
    AuditAction,
    AuditEntity,
    AuditEntityType,
)
from app.modules.support.email_copy import TICKET_REPLY, ticket_reply_email
from app.modules.support.errors import (
    NoRecipientError,
    ReplyAlreadySentError,
    ReplyIdempotencyKeyReusedError,
    ReplyNotFoundError,
    ReplySendingError,
    ReplyUnconfirmedError,
    StaffReplyLimitError,
    TicketNotFoundError,
    TicketReplyLimitError,
)
from app.modules.support.models import (
    REPLY_IDEMPOTENCY_KEY_INDEX,
    ReplyEmailStatus,
    SupportTicket,
    SupportTicketReply,
    TicketStatus,
    TicketTopic,
)
from app.modules.support.repository import Claim, SupportReplyRepository, SupportTicketRepository
from app.modules.support.schemas import (
    SupportReplyIn,
    SupportReplyOut,
    SupportReplyResendIn,
    SupportReplySentOut,
)
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole, UserStatus

logger = logging.getLogger(__name__)

# The ticket's replies the detail lists, oldest first: the newest of them.
DETAIL_REPLIES_MAX: Final = 100
DAILY_WINDOW: Final = timedelta(days=1)


@dataclass(frozen=True)
class ReplyConfig:
    reply_to: str  # the support mailbox a person's answer reaches
    max_per_ticket: int
    daily_limit_per_staff: int
    sending_timeout: timedelta  # how long an unknown outcome waits before a resend
    dedup_window: timedelta  # how long we trust the provider to keep an idempotency key
    dispatch_margin: timedelta  # kept on top of a send's own budget before the window's end
    sender: SenderIdentity  # the email's footer

    @classmethod
    def from_settings(cls, settings: Settings) -> "ReplyConfig":
        return cls(
            reply_to=settings.support_reply_to,
            max_per_ticket=settings.support_reply_max_per_ticket,
            daily_limit_per_staff=settings.support_reply_daily_limit_per_staff,
            sending_timeout=timedelta(seconds=settings.support_reply_sending_timeout_seconds),
            dedup_window=timedelta(seconds=settings.support_reply_dedup_window_seconds),
            dispatch_margin=timedelta(seconds=settings.support_reply_dispatch_margin_seconds),
            sender=SenderIdentity.from_settings(settings),
        )


@dataclass(frozen=True)
class Replied:
    """What a send answers: the reply, and whether this call wrote it (False when an earlier
    call with the same Idempotency-Key did)."""

    reply: SupportReplySentOut
    created: bool


class _Delivery(StrEnum):
    """How a try of the email ended, as far as this service can tell."""

    SENT = "sent"
    REFUSED = "refused"  # the provider answered no, for certain
    UNKNOWN = "unknown"  # no answer, or a server error: it may have gone out
    NO_TIME = "no_time"  # a same-key retry was NOT sent: the provider's key is about to expire


@dataclass(frozen=True)
class _Recipient:
    email: str
    locale: str
    about_account: bool  # False for a visitor's address: it may have no account


class SupportReplyService:
    def __init__(self, session: AsyncSession, config: ReplyConfig) -> None:
        self._session = session
        self._config = config
        self._tickets = SupportTicketRepository(session)
        self._replies = SupportReplyRepository(session)
        self._users = UserService(session)
        self._audit = AuditService(session)

    async def reply(
        self,
        staff: UserAccount,
        ticket_id: uuid.UUID,
        data: SupportReplyIn,
        idempotency_key: uuid.UUID | None,
        email: EmailSender,
    ) -> Replied:
        """Stores the reply, audited, commits, then sends it; see the module doc."""
        ticket = await self._tickets.get_for_update(ticket_id)
        if ticket is None:
            raise TicketNotFoundError
        fingerprint = body_fingerprint(data)
        if idempotency_key is not None:
            earlier = await self._replies.by_idempotency_key(staff.id, idempotency_key)
            if earlier is not None:
                return await self._replay(staff, ticket, earlier, fingerprint)
        recipient = await self._recipient(ticket)
        await self._check_limits(staff, ticket)
        savepoint = await self._session.begin_nested()
        try:
            reply = await self._replies.add(
                SupportTicketReply(
                    ticket_id=ticket.id,
                    staff_user_id=staff.id,
                    body=data.body,
                    email_status=ReplyEmailStatus.SENDING,
                    send_attempts=1,
                    claim_seq=1,
                    idempotency_key=idempotency_key,
                    idempotency_fingerprint=None if idempotency_key is None else fingerprint,
                )
            )
        except IntegrityError as error:
            await savepoint.rollback()
            if idempotency_key is None or violated_constraint(error) != REPLY_IDEMPOTENCY_KEY_INDEX:
                raise
            # A send with the same key (on another ticket) got there first: its reply is the
            # answer, or the key is being reused.
            winner = await self._replies.by_idempotency_key(staff.id, idempotency_key)
            if winner is None:  # pragma: no cover - replies are never deleted meanwhile
                raise
            return await self._replay(staff, ticket, winner, fingerprint)
        await savepoint.commit()
        status = ticket.status
        try:
            # In the reply's transaction: an audit write that fails rolls the reply back.
            if status is TicketStatus.OPEN:
                await self._tickets.set_status(ticket.id, TicketStatus.IN_PROGRESS)
                await self._audit.record_staff_action(
                    staff.id,
                    AuditAction.SUPPORT_TICKET_SET_STATUS,
                    AuditEntity(AuditEntityType.SUPPORT_TICKET, ticket.id),
                    {"status": TicketStatus.OPEN.value},
                    {"status": TicketStatus.IN_PROGRESS.value},
                )
                status = TicketStatus.IN_PROGRESS
            await self._audit.record_staff_action(
                staff.id,
                AuditAction.SUPPORT_TICKET_REPLY,
                AuditEntity(AuditEntityType.SUPPORT_TICKET, ticket.id),
                {},
                {"reply_id": str(reply.id)},
            )
        except ActorNotStaffError:
            await self._session.rollback()
            raise ForbiddenError from None
        reply_id, topic = reply.id, ticket.topic
        await self._session.commit()
        # Only now, with the reply committed and claimed (`sending`), does the email go.
        ticket_id = ticket.id
        await self._send_and_record(
            reply_id, topic, data.body, recipient, claim=Claim(attempt=1, seq=1), email=email
        )
        out = await self._sent_out(ticket_id, reply_id)
        logger.info(
            "support_reply_created",
            extra={
                "ticket_id": str(ticket_id),
                "reply_id": str(reply_id),
                "staff_id": str(staff.id),
                "topic": topic.value,
                "email_status": out.email_status.value,
            },
        )
        return Replied(reply=out, created=True)

    async def resend(
        self,
        staff: UserAccount,
        ticket_id: uuid.UUID,
        reply_id: uuid.UUID,
        data: SupportReplyResendIn | None,
        email: EmailSender,
    ) -> SupportReplySentOut:
        """Tries the email of a reply again, once per call, by the table in the module doc: the
        status read under the reply's row lock decides, and the claim and its audit row are
        committed BEFORE the email goes."""
        confirm = data is not None and data.confirm_may_duplicate
        reply = await self._replies.get_for_update(reply_id)
        if reply is None or reply.ticket_id != ticket_id:
            await self._session.rollback()
            raise ReplyNotFoundError
        status = reply.email_status
        # The claim this resend decided on, read under the row's lock: every write below is
        # conditional on it still being the current one.
        seen = Claim(attempt=reply.send_attempts, seq=reply.claim_seq)
        if status is ReplyEmailStatus.SENT:
            await self._session.rollback()
            raise ReplyAlreadySentError
        if status is ReplyEmailStatus.SENDING and await self._no_time_for_a_retry(reply.id, email):
            # Too late for a same-key retry (the window is over, or its end is nearer than one
            # send can take): a retry could send again. The reply is final. (The same question
            # is asked again, fresh, right before the provider call: see `_deliver`.)
            if not await self._replies.mark_unconfirmed(reply.id, seen):
                await self._session.rollback()
                raise ReplySendingError  # the claim moved under us: someone else is sending
            status = ReplyEmailStatus.UNCONFIRMED
        retry_of_unknown = False
        confirmed_duplicate = False
        if status is ReplyEmailStatus.UNCONFIRMED:
            if not confirm:
                await self._session.commit()  # keeps the transition
                raise ReplyUnconfirmedError
            confirmed_duplicate = True  # a new attempt, on the staff member's explicit word
        elif status is ReplyEmailStatus.SENDING:
            if not await self._replies.sending_is_stale(reply.id, self._config.sending_timeout):
                await self._session.rollback()
                raise ReplySendingError
            retry_of_unknown = True  # the same attempt again: the same provider key
        ticket = await self._tickets.get(ticket_id)
        if ticket is None:  # pragma: no cover - a reply always has its ticket
            await self._session.rollback()
            raise TicketNotFoundError
        try:
            recipient = await self._recipient(ticket)
        except NoRecipientError:
            await self._session.rollback()
            raise
        body, topic = reply.body, ticket.topic
        # A refusal is a new message (a new attempt); an unknown outcome is the same one again.
        claim = await self._replies.claim_attempt(reply.id, seen, new_attempt=not retry_of_unknown)
        if claim is None:
            await self._session.rollback()
            raise ReplySendingError  # the claim moved under us: someone else is sending
        attempt = claim.attempt
        after: dict[str, str | int | bool | None] = {
            "reply_id": str(reply.id),
            "attempt": attempt,
            "email_status": ReplyEmailStatus.SENDING.value,
        }
        if confirmed_duplicate:
            after["confirmed_may_duplicate"] = True
        try:
            await self._audit.record_staff_action(
                staff.id,
                AuditAction.SUPPORT_TICKET_REPLY_RESEND,
                AuditEntity(AuditEntityType.SUPPORT_TICKET, ticket.id),
                {"email_status": status.value},
                after,
            )
        except ActorNotStaffError:
            await self._session.rollback()
            raise ForbiddenError from None
        await self._session.commit()
        await self._send_and_record(
            reply_id,
            topic,
            body,
            recipient,
            claim=claim,
            email=email,
            retry_of_unknown=retry_of_unknown,
        )
        out = await self._sent_out(ticket_id, reply_id)
        logger.info(
            "support_reply_resent",
            extra={
                "ticket_id": str(ticket_id),
                "reply_id": str(reply_id),
                "staff_id": str(staff.id),
                "attempt": attempt,
                "email_status": out.email_status.value,
            },
        )
        return out

    async def of_ticket(self, ticket_id: uuid.UUID) -> list[SupportReplyOut]:
        """The ticket's latest DETAIL_REPLIES_MAX replies, oldest first."""
        return await self._outs(
            await self._replies.newest_for_ticket(ticket_id, DETAIL_REPLIES_MAX)
        )

    async def count_of(self, ticket_id: uuid.UUID) -> int:
        return await self._replies.count_for_ticket(ticket_id)

    async def counts_of(self, ticket_ids: set[uuid.UUID]) -> dict[uuid.UUID, int]:
        return await self._replies.counts_for_tickets(ticket_ids)

    async def delete_of_writer(self, user_id: uuid.UUID) -> int:
        return await self._replies.delete_of_writer(user_id)

    async def _replay(
        self,
        staff: UserAccount,
        ticket: SupportTicket,
        earlier: SupportTicketReply,
        fingerprint: str,
    ) -> Replied:
        """The reply an earlier send with the same key wrote, when the text and the ticket are
        the same; 409 when they are not. Nothing is written or sent. Logs never carry the key."""
        if earlier.ticket_id != ticket.id or not same_body(
            earlier.idempotency_fingerprint, fingerprint
        ):
            await self._session.rollback()
            logger.info("support_reply_idempotency_key_reused", extra={"staff_id": str(staff.id)})
            raise ReplyIdempotencyKeyReusedError
        await self._session.commit()  # nothing changed: only the ticket's lock goes
        logger.info(
            "support_reply_replayed",
            extra={"ticket_id": str(ticket.id), "reply_id": str(earlier.id)},
        )
        return Replied(reply=await self._sent_out(ticket.id, earlier.id), created=False)

    async def _recipient(self, ticket: SupportTicket) -> _Recipient:
        """Who the email goes to, and in what language. NoRecipientError (the transaction rolled
        back) for a writer who deleted their account."""
        if ticket.user_id is None:
            if ticket.contact_email is None:  # pragma: no cover - the table's CHECK forbids it
                await self._session.rollback()
                raise NoRecipientError
            return _Recipient(ticket.contact_email, ticket.contact_locale or DEFAULT_LOCALE, False)
        writer = await self._users.get_by_id(ticket.user_id)
        if writer is None or writer.status is UserStatus.DELETED:
            await self._session.rollback()
            raise NoRecipientError
        return _Recipient(writer.email, writer.locale, True)

    async def _check_limits(self, staff: UserAccount, ticket: SupportTicket) -> None:
        # One staff member's sends one after the other from here to the commit: the count below
        # sees every reply the others already committed, so the limit is exact.
        await self._replies.lock_staff_budget(staff.id)
        if await self._replies.count_for_ticket(ticket.id) >= self._config.max_per_ticket:
            await self._session.rollback()
            raise TicketReplyLimitError
        sent_today = await self._replies.count_by_staff_since(staff.id, DAILY_WINDOW)
        if sent_today >= self._config.daily_limit_per_staff:
            await self._session.rollback()
            raise StaffReplyLimitError

    async def _send_and_record(
        self,
        reply_id: uuid.UUID,
        topic: TicketTopic,
        body: str,
        recipient: _Recipient,
        *,
        claim: Claim,
        email: EmailSender,
        retry_of_unknown: bool = False,
    ) -> None:
        """One try of the email, whose claim is already committed, and its outcome recorded:
        `sent`, `failed` (refused for certain) or left `sending` (not known). A refusal of a
        RETRY of an attempt whose earlier submission has an unknown outcome proves nothing about
        that earlier one: it stays `sending`. The outcome is recorded only while `claim` is still
        the current claim (a compare-and-set): when a newer claim exists, whatever this try's
        answer says (a refusal included: it says nothing about a retry in flight) is dropped."""
        delivery = await self._deliver(
            reply_id, topic, body, recipient, claim.attempt, email, same_key_retry=retry_of_unknown
        )
        if delivery is _Delivery.NO_TIME:
            # Nothing was sent. The same-key retry cannot be made safely any more: final.
            marked = await self._replies.mark_unconfirmed(reply_id, claim)
            await self._session.commit()
            logger.info(
                "support_reply_retry_dropped_at_deadline",
                extra={"reply_id": str(reply_id), "attempt": claim.attempt, "marked": marked},
            )
            raise ReplyUnconfirmedError if marked else ReplySendingError
        if delivery is _Delivery.UNKNOWN or (delivery is _Delivery.REFUSED and retry_of_unknown):
            return
        outcome = ReplyEmailStatus.SENT if delivery is _Delivery.SENT else ReplyEmailStatus.FAILED
        if not await self._replies.finish_attempt(reply_id, claim, outcome):
            logger.info(
                "support_reply_late_answer_dropped",
                extra={
                    "reply_id": str(reply_id),
                    "attempt": claim.attempt,
                    "claim": claim.seq,
                    "answer": outcome.value,
                },
            )
        await self._session.commit()

    async def _no_time_for_a_retry(self, reply_id: uuid.UUID, email: EmailSender) -> bool:
        """Whether a same-key retry can no longer be made safely: the time the provider's key has
        left, read from the database's clock NOW, is less than one send's whole budget (the
        adapter's own cap, read from it) plus the margin. A retry must be RECEIVED while the
        provider still knows the key, not merely be decided on in time. A reply that is gone
        counts as no time."""
        left = await self._replies.dedup_time_left(reply_id, self._config.dedup_window)
        needed = timedelta(seconds=email.send_budget_seconds) + self._config.dispatch_margin
        return left is None or left < needed

    async def _deliver(
        self,
        reply_id: uuid.UUID,
        topic: TicketTopic,
        body: str,
        recipient: _Recipient,
        attempt: int,
        email: EmailSender,
        *,
        same_key_retry: bool = False,
    ) -> _Delivery:
        """One try of the email. A failure is logged with the ids only.

        A same-key retry is dispatched only if, by the database's clock NOW (after every await
        since the decision: the claim's commit, the locks, the audit row), the provider's key
        still has the send budget plus the margin left; otherwise nothing is sent (NO_TIME)."""
        if same_key_retry and await self._no_time_for_a_retry(reply_id, email):
            return _Delivery.NO_TIME
        content = ticket_reply_email(
            recipient.locale,
            topic,
            body,
            sender=self._config.sender,
            about_account=recipient.about_account,
        )
        try:
            await email.send(
                recipient.email,
                content.subject,
                content.text,
                content.html,
                idempotency_key=f"{TICKET_REPLY}:{reply_id}:{attempt}",
                reply_to=self._config.reply_to,
            )
        except EmailRefusedError:
            logger.error(
                "support_reply_email_refused",
                extra={"reply_id": str(reply_id), "attempt": attempt},
            )
            return _Delivery.REFUSED
        except EmailUnavailableError:
            logger.error(
                "support_reply_email_unavailable",
                extra={"reply_id": str(reply_id), "attempt": attempt},
            )
            return _Delivery.UNKNOWN
        return _Delivery.SENT

    async def _sent_out(self, ticket_id: uuid.UUID, reply_id: uuid.UUID) -> SupportReplySentOut:
        """The reply as it is stored now, with its ticket's status."""
        reply = await self._replies.get(reply_id)
        ticket = await self._tickets.get(ticket_id)
        if reply is None or ticket is None:  # pragma: no cover - neither is ever deleted here
            raise ReplyNotFoundError
        [out] = await self._outs([reply])
        return SupportReplySentOut(**out.model_dump(), ticket_status=ticket.status)

    async def _outs(self, replies: list[SupportTicketReply]) -> list[SupportReplyOut]:
        """The replies as the panel shows them: the author's first name and current role."""
        authors = {reply.staff_user_id for reply in replies}
        # A `sending` past the provider's retention is shown as what it is: not confirmed.
        expired = await self._replies.expired_unknowns(
            {reply.id for reply in replies}, self._config.dedup_window
        )
        names = await self._users.first_names(authors)
        roles: dict[uuid.UUID, UserRole] = {}
        for author in authors:
            account = await self._users.get_by_id(author)
            roles[author] = UserRole.AGENT if account is None else account.role
        return [
            SupportReplyOut(
                id=reply.id,
                body=reply.body,
                staff_first_name=names.get(reply.staff_user_id),
                staff_role=roles[reply.staff_user_id],
                created_at=reply.created_at,
                email_status=(
                    ReplyEmailStatus.UNCONFIRMED if reply.id in expired else reply.email_status
                ),
            )
            for reply in replies
        ]
