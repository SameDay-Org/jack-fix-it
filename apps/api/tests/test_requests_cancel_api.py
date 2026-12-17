"""POST /v1/requests/{id}/cancel: the customer cancels their request before accepting a quote
(Cesar, 2026-10-29: free until the pro's "On my way"; before a quote is accepted nothing was
paid). One test per acceptance criterion of the brief (handoffs/request-cancel-api.md), named
after it, then the edges around them."""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.stripe_payment_methods import get_stripe_payment_methods
from app.integrations.stripe_payments import get_stripe_payments
from app.integrations.stripe_refunds import get_stripe_refunds
from app.modules.cancellations.errors import CancelNotAllowedError, RequestCancelNotAllowedError
from app.modules.dispatch.models import DispatchStatus, RequestDispatch
from app.modules.dispatch.service import DispatchOutcome, DispatchService
from app.modules.jobs.models import JobStatus
from app.modules.payments.models import Payment, Refund
from app.modules.pros.models import ProProfile, ProVerificationStatus
from app.modules.quotes.models import Quote, QuoteStatus
from app.modules.requests.models import RequestOrigin, RequestStatus, ServiceRequest
from app.modules.users.models import User
from app.modules.users.types import UserRole
from tests.helpers import REVIEW_PUBLISH_AFTER, as_status_writer
from tests.job_world import (
    PRICE,
    JobWorld,
    Pro,
    build_world,
    headers_for,
    job_row,
    make_accepted_request,
    make_job,
    record_pushes,
)
from tests.test_requests_api import FakeStorage, RecordingQueue

NOW: Final = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
LATER: Final = datetime(2030, 1, 15, 14, 30, tzinfo=UTC)
OPEN: Final = (
    RequestStatus.RECEIVED,
    RequestStatus.REVIEWING,
    RequestStatus.FINDING_PRO,
    RequestStatus.QUOTE_READY,
)
NOT_FOUND: Final = {"error": {"code": "not_found", "message": "Resource not found."}}
FORBIDDEN: Final = {
    "error": {"code": "forbidden", "message": "You do not have access to this resource."}
}
CANCELLED_KEY: Final = "customerStatus.cancelled"


@dataclass(frozen=True)
class Made:
    """A request the test made, as plain values: the endpoint's commit expires ORM rows."""

    id: uuid.UUID
    public_code: str


@pytest.fixture
def queue(app: FastAPI) -> RecordingQueue:
    return record_pushes(app)


@pytest.fixture
async def world(app: FastAPI, db_session: AsyncSession) -> JobWorld:
    app.state.storage = FakeStorage()
    return await build_world(db_session)


class Tripwire:
    """A Stripe wrapper that records any use: the cancel must never reach one."""

    def __init__(self, calls: list[str], name: str) -> None:
        self._calls = calls
        self._name = name

    def __getattr__(self, attribute: str) -> Any:
        self._calls.append(f"{self._name}.{attribute}")
        raise AssertionError(f"{self._name}.{attribute} was used")


@pytest.fixture
def stripe_calls(app: FastAPI) -> list[str]:
    calls: list[str] = []

    def tripwire(name: str) -> Callable[[], Tripwire]:
        def provide() -> Tripwire:
            return Tripwire(calls, name)

        return provide

    app.dependency_overrides[get_stripe_payments] = tripwire("payments")
    app.dependency_overrides[get_stripe_refunds] = tripwire("refunds")
    app.dependency_overrides[get_stripe_payment_methods] = tripwire("payment_methods")
    return calls


async def open_request(
    session: AsyncSession,
    world: JobWorld,
    status: RequestStatus,
    *,
    held: bool = False,
) -> Made:
    """The customer's request in `status`, with a category (so dispatch could take it)."""
    request = ServiceRequest(
        customer_id=world.customer.id,
        address_id=world.address_id,
        category_id=world.category_id,
        description="Kitchen faucet drips",
        origin=RequestOrigin.APP,
        status=status,
        info_requested_at=NOW if held else None,
    )
    async with as_status_writer(session):  # the database guard (#163)
        session.add(request)
        await session.flush()
    await session.refresh(request)
    return Made(request.id, request.public_code)


