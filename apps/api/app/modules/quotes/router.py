import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse
from app.modules.auth.permissions import CustomerUser, ProUser
from app.modules.quotes.errors import QuoteConflictResponse
from app.modules.quotes.schemas import (
    CustomerQuote,
    CustomerQuoteList,
    ProPublicProfile,
    QuoteCreate,
    QuoteOut,
)
from app.modules.quotes.service import QuoteService
from app.modules.reviews.service import ReviewConfig
from app.money import BPS_DENOMINATOR
from app.queue import JobQueue, get_job_queue

router = APIRouter(prefix="/pros/me/opportunities", tags=["pros"])
# The customer's side: the quotes on their own requests (#188, #189).
customer_router = APIRouter(prefix="/requests", tags=["quotes"])


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


def get_quote_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    queue: Annotated[JobQueue, Depends(get_job_queue)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> QuoteService:
    return QuoteService(
        session,
        queue,
        settings.job_enqueue_timeout_seconds,
        ReviewConfig.from_settings(settings).publish_after,
    )


@router.post(
    "/{dispatch_id}/quote",
    status_code=status.HTTP_201_CREATED,
    response_model=QuoteOut,
    summary="Send a quote for one of my opportunities",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
        status.HTTP_403_FORBIDDEN: _error("forbidden: only pros send quotes."),
        status.HTTP_404_NOT_FOUND: _error("not_found: no opportunity of the caller with this id."),
        status.HTTP_409_CONFLICT: {
            "model": QuoteConflictResponse,
            "description": (
                "quote_exists: the caller already quoted this request; not_quotable: the "
                "opportunity was declined or expired, or the request is no longer open for quotes; "
                "fee_rate_changed: `fee_rate_bps` was sent and is not the caller's rate now, which "
                "this error alone carries. Nothing was stored: show the pro the new rate, and let "
                "them review the quote and send it again."
            ),
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: amount or duration not a positive integer or above the "
            "platform's cap, scope empty or too long, approach too long or with a NUL "
            "character, proposed_start_at not a future time with a time zone, fee_rate_bps not a "
            f"whole number from 0 to {BPS_DENOMINATOR} (null included), or a field the server sets "
            "(status, expires_at, pro or request)."
        ),
        status.HTTP_503_SERVICE_UNAVAILABLE: _error(
            "not_configured: quoting is not configured yet (the quote lifetime is not set, "
            "or a quote cap or the platform's take rate is set to an invalid value)."
        ),
    },
)
async def submit_quote(
    dispatch_id: uuid.UUID,
    data: QuoteCreate,
    user: ProUser,
    quotes: Annotated[QuoteService, Depends(get_quote_service)],
) -> QuoteOut:
    """A fixed-price quote: the price in cents, what it includes, optionally how the pro will
    do the job, the estimated duration and a proposed start. It expires after the platform's
    quote lifetime. The first quote on a request makes it Quote Ready for the customer. The
    response shows the pro what they will receive: the price minus the platform's fee. Send the
    rate the form showed them (`fee_rate_bps`), so a fee that changed meanwhile is theirs to
    review before the quote is stored."""
    return await quotes.submit(user, dispatch_id, data)


@customer_router.get(
    "/{request_id}/quotes",
    response_model=CustomerQuoteList,
    summary="Compare the quotes on one of my service requests",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
        status.HTTP_403_FORBIDDEN: _error("forbidden: only customers have service requests."),
        status.HTTP_404_NOT_FOUND: _error("not_found: no request of the caller with this id."),
    },
)
async def list_request_quotes(
    request_id: uuid.UUID,
    user: CustomerUser,
    quotes: Annotated[QuoteService, Depends(get_quote_service)],
) -> CustomerQuoteList:
    """The quotes the customer can choose from: the pending ones not yet expired, and the
    accepted one while the payment is pending. Empty until the request is Quote Ready, and
    once it is closed. Each shows the price, what it includes and how the pro will do the job
    (contact details masked), the duration, the proposed start, when it expires, and the pro's
    public card."""
    return await quotes.list_for_customer(user, request_id)


@customer_router.get(
    "/{request_id}/quotes/{quote_id}/pro",
    response_model=ProPublicProfile,
    summary="See the public profile of the pro behind a quote",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
        status.HTTP_403_FORBIDDEN: _error("forbidden: only customers see the pros who quoted."),
        status.HTTP_404_NOT_FOUND: _error(
            "not_found: no request of the caller with this id, or the quotes listed on it now "
            "do not include this one (another request's, expired, withdrawn or rejected, the "
            "request off the quote screen, or a pro who can no longer be hired)."
        ),
    },
)
async def get_quote_pro(
    request_id: uuid.UUID,
    quote_id: uuid.UUID,
    user: CustomerUser,
    quotes: Annotated[QuoteService, Depends(get_quote_service)],
) -> ProPublicProfile:
    """The pro behind one of the quotes the customer can choose from, as the comparison list
    shows them, plus their bio (contact details masked), their active categories and the month
    they joined. Available exactly while the list shows the quote. Never a contact, a document,
    the photo, the service areas or payout details: contacts stay hidden before payment."""
    return await quotes.pro_profile(user, request_id, quote_id)


@customer_router.post(
    "/{request_id}/quotes/{quote_id}/accept",
    status_code=status.HTTP_200_OK,
    response_model=CustomerQuote,
    summary="Accept a quote on one of my service requests",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
        status.HTTP_403_FORBIDDEN: _error("forbidden: only customers accept quotes."),
        status.HTTP_404_NOT_FOUND: _error(
            "not_found: no request of the caller with this id, or no quote with this id on it."
        ),
        status.HTTP_409_CONFLICT: _error(
            "quote_not_acceptable, for a new acceptance only: its pro can no longer be hired; "
            "the request already accepted another quote or is not Quote Ready; or the quote was "
            "rejected, withdrawn or expired, or is past its expires_at."
        ),
    },
)
async def accept_quote(
    request_id: uuid.UUID,
    quote_id: uuid.UUID,
    user: CustomerUser,
    quotes: Annotated[QuoteService, Depends(get_quote_service)],
) -> CustomerQuote:
    """Accepts one quote of the request: the quote becomes accepted and the request moves to
    accepted, where the payment follows; the other quotes stay pending. Calling it again for the
    accepted quote returns it unchanged, and changes nothing, even if its pro can no longer be
    hired: that repeat comes first, then a new acceptance checks the pro (approved, payouts
    enabled). The response is the quote as listed, its scope and approach masked; its pro card
    shows the pro's current verification."""
    return await quotes.accept(user, request_id, quote_id)
