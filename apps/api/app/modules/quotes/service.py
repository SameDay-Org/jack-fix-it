"""Quotes: a dispatched pro submits one (D9.3, #50); the customer compares them (D10.1, #188)
and accepts one (D10.1, #189).

A pro quotes through their own dispatch. After locking the request (the state machine's row
lock, so two quotes on one request take turns) it checks, in this order:
- the dispatch is the caller's own: else 404, the same body as the opportunities (#49);
- the pro has not quoted this request yet: else 409 quote_exists;
- the dispatch is active (sent, viewed) and the request open for quotes (finding_pro,
  quote_ready): else 409 not_quotable;
- the quote TTL is set (settings `quote_ttl_hours`, no default): else 503 not_configured;
- the amount and the duration are within the platform's caps, when set: else 422. A cap set
  to an invalid value is not "no cap": 503 not_configured, like a missing TTL;
- the platform's take rate (settings `platform_take_rate_bps`, default 1500) is valid when
  set: else 503 not_configured, never a fee of 0. It is read before any write, and the pro's
  rate (settings `platform_fee_tiers_enabled`, `pro_fee_tiers`) is stored on the quote;
- the rate the app showed the pro (`fee_rate_bps`), when it sent one, is that rate: else 409
  fee_rate_changed, which carries the rate now (#884).
Then, in the caller's transaction: the quote (pending, expires_at = now + TTL), the dispatch
marked quoted, and the first quote moves the request from finding_pro to quote_ready (SYSTEM).
Once that commits, the customer gets a new quote push (#55); a push that cannot be queued is
logged, never undone.
The amount is the pro's own price in cents, stored as given. The take rate the pro pays is
fixed on the quote when it is created (#611: PlatformFeeService.rate_for, the flat take rate
while the fee tiers' switch is off), and the response shows the pro what they will receive: the
amount split at that rate by app.money.split_amount (#246). The split itself is not stored: the
job freezes it at payment (#58, #61), with the same function and the quote's own rate.
The rate is read once: the value compared with what the app showed is the value stored. So a
change by staff (#716) at the same moment needs no lock: the quote keeps the rate it was checked
against, or it is refused, and is never stored at a rate the pro did not see. An app built
before #884 sends no rate, and its quote is fixed at the rate now, unchecked.

The customer reads the quotes of their own request (else 404, the same body as the request
itself) while it shows the quote screen (quote_ready, and accepted while the payment is
pending: docs/glossary.md); any other status lists nothing. Listed: the accepted quote and the
pending ones before their expires_at, whether or not the expiry worker (#51) has marked them,
of the pros who can still be hired (approved, payouts enabled: the pros who receive requests).
Contacts stay hidden before payment, so the scope and the approach note are redacted
(app.redaction): the pro's own email and phone first, then every pattern. The stored texts are
unchanged. The customer never sees the pro's payout or the platform's fee. The pro's public
name goes through the same check and is withheld (null) when it shows a contact (#194).

The customer reads the public profile of the pro behind one of those quotes (#53) only while
the list shows that quote, with the same reads and the same pro filter; else 404, the same body
as the request itself. The shown quotes are resolved before the asked-for id is looked at, so
every denial on a request does the same reads and loads nothing the list does not. The
accepted quote of a pro who can no longer be hired is not listed, so its profile is 404 too:
the acceptance's replay (below) is not the list. The bio is redacted like the scope; the
profile's creation shows as its month only.

The customer accepts one of those quotes. After their own request (else 404) and locking it,
then the quote (else 404, the same body, for a quote of another request), in this order:
- the request already accepted this very quote: 200 with it again, nothing written or logged
  (idempotent), even when its pro can no longer be hired. The repeat changes nothing, and the
  payment checks the pro again (#58, #61). Its pro card shows the pro's current verification;
- else, a new acceptance: the quote's pro can still be hired (approved, payouts enabled): else
  409 quote_not_acceptable;
- the request is quote_ready, and the quote pending before its expires_at: else 409
  quote_not_acceptable. One accepted quote per request: the request lock serializes them.
Then, in one transaction: the quote accepted, and the request quote_ready -> accepted through
its state machine (CUSTOMER). The other quotes stay pending: after a failed payment the customer
may pick another (#61), and rejecting them belongs to the payment's success. No money moves
here: the payment attaches to this step (#58), and the job is created once it succeeds (#61).
Once that commits, the quote's pro gets a quote accepted push (#55) that opens their home
(#338); the repeat sends none. A push that cannot be queued is logged, never undone.

Logs carry ids only: never the scope or approach text, or the amount.

The payment (#58) reads the accepted quote through QuoteReader: its ids, price and status
under its row lock, after the request's (ADR 0003: a module reaches a quote through this
service, never the repository).
"""