async def offer(
    session: AsyncSession,
    request: Made,
    pro: Pro,
    status: DispatchStatus = DispatchStatus.SENT,
) -> uuid.UUID:
    dispatch = RequestDispatch(
        request_id=request.id, pro_id=pro.profile_id, status=status, sent_at=NOW
    )
    session.add(dispatch)
    await session.flush()
    return dispatch.id


async def quote(
    session: AsyncSession,
    request: Made,
    pro: Pro,
    status: QuoteStatus = QuoteStatus.PENDING,
) -> uuid.UUID:
    row = Quote(
        request_id=request.id,
        pro_id=pro.profile_id,
        amount_cents=PRICE,
        scope="Replace the cartridge",
        duration_minutes=60,
        proposed_start_at=LATER,
        expires_at=LATER,
        status=status,
    )
    session.add(row)
    await session.flush()
    return row.id


async def another_pro(session: AsyncSession) -> Pro:
    user = User(email=f"pro-{uuid.uuid4().hex[:8]}@x.com", password_hash="x", role=UserRole.PRO)
    session.add(user)
    await session.flush()
    profile = ProProfile(
        user_id=user.id,
        verification_status=ProVerificationStatus.APPROVED,
        payouts_enabled=True,
        years_of_experience=3,
    )
    session.add(profile)
    await session.flush()
    return Pro(user.id, headers_for(user.id, UserRole.PRO), profile.id)


async def cancel(
    client: httpx.AsyncClient, request_id: uuid.UUID, headers: dict[str, str]
) -> httpx.Response:
    return await client.post(f"/v1/requests/{request_id}/cancel", headers=headers)


def answer(request: Made) -> dict[str, str]:
    return {
        "request_id": str(request.id),
        "public_code": request.public_code,
        "request_status": "cancelled",
        "customer_status": CANCELLED_KEY,
    }


async def request_row(session: AsyncSession, request_id: uuid.UUID) -> ServiceRequest:
    statement = (
        select(ServiceRequest)
        .where(ServiceRequest.id == request_id)
        .execution_options(populate_existing=True)
    )
    return (await session.scalars(statement)).one()


async def dispatch_statuses(
    session: AsyncSession, request_id: uuid.UUID
) -> dict[uuid.UUID, tuple[DispatchStatus, datetime]]:
    statement = (
        select(RequestDispatch)
        .where(RequestDispatch.request_id == request_id)
        .execution_options(populate_existing=True)
    )
    return {row.id: (row.status, row.updated_at) for row in await session.scalars(statement)}


async def quote_statuses(
    session: AsyncSession, request_id: uuid.UUID
) -> dict[uuid.UUID, tuple[QuoteStatus, datetime]]:
    statement = (
        select(Quote)
        .where(Quote.request_id == request_id)
        .execution_options(populate_existing=True)
    )
    return {row.id: (row.status, row.updated_at) for row in await session.scalars(statement)}


def pushes(queue: RecordingQueue) -> list[tuple[object, ...]]:
    return [args for function, args in queue.jobs.values() if function == "send_push"]


def told(pro: Pro, dispatch_id: uuid.UUID, request: Made) -> tuple[object, ...]:
    """The push a pro gets when their offer closes: it opens their home."""
    return (
        str(pro.id),
        f"request_cancelled:{dispatch_id}",
        "push.request_cancelled.title",
        "push.request_cancelled.body",
        {"public_code": request.public_code},
        "/",
    )


async def snapshot(session: AsyncSession, request_id: uuid.UUID) -> tuple[object, ...]:
    """Everything a cancel may write about the request, timestamps included."""
    row = await request_row(session, request_id)
    return (
        row.status,
        row.updated_at,
        row.info_requested_at,
        await dispatch_statuses(session, request_id),
        await quote_statuses(session, request_id),
    )


# --- The six acceptance criteria -----------------------------------------------------------


