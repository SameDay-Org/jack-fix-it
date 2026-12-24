import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse
from app.integrations.stripe_payments import StripePayments, get_stripe_payments
from app.middleware import NoStoreRoute
from app.modules.auth.permissions import CustomerUser
from app.modules.payments.schemas import JobTransferOut, PaymentCreate, PaymentSheetOut
from app.modules.payments.service import PaymentsConfig, PaymentService
from app.modules.payments.transfer_reader import TransferReader
from app.modules.staff.permissions import MoneyStaff
from app.rate_limit import RateLimiter, enforce_limit, get_rate_limiter

# A customer's checkout (#61). Its answer carries a live CustomerSession credential (#253):
# no HTTP cache may keep it, nor any error of the route.
router = APIRouter(prefix="/requests", tags=["payments"], route_class=NoStoreRoute)
# Admins and the agents with financial_actions (#724): a job's transfer to its pro, read-only
# (#68). Never stored by a cache.
staff_router = APIRouter(
    prefix="/admin/jobs/{job_id}/transfer", tags=["payments"], route_class=NoStoreRoute
)


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


def get_payment_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    stripe: Annotated[StripePayments | None, Depends(get_stripe_payments)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> PaymentService:
    return PaymentService(session, stripe, PaymentsConfig.from_settings(settings))


async def limit_payment_sheets(
    user: CustomerUser,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """PAYMENT_SHEET_LIMIT sheets per customer per PAYMENT_SHEET_WINDOW_SECONDS (#525): each
    one reads the PaymentIntent and creates a CustomerSession at Stripe."""
    await enforce_limit(
        limiter,
        "payment_sheet",
        str(user.id),
        limit=settings.payment_sheet_limit,
        window_seconds=settings.payment_sheet_window_seconds,
        timeout_seconds=settings.rate_limit_timeout_seconds,
    )


@router.post(
    "/{request_id}/quotes/{quote_id}/payment",
    status_code=status.HTTP_200_OK,
    response_model=PaymentSheetOut,
    summary="Pay for the quote I accepted",
    dependencies=[Depends(limit_payment_sheets)],
    responses={
        status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
        status.HTTP_403_FORBIDDEN: _error("forbidden: only customers pay for quotes."),
        status.HTTP_404_NOT_FOUND: _error(
            "not_found: no request of the caller with this id, or no quote with this id on it."
        ),
        status.HTTP_409_CONFLICT: _error(
            "payment_not_available: the request is not accepted or this quote is not its "
            "accepted one, or the payment already succeeded (the job exists or is being "
            "created) or its PaymentIntent is closed; pro_not_hireable: the quote's pro can no "
            "longer be hired (not approved, or payouts disabled). Nothing was created. "
            "payment_needs_review: an earlier PaymentIntent create never answered and Stripe "
            "may have forgotten it; support resolves the payment before another is created."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: a malformed id, or a field in the body: the amounts come from "
            "the accepted quote, never from the client."
        ),
        status.HTTP_429_TOO_MANY_REQUESTS: {
            **_error("rate_limited: too many payment sheets for this account; retry later."),
            "headers": {
                "Retry-After": {
                    "description": "Seconds until the current limit window ends.",
                    "schema": {"type": "integer"},
                }
            },
        },
        status.HTTP_502_BAD_GATEWAY: _error(
            "payments_error: Stripe refused the call; nothing changed, the payment can be "
            "asked for again."
        ),
        status.HTTP_503_SERVICE_UNAVAILABLE: _error(
            "not_configured: payments are not configured; payments_unavailable: Stripe is not "
            "reachable or asked to retry later; nothing changed, retry later."
        ),
    },
)
async def create_payment(
    request_id: uuid.UUID,
    quote_id: uuid.UUID,
    user: CustomerUser,
    payments: Annotated[PaymentService, Depends(get_payment_service)],
    body: Annotated[PaymentCreate | None, Body()] = None,
) -> PaymentSheetOut:
    """What the Payment Sheet needs to charge the customer for the quote they accepted: the
    PaymentIntent's client secret, the customer and a CustomerSession for it (the sheet lists
    the saved cards, never removes one or offers to save one; the ephemeral key is deprecated),
    the publishable
    key, and the amount, the tax and the total shown before paying. The amounts are the
    accepted quote's, computed on the server; the body takes no field. The first call creates
    the PaymentIntent; later calls return the same one (a new session each time), until
    the payment succeeds (then the job exists: 409). The pro is checked again on every call:
    one who can no longer be hired is a 409, and nothing is created."""
    return await payments.payment_sheet(user, request_id, quote_id)


def get_transfer_reader(session: Annotated[AsyncSession, Depends(get_session)]) -> TransferReader:
    return TransferReader(session)


@staff_router.get(
    "",
    response_model=JobTransferOut,
    summary="Read a job's transfer to its pro (staff)",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
        status.HTTP_403_FORBIDDEN: _error(
            "forbidden: only agents and admins. permission_required: an agent without "
            "financial_actions."
        ),
        status.HTTP_404_NOT_FOUND: _error("not_found: no job with this id."),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error("validation_error: a malformed id."),
    },
)
async def read_job_transfer(
    job_id: uuid.UUID,
    user: MoneyStaff,
    transfers: Annotated[TransferReader, Depends(get_transfer_reader)],
) -> JobTransferOut:
    """Any job's transfer to its pro, for admins and the agents with financial_actions: the
    amount (the pro's payout frozen at payment), the status, Stripe's transfer id once it is
    made, the attempts so far and the last error code. `transfer` is null until the job's
    first release, which follows its confirmation. A disputed job's is also in the dispute's
    detail, for any staff member. Read-only: nothing here releases, retries or reverses a
    transfer. Every read is recorded in the audit log."""
    return await transfers.staff_transfer(user, job_id)
