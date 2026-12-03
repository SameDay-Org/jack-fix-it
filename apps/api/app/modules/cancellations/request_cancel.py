"""A customer cancels their request before accepting a quote (Cesar, 2026-10-29: cancelling is
free until the pro's "On my way"; before a quote is accepted nothing was paid at all).

- Who: the request's customer (POST /v1/requests/{id}/cancel). Any other role is 403; another
  customer's request and an unknown id are the same 404, read before any lock, so nobody
  else's request row is ever locked here.
- When: received, reviewing, finding_pro or quote_ready. No payment exists yet, so there is no
  fee, no charge and no refund: nothing here reaches Stripe or the payments module.
- Refused with 409 `cancel_not_allowed`, the job cancel's code, and nothing written: a request
  with a job (its quote was accepted and paid: the message names POST /v1/jobs/{job_id}/cancel,
  where the fee rule lives), an accepted one whose payment is still open (the unpaid sweep,
  #297, reopens its quotes, and it can be cancelled again), and an expired one.
- Once: a request already cancelled (here, by staff, by the account's deletion, or with its
  job) answers the same 200 and writes and sends nothing.
- Atomic, under the request's row lock (the one dispatch, a manual assignment, quoting,
  acceptance and the quote sweep take, so each runs wholly before or after): the request moves
  to cancelled through RequestStateMachine (the customer as actor), a BDC hold is released
  (#82), its pending quotes expire, and its offers still open (sent, viewed) expire. A dispatch
  run, a sweep or a manual assignment that comes after finds it cancelled and sends nothing.
- After the commit: each pro whose offer or pending quote closed gets a request_cancelled push
  that opens their home (the opportunity answers 404 now). A push that cannot be queued is
  logged by notifications.events and never undoes the cancel.

Logs carry ids and counts only.
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.errors import NotFoundError
from app.modules.cancellations.errors import RequestCancelNotAllowedError
from app.modules.cancellations.schemas import RequestCancellationOut
from app.modules.dispatch.service import RequestOffers
from app.modules.jobs.service import JobScheduler
from app.modules.notifications.events import push_request_cancelled
from app.modules.pros.service import ProService
from app.modules.quotes.service import QuoteSettlement
from app.modules.requests.customer_status import REQUEST_CUSTOMER_STATUS
from app.modules.requests.queue import RequestQueueReader
from app.modules.requests.service import CustomerRequestReader
from app.modules.requests.state_machine import LockedRequest, RequestStateMachine, RequestStatus
from app.modules.users.types import UserAccount
from app.queue import JobQueue

logger = logging.getLogger(__name__)

# Before any quote is accepted: no payment exists.
CANCELLABLE: Final = frozenset(
    {
        RequestStatus.RECEIVED,
        RequestStatus.REVIEWING,
        RequestStatus.FINDING_PRO,
        RequestStatus.QUOTE_READY,
    }
)


@dataclass(frozen=True)
class RequestCancelConfig:
    enqueue_timeout_seconds: float

    @classmethod
    def from_settings(cls, settings: Settings) -> "RequestCancelConfig":
        return cls(enqueue_timeout_seconds=settings.job_enqueue_timeout_seconds)


@dataclass(frozen=True)
class _Told:
    """A pro to tell once the cancel commits: their user and the offer that closed."""

    pro_user_id: uuid.UUID
    dispatch_id: uuid.UUID


class RequestCancellationService:
    def __init__(self, session: AsyncSession, config: RequestCancelConfig) -> None:
        self._session = session
        self._config = config
        self._reader = CustomerRequestReader(session)
        self._machine = RequestStateMachine(session)
        self._holds = RequestQueueReader(session)
        self._quotes = QuoteSettlement(session)
        self._offers = RequestOffers(session)
        self._jobs = JobScheduler(session)
        self._pros = ProService(session)

    async def cancel(
        self, user: UserAccount, request_id: uuid.UUID, queue: JobQueue
    ) -> RequestCancellationOut:
        """The customer cancels their request (see the module doc). Ends every transaction it
        opens."""
        try:
            # The caller's own request first, unlocked: 404 for anyone else's, or none.
            await self._reader.own_status(user, request_id)
            locked = await self._machine.lock(request_id)
            if locked is None:  # pragma: no cover - requests are never deleted
                raise NotFoundError
            answer = _answer(locked)
            if locked.status is RequestStatus.CANCELLED:
                return answer
            if locked.status not in CANCELLABLE:
                raise await self._refusal(locked)
            told = await self._close(user, locked)
            await self._session.commit()
        finally:
            await self._session.rollback()
        logger.info(
            "request_cancelled_by_customer",
            extra={
                "service_request_id": str(locked.id),
                "from_status": str(locked.status),
                "pros_told": len(told),
            },
        )
        for pro in told:
            await push_request_cancelled(
                queue,
                pro_user_id=pro.pro_user_id,
                dispatch_id=pro.dispatch_id,
                public_code=locked.public_code,
                timeout_seconds=self._config.enqueue_timeout_seconds,
            )
        return answer

    async def _close(self, user: UserAccount, locked: LockedRequest) -> list[_Told]:
        """Every write of the cancel, under the request's lock; the pros to tell after it."""
        if locked.info_requested_at is not None:
            # #82: whatever moves a held request on releases the hold in the same transaction.
            held = await self._holds.lock(locked.id)
            if held is not None:
                await self._holds.hold(held, None)
        await self._machine.transition(locked.id, RequestStatus.CANCELLED, user)
        quoted = await self._quotes.expire_pending(locked.id)
        told: list[_Told] = []
        for offer in await self._offers.close(locked.id, quoted):
            pro_user_id = await self._pros.user_id_of(offer.pro_id)
            if pro_user_id is not None:
                told.append(_Told(pro_user_id, offer.dispatch_id))
        return told

    async def _refusal(self, locked: LockedRequest) -> RequestCancelNotAllowedError:
        """Why this request cannot be cancelled here (accepted or expired)."""
        if locked.status is not RequestStatus.ACCEPTED:
            return RequestCancelNotAllowedError.closed(locked.status.value)
        job_id = await self._jobs.job_id_of(locked.id)
        if job_id is None:
            return RequestCancelNotAllowedError.payment_open()
        return RequestCancelNotAllowedError.has_job(job_id)


def _answer(locked: LockedRequest) -> RequestCancellationOut:
    """What every cancel of the request answers once it is cancelled."""
    return RequestCancellationOut(
        request_id=locked.id,
        public_code=locked.public_code,
        request_status=RequestStatus.CANCELLED,
        customer_status=REQUEST_CUSTOMER_STATUS[RequestStatus.CANCELLED],
    )