@pytest.mark.parametrize("status", OPEN, ids=[status.value for status in OPEN])
async def test_criterion_1_a_request_in_each_allowed_state_is_cancelled_with_200(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
    status: RequestStatus,
) -> None:
    """Received, reviewing, finding_pro and quote_ready: 200, the request cancelled, and the
    customer's own read shows it cancelled."""
    request = await open_request(db_session, world, status)
    await db_session.commit()

    response = await cancel(db_client, request.id, world.customer.headers)

    assert response.status_code == 200, response.text
    assert response.json() == answer(request)
    assert response.headers["Cache-Control"] == "no-store"
    assert (await request_row(db_session, request.id)).status is RequestStatus.CANCELLED
    read = await db_client.get(f"/v1/requests/{request.id}", headers=world.customer.headers)
    assert read.status_code == 200, read.text
    assert (read.json()["status"], read.json()["customer_status"]) == ("cancelled", CANCELLED_KEY)


async def test_criterion_2_a_request_with_a_job_is_refused_with_the_job_cancel_error(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
) -> None:
    """A quote accepted and paid: the job exists. 409 with the job cancel's code, pointing to
    the job's own cancel; the request, its quote and its job are unchanged, nobody is told."""
    job = await make_job(db_session, world, JobStatus.SCHEDULED)
    job_id, request_id = job.id, job.request_id
    await db_session.commit()
    before = await snapshot(db_session, request_id)

    response = await cancel(db_client, request_id, world.customer.headers)

    assert response.status_code == 409, response.text
    assert response.json() == {
        "error": {
            "code": "cancel_not_allowed",
            "message": (
                f"This request has a booked job: cancel the job with POST /v1/jobs/{job_id}/cancel."
            ),
        }
    }
    assert RequestCancelNotAllowedError.code == CancelNotAllowedError.code
    assert await snapshot(db_session, request_id) == before
    assert before[0] is RequestStatus.ACCEPTED
    assert (await job_row(db_session, job_id)).status is JobStatus.SCHEDULED
    assert queue.jobs == {}


STRANGER_CASES: Final = (
    RequestStatus.QUOTE_READY,
    RequestStatus.CANCELLED,
    RequestStatus.EXPIRED,
    RequestStatus.ACCEPTED,
)


@pytest.mark.parametrize("status", STRANGER_CASES, ids=[status.value for status in STRANGER_CASES])
async def test_criterion_3_a_second_customer_gets_404_and_nothing_changes(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
    status: RequestStatus,
) -> None:
    """Another customer's request answers 404, the body of an unknown id, whatever its status
    (accepted: with a job): a stranger never learns it, and nothing is cancelled, expired or
    sent."""
    if status is RequestStatus.ACCEPTED:
        request_id = (await make_job(db_session, world, JobStatus.SCHEDULED)).request_id
    else:
        request = await open_request(db_session, world, status)
        request_id = request.id
        if status is RequestStatus.QUOTE_READY:
            await offer(db_session, request, world.pro)
            await offer(db_session, request, world.other_pro, DispatchStatus.QUOTED)
            await quote(db_session, request, world.other_pro)
    await db_session.commit()
    before = await snapshot(db_session, request_id)

    stranger = await cancel(db_client, request_id, world.other_customer.headers)
    unknown = await cancel(db_client, uuid.uuid4(), world.other_customer.headers)

    assert (stranger.status_code, stranger.json()) == (404, NOT_FOUND)
    assert (unknown.status_code, unknown.json()) == (404, NOT_FOUND)
    assert await snapshot(db_session, request_id) == before
    assert before[0] is status
    assert queue.jobs == {}


async def test_criterion_4_a_second_cancel_returns_200_without_changing_anything(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
) -> None:
    """The second cancel answers the first's body and writes and sends nothing more."""
    request = await open_request(db_session, world, RequestStatus.QUOTE_READY)
    await offer(db_session, request, world.pro)
    await offer(db_session, request, world.other_pro, DispatchStatus.QUOTED)
    await quote(db_session, request, world.other_pro)
    await db_session.commit()

    first = await cancel(db_client, request.id, world.customer.headers)
    after_first = await snapshot(db_session, request.id)
    jobs_after_first = dict(queue.jobs)
    second = await cancel(db_client, request.id, world.customer.headers)

    assert (first.status_code, second.status_code) == (200, 200), second.text
    assert second.json() == first.json() == answer(request)
    assert await snapshot(db_session, request.id) == after_first
    assert queue.jobs == jobs_after_first
    assert len(pushes(queue)) == 2  # the first cancel's, once