import asyncio
import logging
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy import Subquery
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import NotFoundError
from app.modules.dispatch.service import DispatchService
from app.modules.fees.service import PlatformFeeService
from app.modules.jobs.service import SYSTEM
from app.modules.notifications.events import push_new_quote, push_quote_accepted
from app.modules.pros.service import ProCard, ProService
from app.modules.quotes.errors import (
    FeeRateChangedError,
    NotQuotableError,
    QuoteExistsError,
    QuoteNotAcceptableError,
    QuoteOutOfBoundsError,
)
from app.modules.quotes.models import Quote

# Re-exported: other modules name a quote's status through this module (ADR 0003).
from app.modules.quotes.models import QuoteStatus as QuoteStatus
from app.modules.quotes.repository import QuoteRepository
from app.modules.quotes.schemas import (
    CustomerQuote,
    CustomerQuoteList,
    ProPublicProfile,
    QuoteCreate,
    QuoteOut,
    QuotePro,
)
from app.modules.requests.service import CustomerRequestReader
from app.modules.requests.state_machine import RequestStateMachine, RequestStatus
from app.modules.reviews.ratings import ProRatings
from app.modules.settings.errors import SettingMalformedError, SettingNotConfiguredError
from app.modules.settings.service import QUOTE_TTL_HOURS, SettingsService
from app.modules.users.service import UserService
from app.modules.users.types import ContactPoints, UserAccount
from app.money import split_amount
from app.queue import JobQueue
from app.redaction import KnownValues, redact_text

logger = logging.getLogger(__name__)

_OPEN_FOR_QUOTES: Final = frozenset({RequestStatus.FINDING_PRO, RequestStatus.QUOTE_READY})
# Where the customer sees the quote screen: "accepted" keeps it while the payment is pending.
_QUOTE_SCREEN: Final = frozenset({RequestStatus.QUOTE_READY, RequestStatus.ACCEPTED})


