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
- One dispatch per attempt, ever: THE API NEVER SENDS THE SAME KEY TWICE. Every try is a new
  attempt with a new provider key (`support-ticket-reply:<reply id>:<attempt>`), claimed
  (committed, `sending`) BEFORE its single provider call. Its outcome is `sent` (the provider
  accepted it), `failed` (a 4xx whose documented error name PROVES it was not accepted:
  `integrations.email.RESEND_ERRORS`) or still `sending`: not known (a lost answer, a timeout, a
  5xx, a 409 idempotency answer, an unparseable or unlisted answer). There is no automatic retry
  of an unknown outcome: it is never re-dispatched.
  State x event -> next state (email sent?):
    (new reply)  first send ok                   -> sent        (yes, key :1)
    (new reply)  first send refused (documented) -> failed      (no, certain)
    (new reply)  unknown outcome                 -> sending     (maybe)
    (new reply)  dispatch could not start within the limit -> sending (no, nothing left)
    sending      resend, claim younger than SUPPORT_REPLY_SENDING_TIMEOUT_SECONDS
                                                 -> 409 reply_sending (no)
    sending      resend, claim older             -> unconfirmed (stored now), then as below
    unconfirmed  resend without confirm_may_duplicate -> 409 reply_unconfirmed (no)
    unconfirmed  resend with confirm_may_duplicate    -> sending, NEW attempt, new key (yes: may
                                                  duplicate; audited as confirmed)
    failed       resend                          -> sending, NEW attempt, new key (yes: safe,
                                                  the last was refused for certain)
    sent         resend                          -> 409 reply_already_sent (no)
  Every resend runs under the reply's row lock with the status read again under it, and commits
  its claim and audit row before any email.