async def test_criterion_5_no_payment_or_refund_call_is_made(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
    stripe_calls: list[str],
) -> None:
    """Free: no Stripe wrapper is touched, no payment or refund row is written, and the only
    work queued is the pros' pushes (no refund task)."""
    request = await open_request(db_session, world, RequestStatus.QUOTE_READY)
    await offer(db_session, request, world.other_pro, DispatchStatus.QUOTED)
    await quote(db_session, request, world.other_pro)
    await db_session.commit()
    payments = await db_session.scalar(select(func.count()).select_from(Payment))
    refunds = await db_session.scalar(select(func.count()).select_from(Refund))

    response = await cancel(db_client, request.id, world.customer.headers)

    assert response.status_code == 200, response.text
    assert stripe_calls == []
    assert await db_session.scalar(select(func.count()).select_from(Payment)) == payments
    assert await db_session.scalar(select(func.count()).select_from(Refund)) == refunds
    assert {function for function, _ in queue.jobs.values()} == {"send_push"}
    assert "fee_cents" not in response.json()
    assert "refund_cents" not in response.json()


async def test_criterion_6_pros_offered_the_request_no_longer_see_it_as_an_opportunity(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
) -> None:
    """The open offers (sent, viewed) and the pending quotes expire: the request leaves the
    pros' opportunities (list and detail), and each of those pros is told once, opening their
    home. A pro who declined, or whose quote is no longer pending, is left as they are."""
    third, fourth = await another_pro(db_session), await another_pro(db_session)
    request = await open_request(db_session, world, RequestStatus.QUOTE_READY)
    sent = await offer(db_session, request, world.pro)
    viewed = await offer(db_session, request, third, DispatchStatus.VIEWED)
    quoted = await offer(db_session, request, world.other_pro, DispatchStatus.QUOTED)
    pending = await quote(db_session, request, world.other_pro)
    withdrawn_offer = await offer(db_session, request, fourth, DispatchStatus.QUOTED)
    withdrawn = await quote(db_session, request, fourth, QuoteStatus.WITHDRAWN)
    await db_session.commit()
    base = "/v1/pros/me/opportunities"
    listed = await db_client.get(base, headers=world.pro.headers)
    assert [item["dispatch_id"] for item in listed.json()["items"]] == [str(sent)]

    response = await cancel(db_client, request.id, world.customer.headers)

    assert response.status_code == 200, response.text
    for pro, dispatch in ((world.pro, sent), (third, viewed)):
        page = await db_client.get(base, headers=pro.headers)
        assert (page.status_code, page.json()["items"]) == (200, [])
        detail = await db_client.get(f"{base}/{dispatch}", headers=pro.headers)
        assert (detail.status_code, detail.json()) == (404, NOT_FOUND)
    dispatches = await dispatch_statuses(db_session, request.id)
    assert {key: status for key, (status, _) in dispatches.items()} == {
        sent: DispatchStatus.EXPIRED,
        viewed: DispatchStatus.EXPIRED,
        quoted: DispatchStatus.QUOTED,
        withdrawn_offer: DispatchStatus.QUOTED,
    }
    quotes = await quote_statuses(db_session, request.id)
    assert {key: status for key, (status, _) in quotes.items()} == {
        pending: QuoteStatus.EXPIRED,
        withdrawn: QuoteStatus.WITHDRAWN,
    }
    assert sorted(pushes(queue), key=str) == sorted(
        [
            told(world.pro, sent, request),
            told(third, viewed, request),
            told(world.other_pro, quoted, request),
        ],
        key=str,
    )


# --- Around the criteria -----------------------------------------------------------------