class QuoteService:
    def __init__(
        self,
        session: AsyncSession,
        queue: JobQueue,
        enqueue_timeout_seconds: float,
        review_publish_after: timedelta,
    ) -> None:
        """`review_publish_after`: REVIEW_PUBLISH_AFTER_DAYS, for the pros' ratings (#78)."""
        self._session = session
        self._queue = queue
        self._enqueue_timeout = enqueue_timeout_seconds
        self._quotes = QuoteRepository(session)
        self._dispatches = DispatchService(session, review_publish_after)
        self._ratings = ProRatings(session, review_publish_after)
        self._requests = RequestStateMachine(session)
        self._settings = SettingsService(session)
        self._fees = PlatformFeeService(session)
        self._pros = ProService(session)
        self._customer_requests = CustomerRequestReader(session)
        self._users = UserService(session)

    async def submit(
        self, user: UserAccount, dispatch_id: uuid.UUID, data: QuoteCreate
    ) -> QuoteOut:
        """Creates the pro's quote on a dispatched request and commits (see the module doc)."""
        pro_id = await self._pros.get_profile_id_for_user(user.id)
        found = await self._dispatches.pro_dispatch(dispatch_id, pro_id) if pro_id else None
        if pro_id is None or found is None:
            raise NotFoundError
        request = await self._requests.lock(found.request_id)
        # Read again under the request's lock: what another quote may have changed meanwhile.
        dispatch = await self._dispatches.pro_dispatch(dispatch_id, pro_id)
        if request is None or dispatch is None:  # pragma: no cover - foreign keys hold them
            raise NotFoundError
        if await self._quotes.exists_for(request.id, pro_id):
            raise QuoteExistsError
        if not dispatch.active or request.status not in _OPEN_FOR_QUOTES:
            raise NotQuotableError
        ttl_hours = await self._settings.quote_ttl_hours()
        if ttl_hours is None:
            # Logged by the settings service (setting_invalid, the key only).
            logger.error("quote_not_configured", extra={"key": QUOTE_TTL_HOURS})
            raise SettingNotConfiguredError
        await self._check_caps(data)
        take_rate_bps = await self._take_rate_bps(pro_id)
        if data.fee_rate_bps is not None and data.fee_rate_bps != take_rate_bps:
            raise FeeRateChangedError(take_rate_bps)

        now = datetime.now(UTC)
        savepoint = await self._session.begin_nested()
        try:
            quote = await self._quotes.add(
                Quote(
                    request_id=request.id,
                    pro_id=pro_id,
                    amount_cents=data.amount_cents,
                    take_rate_bps=take_rate_bps,
                    scope=data.scope,
                    approach=data.approach,
                    duration_minutes=data.duration_minutes,
                    proposed_start_at=data.proposed_start_at,
                    expires_at=now + timedelta(hours=ttl_hours),
                )
            )
        except IntegrityError:
            # UNIQUE (request_id, pro_id): the backstop behind exists_for.
            await savepoint.rollback()
            raise QuoteExistsError from None
        await savepoint.commit()
        if not await self._dispatches.mark_quoted(dispatch.id, now):
            raise NotQuotableError  # pragma: no cover - checked above, under the request lock
        first = request.status is RequestStatus.FINDING_PRO
        if first:
            await self._requests.transition(request.id, RequestStatus.QUOTE_READY, SYSTEM)
        await self._session.commit()
        logger.info(
            "quote_submitted",
            extra={
                "quote_id": str(quote.id),
                "dispatch_id": str(dispatch.id),
                "service_request_id": str(request.id),
                "pro_id": str(pro_id),
                "first_quote": first,
            },
        )
        await push_new_quote(
            self._queue,
            customer_id=request.customer_id,
            quote_id=quote.id,
            request_id=request.id,
            public_code=request.public_code,
            timeout_seconds=self._enqueue_timeout,
        )
        return _for_pro(quote, take_rate_bps)

    async def list_for_customer(
        self, user: UserAccount, request_id: uuid.UUID
    ) -> CustomerQuoteList:
        """The quotes the customer compares on their own request (see the module doc). One
        query each for the request, its quotes, the pros, their names and their contact
        points, whatever the count."""
        quotes = await self._listed(user, request_id)
        return CustomerQuoteList(items=await self._for_customer(quotes, hireable_only=True))

    async def pro_profile(
        self, user: UserAccount, request_id: uuid.UUID, quote_id: uuid.UUID
    ) -> ProPublicProfile:
        """The public profile of the pro behind a quote the list shows now (see the module
        doc); else 404. The shown quotes come first, with the list's own reads (the request,
        its quotes, the cards of their pros who can still be hired), and the candidate is
        matched among them: a denial costs the same reads whether the id is unknown, another
        request's, expired, withdrawn or a hidden pro's, and loads nothing past the cards.
        For a shown quote, one query more each for the bio with the category ids, the
        categories and the pro's contact points."""
        quotes = await self._listed(user, request_id)
        cards = await self._pros.hireable_cards({quote.pro_id for quote in quotes})
        shown = {quote.id: cards[quote.pro_id] for quote in quotes if quote.pro_id in cards}
        card = shown.get(quote_id)
        details = await self._pros.details_of(card) if card else None
        if card is None or details is None:
            raise NotFoundError
        rating = (await self._ratings.of({card.pro_id: card.user_id}))[card.pro_id]
        # The pro's own details, for the known-value pass only: never logged or returned.
        contact = (await self._users.contact_points({card.user_id})).get(card.user_id)
        return ProPublicProfile(
            id=card.pro_id,
            name=card.name,
            rating_avg=rating.text,
            rating_count=rating.count,
            jobs_count=rating.jobs_completed,
            years_of_experience=card.years_of_experience,
            verified=card.verified,
            bio=None if details.bio is None else redact_text(details.bio, _known(contact)).text,
            categories=details.categories,
            member_since=details.created_at.astimezone(UTC).date().replace(day=1),
        )

    async def accept(
        self, user: UserAccount, request_id: uuid.UUID, quote_id: uuid.UUID
    ) -> CustomerQuote:
        """Accepts the customer's quote and commits; idempotent (see the module doc)."""
        await self._customer_requests.own_status(user, request_id)
        request = await self._requests.lock(request_id)
        # Under the request's lock: what another acceptance may have changed meanwhile.
        quote = await self._quotes.get_of_request_for_update(quote_id, request_id)
        if request is None:  # pragma: no cover - own_status found it; requests are never deleted
            raise NotFoundError
        if quote is None:
            raise NotFoundError
        if request.status is RequestStatus.ACCEPTED and quote.status is QuoteStatus.ACCEPTED:
            # The repeat of a completed acceptance, before the eligibility of a new one.
            replayed = await self._for_customer([quote], hireable_only=False)
            if not replayed:  # pragma: no cover - quotes.pro_id is a foreign key
                raise NotFoundError
            [item] = replayed
            return item
        cards = await self._pros.hireable_cards({quote.pro_id})
        card = cards.get(quote.pro_id)
        if card is None:
            raise QuoteNotAcceptableError  # the pro can no longer be hired
        [item] = await self._present([quote], cards)
        if (
            request.status is not RequestStatus.QUOTE_READY
            or quote.status is not QuoteStatus.PENDING
            or quote.expires_at <= datetime.now(UTC)
        ):
            raise QuoteNotAcceptableError
        if not await self._quotes.mark_accepted(quote.id):
            raise QuoteNotAcceptableError  # pragma: no cover - checked above, under the locks
        await self._requests.transition(request.id, RequestStatus.ACCEPTED, user)
        await self._session.commit()
        ids = {
            "quote_id": str(quote.id),
            "service_request_id": str(request.id),
            "pro_id": str(quote.pro_id),
        }
        logger.info("quote_accepted", extra=ids)
        await push_quote_accepted(
            self._queue,
            pro_user_id=card.user_id,
            quote_id=quote.id,
            public_code=request.public_code,
            timeout_seconds=self._enqueue_timeout,
        )
        return item.model_copy(update={"status": QuoteStatus.ACCEPTED})

    async def _listed(self, user: UserAccount, request_id: uuid.UUID) -> list[Quote]:
        """The quotes the list may show on the caller's own request (else 404), before the pro
        filter: none outside the quote screen."""
        status = await self._customer_requests.own_status(user, request_id)
        if status not in _QUOTE_SCREEN:
            return []
        return await self._quotes.open_of_request(request_id, datetime.now(UTC))

    async def _for_customer(
        self, quotes: list[Quote], *, hireable_only: bool
    ) -> list[CustomerQuote]:
        """The quotes as their customer sees them, in the given order; with `hireable_only`,
        leaving out those whose pro can no longer be hired. One query each for the pros, their
        names and their contact points, whatever the count."""
        pro_ids = {quote.pro_id for quote in quotes}
        cards = await (
            self._pros.hireable_cards(pro_ids) if hireable_only else self._pros.cards(pro_ids)
        )
        return await self._present(quotes, cards)

    async def _present(
        self, quotes: list[Quote], cards: Mapping[uuid.UUID, ProCard]
    ) -> list[CustomerQuote]:
        """The quotes as their customer sees them, in the given order, leaving out those whose
        pro has no card in `cards`. One query for the pros' contact points, two for their
        ratings (reviews.ratings)."""
        # The pros' own details, for the known-value pass only: never logged or returned.
        contacts = await self._users.contact_points({card.user_id for card in cards.values()})
        ratings = await self._ratings.of({card.pro_id: card.user_id for card in cards.values()})
        shown = [quote for quote in quotes if quote.pro_id in cards]
        # The whole page's pro text in a worker thread (#528): the event loop serves other calls
        # meanwhile.
        texts = await asyncio.to_thread(
            _redact_quote_texts,
            [
                (quote.scope, quote.approach, _known(contacts.get(cards[quote.pro_id].user_id)))
                for quote in shown
            ],
        )
        items: list[CustomerQuote] = []
        for quote, (scope, approach) in zip(shown, texts, strict=True):
            card = cards[quote.pro_id]
            items.append(
                CustomerQuote(
                    id=quote.id,
                    amount_cents=quote.amount_cents,
                    scope=scope,
                    approach=approach,
                    duration_minutes=quote.duration_minutes,
                    proposed_start_at=quote.proposed_start_at,
                    expires_at=quote.expires_at,
                    status=quote.status,
                    created_at=quote.created_at,
                    pro=QuotePro(
                        id=card.pro_id,
                        name=card.name,
                        pro_deleted=card.deleted,
                        rating_avg=ratings[card.pro_id].text,
                        rating_count=ratings[card.pro_id].count,
                        jobs_count=ratings[card.pro_id].jobs_completed,
                        years_of_experience=card.years_of_experience,
                        verified=card.verified,
                    ),
                )
            )
        return items

    async def _check_caps(self, data: QuoteCreate) -> None:
        try:
            max_amount = await self._settings.quote_max_amount_cents()
            max_duration = await self._settings.quote_max_duration_minutes()
        except SettingMalformedError as error:
            # Logged by the settings service too (setting_invalid, the key only).
            logger.error("quote_not_configured", extra={"key": error.key})
            raise
        if (max_amount is not None and data.amount_cents > max_amount) or (
            max_duration is not None and data.duration_minutes > max_duration
        ):
            raise QuoteOutOfBoundsError

    async def _take_rate_bps(self, pro_id: uuid.UUID) -> int:
        try:
            return await self._fees.rate_for(pro_id)
        except SettingMalformedError as error:
            # Logged by the settings service too (setting_invalid, the key only).
            logger.error("quote_not_configured", extra={"key": error.key})
            raise