- Why a `sending` older than the timeout has no dispatch in flight (so confirming it cannot race
  it): a dispatch must START within SUPPORT_REPLY_DISPATCH_START_LIMIT_SECONDS of the request that
  claimed it, by the PROCESS's monotonic clock, read from before the claim's first statement to
  the line before the provider call with no await between that check and the call (`_deliver`);
  later, nothing is sent. The provider call itself is capped by the adapter (4 x
  RESEND_TIMEOUT_SECONDS, enforced). Settings checks at startup that the sending timeout is more
  than start limit + that cap + SUPPORT_REPLY_DISPATCH_MARGIN_SECONDS. The database's clock only
  ends the wait (`claimed_at`, taken at the claim's statement); it never authorizes a dispatch.
- A claim is (attempt, token): every claim moves `claim_seq` by one, and a try's outcome is
  recorded only while its own claim is still the current one (a compare-and-set on both): a late
  answer of an older claim is dropped and logged and never touches a newer claim's state. Every
  UPDATE of the row (`claim_attempt`, `mark_unconfirmed`, `finish_attempt`) carries that guard:
  `tests/test_support_reply_claim_guard.py` fails on any other.
- The ticket's row is locked first (as a status change does), so replies to one ticket and a
  status change run one after the other. Under it (a resend: under the reply's), the staff
  member's account and support_chat are read again, share-locked until the commit
  (AgentPermissions.current_holder, #909): nothing goes out by the hand of someone who lost
  either while this waited. Then the staff member's budget is locked (an advisory
  transaction lock keyed by the staff id), so the limits are counted and the reply inserted one
  staff member's send at a time, across tickets: at most SUPPORT_REPLY_MAX_PER_TICKET replies per
  ticket and SUPPORT_REPLY_DAILY_LIMIT_PER_STAFF per staff member per rolling day, exactly (429,
  each with its own code). Then, under one more advisory lock (always last of the four),
  SUPPORT_REPLY_DAILY_CAP emails by ALL staff together per rolling day (429
  `support_reply_daily_cap`, #818): the shared email account's quota is not any one member's. The
  count is of audit rows (a first send's and each resend's, written in the claiming transaction),
  so EVERY new attempt that calls the provider takes a slot, an unknown outcome keeps it, and
  deleting a reply or an account gives none back; a replay and a refused resend take none.
- An Idempotency-Key (a UUID, per staff member) makes a retried send answer the first reply (200,
  not 201) and send nothing; the same key from another text or another ticket is a 409.
- The email: From the configured sender, Reply-To the SUPPORT_REPLY_TO mailbox (a setting, never
  a typed value), the subject and the topic line fixed words by topic and language, the staff text
  in the body, escaped by the layout. No id, no staff email. The provider key is
  `support-ticket-reply:<reply id>:<attempt>`: stable per reply and attempt.
- While SUPPORT_INBOUND_ENABLED is on (#878, inbound.py), the Reply-To carries the ticket's reply
  token: `<local>+<token>@<domain>` of SUPPORT_REPLY_TO. The first reply of a ticket makes the
  token (128 random bits) under the ticket's row lock and commits it with the reply, before the
  email goes; a resend uses the token the ticket has and never makes one. Off, the Reply-To is
  SUPPORT_REPLY_TO as before, token or not.
- Audit: one row per reply and one per resend (written with its claim, before the email), with the
  ticket, the reply and the attempt, never the text; a reply that moves the ticket writes the
  status change's row too.

- The writer reads the replies in the app too (#783), from the commit on and whatever became of
  the email: `for_writer` gives them the text, the staff member's first name and the time, and
  nothing of the email. A new reply sends them one push (`support_reply`: fixed words, never the
  text), after the email's one try has ended, its outcome known or not, so a slow Redis never uses
  up the time the email has to start in. It goes even when recording that outcome fails. Only the
  request that wrote the reply queues it, never a replay: the worker forgets a message id after
  PUSH_TICKET_TTL_SECONDS, and would then push the same reply again. So a request killed between
  its commit and its push loses that push; the reply is in the app all the same. A resend pushes
  nothing. A visitor has no app.
- A reply's `created_at` is the database's clock at its insert, under the ticket's row lock: a
  ticket's replies commit in that order, which the writer's read position relies on.

Never logged: the body, the address. Logs carry the ids and the email status.
"""

import logging
import secrets
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import SUPPORT_REPLY_TOKEN_LENGTH, Settings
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
from app.modules.notifications.events import push_support_reply
from app.modules.staff.service import AgentPermissions
from app.modules.staff.types import Permission
from app.modules.support.addresses import reply_address
from app.modules.support.email_copy import TICKET_REPLY, ticket_reply_email
from app.modules.support.errors import (
    NoRecipientError,
    ReplyAlreadySentError,
    ReplyAttemptLimitError,
    ReplyDailyCapError,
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
from app.modules.support.repository import (
    Claim,
    ReplyStats,
    SupportReplyRepository,
    SupportTicketRepository,
)
from app.modules.support.schemas import (
    MySupportReplyOut,
    SupportReplyIn,
    SupportReplyOut,
    SupportReplyResendIn,
    SupportReplySentOut,
)
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole, UserStatus
from app.queue import JobQueue

logger = logging.getLogger(__name__)

# The ticket's replies the detail lists, oldest first: the newest of them.
DETAIL_REPLIES_MAX: Final = 100
DAILY_WINDOW: Final = timedelta(days=1)


@dataclass(frozen=True)
class ReplyConfig:
    reply_to: str  # the support mailbox a person's answer reaches
    # Whether a reply's Reply-To carries its ticket's token, so the answer reaches the thread
    # (#878, SUPPORT_INBOUND_ENABLED). Off: `reply_to` as it is.
    inbound_enabled: bool
    max_per_ticket: int
    daily_limit_per_staff: int  # emails (sends and resends) per staff member, per rolling day
    daily_cap: int  # all staff together, per rolling day
    max_attempts: int  # provider attempts one reply gets, the first send included
    sending_timeout: timedelta  # how long an unknown outcome waits before a resend
    dispatch_start_limit: timedelta  # a dispatch must start this soon after its request began
    sender: SenderIdentity  # the email's footer
    push_enqueue_timeout_seconds: float  # how long queueing the writer's push may take (#783)

    @classmethod
    def from_settings(cls, settings: Settings) -> "ReplyConfig":
        return cls(
            reply_to=settings.support_reply_to,
            inbound_enabled=settings.support_inbound_enabled,
            max_per_ticket=settings.support_reply_max_per_ticket,
            daily_limit_per_staff=settings.support_reply_daily_limit_per_staff,
            daily_cap=settings.support_reply_daily_cap,
            max_attempts=settings.support_reply_max_attempts,
            sending_timeout=timedelta(seconds=settings.support_reply_sending_timeout_seconds),
            dispatch_start_limit=timedelta(
                seconds=settings.support_reply_dispatch_start_limit_seconds
            ),
            sender=SenderIdentity.from_settings(settings),
            push_enqueue_timeout_seconds=settings.job_enqueue_timeout_seconds,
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
    NOT_STARTED = "not_started"  # the dispatch could not start in time: NOTHING was sent


@dataclass(frozen=True)
class _Recipient:
    email: str
    locale: str
    about_account: bool  # False for a visitor's address: it may have no account
    # Where the person's answer goes: SUPPORT_REPLY_TO, with the ticket's token while email
    # answers are taken (#878). A secret then: never logged.
    reply_to: str = field(repr=False)


class SupportReplyService:
    def __init__(
        self,
        session: AsyncSession,
        config: ReplyConfig,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._session = session
        self._config = config
        self._monotonic = monotonic  # the process's clock, the only one that authorizes a dispatch
        self._tickets = SupportTicketRepository(session)
        self._replies = SupportReplyRepository(session)
        self._users = UserService(session)
        self._permissions = AgentPermissions(session)
        self._audit = AuditService(session)

    async def reply(
        self,
        staff: UserAccount,
        ticket_id: uuid.UUID,
        data: SupportReplyIn,
        idempotency_key: uuid.UUID | None,
        email: EmailSender,
        queue: JobQueue,
    ) -> Replied:
        """Stores the reply, audited, commits, sends it, then tells the writer's app; see the
        module doc."""
        started = self._monotonic()  # before the claim's first statement: see `_deliver`
        ticket = await self._tickets.get_for_update(ticket_id)
        if ticket is None:
            raise TicketNotFoundError
        await self._permissions.current_holder(staff.id, Permission.SUPPORT_CHAT)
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
                    # The clock now, not the transaction's start: a reply that waited for the
                    # ticket's lock comes after the one it waited for (#783).
                    created_at=func.clock_timestamp(),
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
        if self._config.inbound_enabled:
            # The ticket's token, made by its first reply under the row's lock held since the top
            # and committed with the reply, BEFORE the email that carries it goes (#878).
            token = ticket.reply_token or await self._tickets.set_reply_token(
                ticket.id, secrets.token_hex(SUPPORT_REPLY_TOKEN_LENGTH // 2)
            )
            recipient = replace(recipient, reply_to=reply_address(self._config.reply_to, token))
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
        reply_id, topic, writer_id = reply.id, ticket.topic, ticket.user_id
        await self._session.commit()
        # Only now, with the reply committed and claimed (`sending`), does the email go.
        ticket_id = ticket.id
        try:
            await self._send_and_record(
                reply_id,
                topic,
                data.body,
                recipient,
                claim=Claim(attempt=1, seq=1),
                email=email,
                started=started,
            )
        finally:
            # The reply is in the writer's app since the commit, also when recording what became
            # of its email fails.
            await self._tell_writer(queue, writer_id, reply_id, ticket_id)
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
        """Sends the reply's email again as a NEW attempt (a new provider key), once per call, by
        the table in the module doc: from `failed` (the last try was refused for certain), or from
        `unconfirmed` (an unknown outcome that has outlived its dispatch) with the staff member's
        explicit confirmation. The status read under the reply's row lock decides, and the claim
        and its audit row are committed BEFORE the email goes. An unknown outcome is never
        re-dispatched under its old key."""
        started = self._monotonic()  # before the claim's first statement: see `_deliver`
        confirm = data is not None and data.confirm_may_duplicate
        reply = await self._replies.get_for_update(reply_id)
        if reply is None or reply.ticket_id != ticket_id:
            await self._session.rollback()
            raise ReplyNotFoundError
        await self._permissions.current_holder(staff.id, Permission.SUPPORT_CHAT)
        status = reply.email_status
        # The claim this resend decided on, read under the row's lock: every write below is
        # conditional on it still being the current one.
        seen = Claim(attempt=reply.send_attempts, seq=reply.claim_seq)
        if status is ReplyEmailStatus.SENT:
            await self._session.rollback()
            raise ReplyAlreadySentError
        if status is ReplyEmailStatus.SENDING:
            stale = await self._replies.stale_sending([reply.id], self._config.sending_timeout)
            if reply.id not in stale:
                await self._session.rollback()
                raise ReplySendingError
            # An unknown outcome older than any dispatch of it can be: not confirmed.
            if not await self._replies.mark_unconfirmed(reply.id, seen):
                await self._session.rollback()
                raise ReplySendingError  # the claim moved under us: someone else is sending
            status = ReplyEmailStatus.UNCONFIRMED
        if reply.send_attempts >= self._config.max_attempts:
            # Before the unconfirmed question: confirming could not make it go. Commit keeps a
            # transition made above (sending -> unconfirmed).
            await self._session.commit()
            logger.info(
                "support_reply_attempt_limit_reached",
                extra={"reply_id": str(reply.id), "attempts": reply.send_attempts},
            )
            raise ReplyAttemptLimitError
        confirmed_duplicate = False
        if status is ReplyEmailStatus.UNCONFIRMED:
            if not confirm:
                await self._session.commit()  # keeps the transition
                raise ReplyUnconfirmedError
            confirmed_duplicate = True  # a new attempt, on the staff member's explicit word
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
        # A new attempt calls the provider: it takes a slot of the staff member's day and of the
        # day for all staff, under the same locks, in the same order as a send (#829).
        await self._replies.lock_staff_budget(staff.id)
        await self._enforce_staff_limit(staff)
        await self._reserve_daily_cap(staff)
        claim = await self._replies.claim_attempt(reply.id, seen)
        if claim is None:
            await self._session.rollback()
            raise ReplySendingError  # the claim moved under us: someone else is sending
        after: dict[str, str | int | bool | None] = {
            "reply_id": str(reply.id),
            "attempt": claim.attempt,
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
            reply_id, topic, body, recipient, claim=claim, email=email, started=started
        )
        out = await self._sent_out(ticket_id, reply_id)
        logger.info(
            "support_reply_resent",
            extra={
                "ticket_id": str(ticket_id),
                "reply_id": str(reply_id),
                "staff_id": str(staff.id),
                "attempt": claim.attempt,
                "email_status": out.email_status.value,
            },
        )
        return out

    async def of_ticket(self, ticket_id: uuid.UUID) -> list[SupportReplyOut]:
        """The ticket's latest DETAIL_REPLIES_MAX replies, oldest first."""
        return await self._outs(
            await self._replies.newest_for_ticket(ticket_id, DETAIL_REPLIES_MAX)
        )

    async def for_writer(self, ticket_id: uuid.UUID) -> list[MySupportReplyOut]:
        """The ticket's latest DETAIL_REPLIES_MAX replies as its writer reads them in the app
        (#783), oldest first. The caller checks whose ticket it is. Nothing of the email, and
        nothing of the staff member but their first name."""
        replies = await self._replies.newest_for_ticket(ticket_id, DETAIL_REPLIES_MAX)
        names = await self._users.first_names({reply.staff_user_id for reply in replies})
        return [
            MySupportReplyOut(
                id=reply.id,
                body=reply.body,
                staff_first_name=names.get(reply.staff_user_id),
                created_at=reply.created_at,
            )
            for reply in replies
        ]

    async def stats_of(self, ticket_ids: set[uuid.UUID]) -> dict[uuid.UUID, ReplyStats]:
        """Each ticket's replies, counted, and when the newest was written, whatever became of
        its email (#783); a ticket with none is not in it."""
        return await self._replies.stats_for_tickets(ticket_ids)

    async def written_at(self, ticket_id: uuid.UUID, reply_id: uuid.UUID) -> datetime | None:
        """When the reply was written; None when it is not on the ticket (#783)."""
        return await self._replies.written_at(ticket_id, reply_id)

    async def count_of(self, ticket_id: uuid.UUID) -> int:
        return await self._replies.count_for_ticket(ticket_id)

    async def counts_of(self, ticket_ids: set[uuid.UUID]) -> dict[uuid.UUID, int]:
        return await self._replies.counts_for_tickets(ticket_ids)

    async def latest_of(self, ticket_ids: set[uuid.UUID]) -> dict[uuid.UUID, datetime]:
        """When each ticket's newest reply was written; one whose email was refused does not
        count, and a ticket with none is not in it."""
        return await self._replies.latest_for_tickets(ticket_ids)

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
        the same; 409 when they are not. Nothing is written or sent, neither the email nor the
        push. Logs never carry the key."""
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

    async def _tell_writer(
        self,
        queue: JobQueue,
        writer_id: uuid.UUID | None,
        reply_id: uuid.UUID,
        ticket_id: uuid.UUID,
    ) -> None:
        """The push to the app of who wrote the ticket; a visitor has none. Never raises. Only
        for the request that wrote the reply (the module doc says why)."""
        if writer_id is not None:
            await push_support_reply(
                queue,
                writer_id=writer_id,
                reply_id=reply_id,
                ticket_id=ticket_id,
                timeout_seconds=self._config.push_enqueue_timeout_seconds,
            )

    async def _recipient(self, ticket: SupportTicket) -> _Recipient:
        """Who the email goes to, and in what language. NoRecipientError (the transaction rolled
        back) for a writer who deleted their account."""
        # The token a first reply gave the ticket, if email answers are taken and it has one
        # (#878). A resend never makes one: it holds the reply's row, and the ticket's row is
        # always taken before a reply's (the account deletion's order), so writing the ticket
        # here could wait in a circle. A ticket with no token keeps the plain mailbox.
        reply_to = (
            reply_address(self._config.reply_to, ticket.reply_token)
            if self._config.inbound_enabled and ticket.reply_token is not None
            else self._config.reply_to
        )
        if ticket.user_id is None:
            if ticket.contact_email is None:  # pragma: no cover - the table's CHECK forbids it
                await self._session.rollback()
                raise NoRecipientError
            return _Recipient(
                ticket.contact_email, ticket.contact_locale or DEFAULT_LOCALE, False, reply_to
            )
        writer = await self._users.get_by_id(ticket.user_id)
        if writer is None or writer.status is UserStatus.DELETED:
            await self._session.rollback()
            raise NoRecipientError
        return _Recipient(writer.email, writer.locale, True, reply_to)

    async def _check_limits(self, staff: UserAccount, ticket: SupportTicket) -> None:
        # One staff member's sends one after the other from here to the commit: the count below
        # sees every reply the others already committed, so the limit is exact.
        await self._replies.lock_staff_budget(staff.id)
        if await self._replies.count_for_ticket(ticket.id) >= self._config.max_per_ticket:
            await self._session.rollback()
            raise TicketReplyLimitError
        await self._enforce_staff_limit(staff)
        await self._reserve_daily_cap(staff)

    async def _enforce_staff_limit(self, staff: UserAccount) -> None:
        """The staff member's own share of the day (#829): every email they sent in the last
        day, a first send and a resend alike, counted from the audit log. The caller holds the
        staff member's budget lock, so the count is exact."""
        sent_today = await self._replies.count_attempts_by_staff_since(staff.id, DAILY_WINDOW)
        if sent_today >= self._config.daily_limit_per_staff:
            await self._session.rollback()
            logger.warning("support_reply_staff_limit_reached", extra={"staff_id": str(staff.id)})
            raise StaffReplyLimitError

    async def _reserve_daily_cap(self, staff: UserAccount) -> None:
        """The slot of ONE new provider attempt in the day's cap for all staff together (#818),
        taken in the transaction that claims the attempt: a first send, a resend of a failed
        reply, a confirmed new attempt of an unknown one. A replay that sends nothing and a
        resend that is refused never get here. One advisory lock, always after the others (the
        ticket's or the reply's row, the staff member's own, their budget), serializes count and
        claim across all staff; the claim's audit row, committed with it, IS the slot, so it is
        never given back: not when the outcome is unknown, not when the reply is later deleted
        (the audit log is append-only and an account deletion leaves it)."""
        await self._replies.lock_daily_cap()
        if await self._replies.count_email_attempts_since(DAILY_WINDOW) >= self._config.daily_cap:
            await self._session.rollback()
            logger.warning("support_reply_daily_cap_reached", extra={"staff_id": str(staff.id)})
            raise ReplyDailyCapError

    async def _send_and_record(
        self,
        reply_id: uuid.UUID,
        topic: TicketTopic,
        body: str,
        recipient: _Recipient,
        *,
        claim: Claim,
        email: EmailSender,
        started: float,
    ) -> None:
        """The one dispatch of the claimed try, and its outcome recorded: `sent`, `failed`
        (refused for certain) or left `sending` (not known, or not started in time). Recorded
        only while `claim` is still the current claim (a compare-and-set): a late answer of an
        older claim is dropped."""
        delivery = await self._deliver(
            reply_id, topic, body, recipient, claim.attempt, email, started
        )
        if delivery in (_Delivery.UNKNOWN, _Delivery.NOT_STARTED):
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

    async def _deliver(
        self,
        reply_id: uuid.UUID,
        topic: TicketTopic,
        body: str,
        recipient: _Recipient,
        attempt: int,
        email: EmailSender,
        started: float,
    ) -> _Delivery:
        """The provider call of a claimed try. A failure is logged with the ids only.

        The dispatch must START within the start limit of `started`, the process's monotonic time
        from before the claim's first statement: the check is the last statement before the call,
        with no await between them. Later, nothing is sent (NOT_STARTED): a `sending` older than
        the timeout then has no dispatch in flight, which is what makes confirming it safe."""
        content = ticket_reply_email(
            recipient.locale,
            topic,
            body,
            sender=self._config.sender,
            about_account=recipient.about_account,
        )
        if self._monotonic() - started > self._config.dispatch_start_limit.total_seconds():
            logger.warning(
                "support_reply_dispatch_not_started",
                extra={"reply_id": str(reply_id), "attempt": attempt},
            )
            return _Delivery.NOT_STARTED
        try:
            await email.send(
                recipient.email,
                content.subject,
                content.text,
                content.html,
                idempotency_key=f"{TICKET_REPLY}:{reply_id}:{attempt}",
                reply_to=recipient.reply_to,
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
        # A `sending` older than the sending timeout is shown as what it is: not confirmed.
        expired = await self._replies.stale_sending(
            {reply.id for reply in replies}, self._config.sending_timeout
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