async def test_a_dispatch_run_after_the_cancel_sends_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
) -> None:
    """Dispatch stops: a run queued before the cancel finds the request cancelled under its
    lock and offers it to nobody."""
    request = await open_request(db_session, world, RequestStatus.RECEIVED)
    await db_session.commit()

    response = await cancel(db_client, request.id, world.customer.headers)
    result = await DispatchService(db_session, REVIEW_PUBLISH_AFTER).dispatch(request.id)

    assert response.status_code == 200, response.text
    assert (result.outcome, result.new) == (DispatchOutcome.NOT_DISPATCHABLE, ())
    assert await dispatch_statuses(db_session, request.id) == {}


async def test_a_held_request_is_released_with_the_cancel(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
) -> None:
    """#82: whatever moves a request the BDC holds on releases the hold in the same
    transaction."""
    request = await open_request(db_session, world, RequestStatus.REVIEWING, held=True)
    await db_session.commit()

    response = await cancel(db_client, request.id, world.customer.headers)

    assert response.status_code == 200, response.text
    row = await request_row(db_session, request.id)
    assert (row.status, row.info_requested_at) == (RequestStatus.CANCELLED, None)


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (
            RequestStatus.ACCEPTED,
            "A quote on this request was accepted and its payment is in progress: the request "
            "can no longer be cancelled.",
        ),
        (RequestStatus.EXPIRED, "This request can no longer be cancelled: it is expired."),
    ],
    ids=["accepted_without_a_job", "expired"],
)
async def test_an_accepted_request_still_paying_or_an_expired_one_is_refused(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
    status: RequestStatus,
    message: str,
) -> None:
    if status is RequestStatus.ACCEPTED:
        accepted, _ = await make_accepted_request(db_session, world, world.pro)
        await db_session.refresh(accepted)
        request = Made(accepted.id, accepted.public_code)
    else:
        request = await open_request(db_session, world, status)
    await db_session.commit()
    before = await snapshot(db_session, request.id)

    response = await cancel(db_client, request.id, world.customer.headers)

    assert response.status_code == 409, response.text
    assert response.json() == {"error": {"code": "cancel_not_allowed", "message": message}}
    assert await snapshot(db_session, request.id) == before
    assert queue.jobs == {}


async def test_a_request_cancelled_elsewhere_answers_the_same_200(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
) -> None:
    """Cancelled by staff, by the account's deletion or with its job: the same answer, and
    nothing written or sent."""
    request = await open_request(db_session, world, RequestStatus.CANCELLED)
    await offer(db_session, request, world.pro, DispatchStatus.EXPIRED)
    await db_session.commit()
    before = await snapshot(db_session, request.id)

    response = await cancel(db_client, request.id, world.customer.headers)

    assert (response.status_code, response.json()) == (200, answer(request))
    assert await snapshot(db_session, request.id) == before
    assert queue.jobs == {}


@pytest.mark.parametrize("who", ["pro", "agent", "admin"])
async def test_only_customers_cancel_requests(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
    who: str,
) -> None:
    request = await open_request(db_session, world, RequestStatus.FINDING_PRO)
    await offer(db_session, request, world.pro)
    await db_session.commit()
    before = await snapshot(db_session, request.id)

    response = await cancel(db_client, request.id, getattr(world, who).headers)

    assert (response.status_code, response.json()) == (403, FORBIDDEN)
    assert await snapshot(db_session, request.id) == before
    assert queue.jobs == {}


async def test_the_cancel_logs_ids_and_counts_only(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
    caplog: pytest.LogCaptureFixture,
) -> None:
    request = await open_request(db_session, world, RequestStatus.FINDING_PRO)
    await offer(db_session, request, world.pro)
    await db_session.commit()

    with caplog.at_level(logging.INFO):
        response = await cancel(db_client, request.id, world.customer.headers)

    assert response.status_code == 200, response.text
    [record] = [r for r in caplog.records if r.message == "request_cancelled_by_customer"]
    logged = vars(record)
    assert (logged["service_request_id"], logged["from_status"], logged["pros_told"]) == (
        str(request.id),
        "finding_pro",
        1,
    )
    assert request.public_code not in caplog.text
    assert "Kitchen faucet drips" not in caplog.text