def _for_pro(quote: Quote, take_rate_bps: int) -> QuoteOut:
    """The pro's own quote, unmasked, with what they will receive at `take_rate_bps`."""
    split = split_amount(quote.amount_cents, take_rate_bps)
    return QuoteOut(
        id=quote.id,
        amount_cents=quote.amount_cents,
        scope=quote.scope,
        approach=quote.approach,
        duration_minutes=quote.duration_minutes,
        proposed_start_at=quote.proposed_start_at,
        expires_at=quote.expires_at,
        status=quote.status,
        created_at=quote.created_at,
        pro_payout_cents=split.pro_payout_cents,
        platform_fee_cents=split.platform_fee_cents,
    )


def _redact_quote_texts(
    page: Sequence[tuple[str, str | None, KnownValues]],
) -> list[tuple[str, str | None]]:
    """Each quote's scope and approach redacted, in order; pure CPU, run in a worker thread
    (#528)."""
    return [
        (
            redact_text(scope, known).text,
            None if approach is None else redact_text(approach, known).text,
        )
        for scope, approach, known in page
    ]


def _known(contact: ContactPoints | None) -> KnownValues:
    """The pro's own email and phone, masked before the patterns run (app.redaction)."""
    return KnownValues(
        emails=(contact.email,) if contact else (),
        phones=(contact.phone,) if contact and contact.phone else (),
    )


@dataclass(frozen=True)
class LockedQuote:
    """A quote as the payment (#58) reads it under its row lock: ids, the price, the status and
    the take rate fixed on it (#611). Never the scope, the approach or the pro's payout."""

    id: uuid.UUID
    request_id: uuid.UUID
    pro_id: uuid.UUID
    amount_cents: int
    accepted: bool  # the request's accepted quote (status accepted)
    # The rate fixed when the quote was created (#611); None on a quote that has none: the
    # payment then reads the current setting, as before.
    take_rate_bps: int | None


@dataclass(frozen=True)
class StaffQuote:
    """A quote as staff read it in the request card (#81): who, how much, when and its
    status. Never the scope or the approach, which are the pro's free text."""

    id: uuid.UUID
    pro_id: uuid.UUID
    amount_cents: int
    status: QuoteStatus
    proposed_start_at: datetime
    created_at: datetime


class QuoteReader:
    """A request's quote for other modules (ADR 0003): the payment (#58) reads the accepted
    one, locked; a job (#63) reads its quote's proposed start, its scheduled start; the
    operations queue (#81) reads a request's quotes for staff."""

    def __init__(self, session: AsyncSession) -> None:
        self._quotes = QuoteRepository(session)

    async def proposed_starts(self, quote_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, datetime]:
        """Each quote's proposed start, in one query: nothing else of the quote."""
        return dict(await self._quotes.proposed_starts(quote_ids))

    @staticmethod
    def starts() -> Subquery:
        """Each quote's id (`quote_id`) and proposed start (`start_at`), as a subquery: the
        pro's jobs are ordered and paged by their scheduled start (#63)."""
        return QuoteRepository.starts()

    @staticmethod
    def pending_by_request() -> Subquery:
        """Per request with a pending quote: `request_id`, how many (`pending`) and when the
        oldest was sent (`oldest_at`), as a subquery: the operations queue tells a request
        still waiting for a pro from one waiting for its customer (#81)."""
        return QuoteRepository.pending_by_request()

    async def of_request(self, request_id: uuid.UUID) -> list[StaffQuote]:
        """Every quote of the request for staff, newest first: the caller checks the reader."""
        return [
            StaffQuote(
                id=quote.id,
                pro_id=quote.pro_id,
                amount_cents=quote.amount_cents,
                status=quote.status,
                proposed_start_at=quote.proposed_start_at,
                created_at=quote.created_at,
            )
            for quote in await self._quotes.of_request(request_id)
        ]

    async def lock_of_request(
        self, quote_id: uuid.UUID, request_id: uuid.UUID
    ) -> LockedQuote | None:
        """The quote, locked until the transaction ends; None when it is not a quote of this
        request. Take the request's lock first (RequestStateMachine.lock), as acceptance
        does, so the two take turns."""
        quote = await self._quotes.get_of_request_for_update(quote_id, request_id)
        if quote is None:
            return None
        return LockedQuote(
            id=quote.id,
            request_id=quote.request_id,
            pro_id=quote.pro_id,
            amount_cents=quote.amount_cents,
            accepted=quote.status is QuoteStatus.ACCEPTED,
            take_rate_bps=quote.take_rate_bps,
        )


class QuoteSettlement:
    """What a payment's outcome (#61), or the customer's cancel of the request, does to a
    request's quotes, under the request's lock (the caller takes it first, through
    RequestStateMachine.lock). The caller owns the transaction: every method flushes and never
    commits."""

    def __init__(self, session: AsyncSession) -> None:
        self._quotes = QuoteRepository(session)

    async def reject_others(
        self, request_id: uuid.UUID, kept_quote_id: uuid.UUID
    ) -> tuple[uuid.UUID, ...]:
        """The payment succeeded: the request's other pending quotes are rejected (#189). The
        ids it rejected, in id order."""
        return tuple(await self._quotes.reject_pending_except(request_id, kept_quote_id))

    async def unaccept(self, quote_id: uuid.UUID, now: datetime) -> QuoteStatus | None:
        """The payment was canceled: the accepted quote goes back to pending while it is before
        its expires_at, else to expired. The new status; None when it was not accepted."""
        return await self._quotes.unaccept(quote_id, now)

    async def expire_pending(self, request_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
        """The customer cancelled the request before accepting a quote: every pending quote
        expires, due or not. The pros of the quotes it expired, in quote id order."""
        return tuple(pro_id for _, pro_id in await self._quotes.expire_pending(request_id))

    async def has_live(self, request_id: uuid.UUID) -> bool:
        """Whether the request still has a pending or an accepted quote, due or not: with none,
        nothing (the #51 sweep included) moves a quote_ready request on."""
        return await self._quotes.has_live(request_id)


@dataclass(frozen=True)
class RequestExpiry:
    """What expiring one request's due quotes did."""

    expired: tuple[uuid.UUID, ...]  # the quotes this call expired, in id order
    backed_out: bool  # the request moved from quote_ready back to finding_pro


class QuoteExpiryService:
    """Quote expiry (D9.4, #51 part 1), for the worker's sweep (quotes/tasks.py).

    A quote expires when its expires_at passes without a decision (docs/glossary.md): a pending
    quote whose expires_at is the sweep's `now` or earlier. Under the request's row lock (the one
    a quote's submission and acceptance take, so they take turns with the sweep), its due quotes
    become expired with a conditional update. An accepted quote never does: its payment is
    pending (#58, #61). Then a quote_ready request with no pending or accepted quote left backs
    out to finding_pro (SYSTEM), in the same transaction; a run that comes second finds it in
    finding_pro already. A request in any other status keeps it. The caller owns the transaction.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._quotes = QuoteRepository(session)
        self._requests = RequestStateMachine(session)

    async def requests_due(
        self, now: datetime, after: uuid.UUID | None, limit: int
    ) -> list[uuid.UUID]:
        """Up to `limit` requests with a quote due at `now`, by id, after `after`."""
        return await self._quotes.requests_with_due_quotes(now, after, limit)

    async def expire_request(self, request_id: uuid.UUID, now: datetime) -> RequestExpiry:
        """Expires the request's quotes due at `now` and backs the request out when none is
        left (see the class doc). Flushes and never commits."""
        request = await self._requests.lock(request_id)
        if request is None:  # pragma: no cover - a quote's foreign key keeps its request
            return RequestExpiry((), backed_out=False)
        expired = tuple(await self._quotes.expire_due(request_id, now))
        backed_out = request.status is RequestStatus.QUOTE_READY and not (
            await self._quotes.has_live(request_id)
        )
        if backed_out:
            await self._requests.transition(request_id, RequestStatus.FINDING_PRO, SYSTEM)
        return RequestExpiry(expired, backed_out)
