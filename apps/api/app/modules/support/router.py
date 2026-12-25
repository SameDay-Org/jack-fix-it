import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Response, status
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse
from app.integrations.email import EmailSender, get_email_sender
from app.middleware import NoStoreRoute
from app.modules.auth.permissions import AppUser
from app.modules.staff.permissions import SupportStaff
from app.modules.support.errors import SupportUnavailableError
from app.modules.support.models import MESSAGE_MAX_LENGTH, TicketStatus
from app.modules.support.replies import ReplyConfig, SupportReplyService
from app.modules.support.schemas import (
    MySupportTicketDetailOut,
    MySupportTicketPage,
    PublicSupportTicketIn,
    StaffSupportTicketOut,
    StaffSupportTicketPage,
    SupportReplyIn,
    SupportReplyResendIn,
    SupportReplySentOut,
    SupportTicketCreatedOut,
    SupportTicketIn,
    SupportTicketReadIn,
    SupportTicketReadOut,
    SupportTicketStatusIn,
)
from app.modules.support.service import (
    CONFIRMATION_DAY_SECONDS,
    CONFIRMATION_HOUR_SECONDS,
    ConfirmationBudget,
    ConfirmationCap,
    SupportConfig,
    SupportTicketService,
)
from app.queue import JobQueue, get_job_queue
from app.rate_limit import (
    IdentifierHasher,
    RateLimiter,
    RateLimitUnavailableError,
    enforce_limit,
    enforce_limit_closed,
    get_identifier_hasher,
    get_rate_limiter,
)
from app.web_service import caller_ip

# The app's users write to the team and read their own tickets back (#274), with the team's
# answers (#783): private text, so no answer of these routes may be stored by a cache.
router = APIRouter(prefix="/support/tickets", tags=["support"], route_class=NoStoreRoute)
# Someone with no account, or who cannot sign in, writes to the team from the web (#643).
public_router = APIRouter(prefix="/support", tags=["support"])
# The BDC and admins work the tickets in the panel (#274).
staff_router = APIRouter(prefix="/admin/support/tickets", tags=["support"])


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


def get_support_ticket_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> SupportTicketService:
    return SupportTicketService(session, SupportConfig.from_settings(settings))


def get_support_reply_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> SupportReplyService:
    return SupportReplyService(session, ReplyConfig.from_settings(settings))


Tickets = Annotated[SupportTicketService, Depends(get_support_ticket_service)]
Replies = Annotated[SupportReplyService, Depends(get_support_reply_service)]
Limit = Annotated[int | None, Query(gt=0, description="Page size; capped.")]
Cursor = Annotated[str | None, Query(max_length=200)]
_IDEMPOTENCY_KEY = TypeAdapter(uuid.UUID)


def _parsed_key(raw: str | None) -> uuid.UUID | None:
    """The Idempotency-Key as the route reads it; None when absent or not a UUID (the route
    answers that one 422)."""
    if raw is None:
        return None
    try:
        return _IDEMPOTENCY_KEY.validate_python(raw)
    except ValidationError:
        return None


async def limit_ticket_creates(
    user: AppUser,
    tickets: Tickets,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    raw_key: Annotated[str | None, Header(alias="Idempotency-Key", include_in_schema=False)] = None,
) -> None:
    """SUPPORT_TICKET_CREATE_LIMIT tickets per user per SUPPORT_TICKET_CREATE_WINDOW_SECONDS.
    A refused attempt (an invalid body, a key that is not a UUID) counts too. A create whose
    Idempotency-Key already wrote one of the user's tickets within the window takes no slot,
    whatever its body: it writes nothing (a retry answers that ticket, another body is a 409),
    and an app retrying after a timeout must not lock its user out. A retry that races its
    first create before that one commits is not seen here, and counts once."""
    key = _parsed_key(raw_key)
    if key is not None and await tickets.is_retry(user, key):
        return
    await enforce_limit(
        limiter,
        "support_ticket_create",
        str(user.id),
        limit=settings.support_ticket_create_limit,
        window_seconds=settings.support_ticket_create_window_seconds,
        timeout_seconds=settings.rate_limit_timeout_seconds,
    )


async def limit_public_ticket_creates(
    # Same name and model as the route's body, so FastAPI parses the body once.
    data: PublicSupportTicketIn,
    request: Request,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    hasher: Annotated[IdentifierHasher, Depends(get_identifier_hasher)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """SUPPORT_PUBLIC_TICKET_LIMIT tickets per visitor address, then as many per email, per
    SUPPORT_PUBLIC_TICKET_WINDOW_SECONDS (#643). The address is the web service's forwarded
    one behind its key, else the caller's (caller_ip); the email enters the key only as a
    keyed hash. A filled honeypot counts too: it looks like any other create. Fails CLOSED
    (#714), unlike the auth limits: when a count cannot be taken (Redis down or slower than
    RATE_LIMIT_TIMEOUT_SECONDS) the route answers 503 support_unavailable and stores and sends
    nothing, since each ticket costs a confirmation email on an account shared with the
    password reset codes."""
    for kind, identifier in (("ip", caller_ip(request, settings)), ("email", hasher(data.email))):
        try:
            await enforce_limit_closed(
                limiter,
                f"support_public_ticket_{kind}",
                identifier,
                limit=settings.support_public_ticket_limit,
                window_seconds=settings.support_public_ticket_window_seconds,
                timeout_seconds=settings.rate_limit_timeout_seconds,
            )
        except RateLimitUnavailableError:
            raise SupportUnavailableError from None


def get_confirmation_budget(
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ConfirmationBudget:
    return ConfirmationBudget(
        limiter=limiter,
        caps=(
            ConfirmationCap(
                name="hour",
                scope="support_public_confirmation",
                limit=settings.support_public_confirmation_hourly_cap,
                window_seconds=CONFIRMATION_HOUR_SECONDS,
            ),
            ConfirmationCap(
                name="day",
                scope="support_public_confirmation_day",
                limit=settings.support_public_confirmation_daily_cap,
                window_seconds=CONFIRMATION_DAY_SECONDS,
            ),
        ),
        timeout_seconds=settings.rate_limit_timeout_seconds,
    )


_RATE_LIMITED: dict[str, Any] = {
    **_error("rate_limited: too many tickets; retry later."),
    "headers": {
        "Retry-After": {
            "description": "Seconds until the current limit window ends.",
            "schema": {"type": "integer"},
        }
    },
}
_APP_ACCESS: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
    status.HTTP_403_FORBIDDEN: _error("forbidden: only customers and pros write tickets."),
}
_STAFF_ACCESS: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
    status.HTTP_403_FORBIDDEN: _error(
        "forbidden: only agents and admins. permission_required: an agent without support_chat."
    ),
}
_TICKET_NOT_FOUND = _error("ticket_not_found: no support ticket with this id.")
_MY_TICKET_NOT_FOUND = _error(
    "ticket_not_found: the caller wrote no ticket with this id; somebody else's answers the same."
)
IdempotencyKey = Annotated[
    uuid.UUID | None,
    Header(
        alias="Idempotency-Key",
        description=(
            "A UUID the app makes once per draft and sends again with every retry of it. "
            "Within the server's window (24 hours by default) a retry answers 200 with the "
            "ticket the first call wrote, its status as it is now, writes nothing and takes no "
            "rate-limit slot; the same key with another body answers 409 "
            "idempotency_key_reused. Without it every call writes a ticket."
        ),
    ),
]


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=SupportTicketCreatedOut,
    summary="Write to the team (Talk to Jack)",
    dependencies=[Depends(limit_ticket_creates)],
    responses={
        status.HTTP_200_OK: {
            "model": SupportTicketCreatedOut,
            "description": (
                "A retry: the caller already wrote a ticket with this Idempotency-Key and this "
                "body within the window. The replay returns that ticket (the same id and "
                "created_at; its status as it is now); nothing is written."
            ),
        },
        **_APP_ACCESS,
        status.HTTP_409_CONFLICT: _error(
            "idempotency_key_reused: the caller already used this Idempotency-Key with a "
            "different body; nothing was changed."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "invalid_job: job_id is not a job of which the caller is the customer or the pro "
            "(an unknown job answers the same); validation_error: an unknown topic or "
            f"platform, a message empty, blank or longer than {MESSAGE_MAX_LENGTH} characters, "
            "an app_version out of format, an Idempotency-Key that is not a UUID."
        ),
        status.HTTP_429_TOO_MANY_REQUESTS: _RATE_LIMITED,
    },
)
async def create_ticket(
    data: SupportTicketIn,
    user: AppUser,
    tickets: Tickets,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> SupportTicketCreatedOut:
    """Opens a support ticket for the team. The message is kept as typed and read by the team,
    and by the caller in GET /v1/support/tickets/{ticket_id}. `job_id` ties the ticket to one of
    the caller's jobs."""
    created = await tickets.create(user, data, idempotency_key)
    if not created.created:
        response.status_code = status.HTTP_200_OK
    return created.ticket


@public_router.post(
    "/public-tickets",
    status_code=status.HTTP_201_CREATED,
    response_model=SupportTicketCreatedOut,
    summary="Write to the team without an account (the public support form)",
    dependencies=[Depends(limit_public_ticket_creates)],
    responses={
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: a name empty or longer than 80 characters, an invalid email, an "
            f"unknown topic or locale, a message empty, blank or longer than {MESSAGE_MAX_LENGTH} "
            "characters, a honeypot over 200 characters, or another field."
        ),
        status.HTTP_429_TOO_MANY_REQUESTS: _RATE_LIMITED,
        status.HTTP_503_SERVICE_UNAVAILABLE: _error(
            "support_unavailable: the limits could not be checked; nothing was stored or sent."
        ),
    },
)
async def create_public_ticket(
    data: PublicSupportTicketIn,
    tickets: Tickets,
    email: Annotated[EmailSender, Depends(get_email_sender)],
    budget: Annotated[ConfirmationBudget, Depends(get_confirmation_budget)],
) -> SupportTicketCreatedOut:
    """Opens a support ticket for someone with no account, or who cannot sign in: no sign-in
    needed. The team reads the message and answers at the email, which gets a confirmation (in
    `locale`). The answer is the ticket's id, status and date, never the message or the
    email. `website` is the form's honeypot: leave it empty."""
    return await tickets.create_public(data, email, budget)


@router.get(
    "/mine",
    response_model=MySupportTicketPage,
    summary="List my support tickets",
    responses={
        **_APP_ACCESS,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error("validation_error: a bad cursor or limit."),
    },
)
async def list_my_tickets(
    user: AppUser, tickets: Tickets, limit: Limit = None, cursor: Cursor = None
) -> MySupportTicketPage:
    """The caller's own tickets, newest first: the topic, the job, the status and the dates,
    how many times the team answered and whether an answer is unread. Never the message or an
    answer's text (the ticket's own read has them), and never anyone else's."""
    return await tickets.mine(user, limit=limit, cursor=cursor)


@router.get(
    "/{ticket_id}",
    response_model=MySupportTicketDetailOut,
    summary="Read one of my support tickets, with the team's answers",
    responses={**_APP_ACCESS, status.HTTP_404_NOT_FOUND: _MY_TICKET_NOT_FOUND},
)
async def read_my_ticket(
    ticket_id: uuid.UUID, user: AppUser, tickets: Tickets
) -> MySupportTicketDetailOut:
    """One ticket the caller wrote: their own message and the team's answers, oldest first,
    each with the first name of who wrote it. An answer is here as soon as the team sends it,
    whether or not its email arrived. What the caller answered by email is not listed. Reading
    marks nothing read: POST .../read does."""
    return await tickets.my_ticket(user, ticket_id)


@router.post(
    "/{ticket_id}/read",
    response_model=SupportTicketReadOut,
    summary="Mark one of my tickets read up to an answer",
    responses={
        **_APP_ACCESS,
        status.HTTP_404_NOT_FOUND: _MY_TICKET_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "invalid_reply: up_to is not an answer on this ticket; validation_error: a bad body."
        ),
    },
)
async def mark_my_ticket_read(
    ticket_id: uuid.UUID, data: SupportTicketReadIn, user: AppUser, tickets: Tickets
) -> SupportTicketReadOut:
    """Moves the caller's read position on their ticket to the answer, only forward: an older
    one, or the same again, changes nothing. Send the newest answer the app has shown: one that
    came meanwhile stays unread. Allowed in every status."""
    return await tickets.mark_read(user, ticket_id, data.up_to)


@staff_router.get(
    "",
    response_model=StaffSupportTicketPage,
    summary="List support tickets (staff)",
    responses={
        **_STAFF_ACCESS,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: an unknown status, a bad cursor or limit."
        ),
    },
)
async def staff_list_tickets(
    user: SupportStaff,
    tickets: Tickets,
    status_filter: Annotated[
        TicketStatus | None,
        Query(alias="status", description="Only tickets in this status; all when left out."),
    ] = None,
    limit: Limit = None,
    cursor: Cursor = None,
) -> StaffSupportTicketPage:
    """Every ticket, newest first, for admins and the agents with support_chat: the writer's
    first name and role, the topic, the job and the status. The message is in the ticket's
    detail only."""
    return await tickets.staff_list(status=status_filter, limit=limit, cursor=cursor)


@staff_router.get(
    "/{ticket_id}",
    response_model=StaffSupportTicketOut,
    summary="Read a support ticket (staff)",
    responses={
        **_STAFF_ACCESS,
        status.HTTP_404_NOT_FOUND: _TICKET_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: a ticket_id that is not a UUID."
        ),
    },
)
async def staff_get_ticket(
    ticket_id: uuid.UUID, user: SupportStaff, tickets: Tickets
) -> StaffSupportTicketOut:
    """One ticket with its message as the writer typed it."""
    return await tickets.staff_get(user, ticket_id)


@staff_router.patch(
    "/{ticket_id}",
    response_model=StaffSupportTicketOut,
    summary="Change a support ticket's status (staff)",
    responses={
        **_STAFF_ACCESS,
        status.HTTP_404_NOT_FOUND: _TICKET_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: an unknown status, a field other than status, or a ticket_id "
            "that is not a UUID."
        ),
    },
)
async def staff_set_ticket_status(
    ticket_id: uuid.UUID, data: SupportTicketStatusIn, user: SupportStaff, tickets: Tickets
) -> StaffSupportTicketOut:
    """Moves the ticket to open, in_progress or closed; any status may follow any other. Each
    change is recorded in the audit log with the staff member who made it; the same status
    again changes nothing."""
    return await tickets.set_status(user, ticket_id, data.status)


_REPLY_ERRORS: dict[int | str, dict[str, Any]] = {
    **_STAFF_ACCESS,
    status.HTTP_404_NOT_FOUND: _TICKET_NOT_FOUND,
    status.HTTP_409_CONFLICT: _error(
        "no_recipient: the writer deleted their account, there is no address to answer; "
        "idempotency_key_reused: the Idempotency-Key already wrote a reply from another text "
        "or on another ticket."
    ),
    # (reply_sending, reply_unconfirmed, reply_already_sent and reply_attempt_limit are a
    # resend's: the email is in flight, its outcome is not known, it went out, or the reply has
    # had its most attempts.)
    status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
        "validation_error: a body empty, blank or longer than "
        f"{MESSAGE_MAX_LENGTH} characters, another field, an Idempotency-Key or a ticket_id "
        "that is not a UUID."
    ),
    status.HTTP_429_TOO_MANY_REQUESTS: _error(
        "ticket_reply_limit: the ticket has its most replies; staff_reply_limit: the staff "
        "member sent their most reply emails today (a resend counts); "
        "support_reply_daily_cap: all staff together sent their most reply emails today (a "
        "resend counts)."
    ),
}
ReplyIdempotencyKey = Annotated[
    uuid.UUID | None,
    Header(
        alias="Idempotency-Key",
        description=(
            "A UUID the panel makes once per reply and sends again with every retry of it. A "
            "retry answers 200 with the reply the first call wrote and sends no second email; "
            "the same key with another text or ticket answers 409 idempotency_key_reused."
        ),
    ),
]


@staff_router.post(
    "/{ticket_id}/replies",
    status_code=status.HTTP_201_CREATED,
    response_model=SupportReplySentOut,
    summary="Reply to a support ticket by email (staff)",
    responses={
        status.HTTP_200_OK: {
            "model": SupportReplySentOut,
            "description": (
                "A retry: this Idempotency-Key already wrote this reply. It is returned as it "
                "is now; nothing is stored and no email is sent."
            ),
        },
        **_REPLY_ERRORS,
    },
)
async def staff_reply_to_ticket(
    ticket_id: uuid.UUID,
    data: SupportReplyIn,
    user: SupportStaff,
    replies: Replies,
    email: Annotated[EmailSender, Depends(get_email_sender)],
    queue: Annotated[JobQueue, Depends(get_job_queue)],
    response: Response,
    idempotency_key: ReplyIdempotencyKey = None,
) -> SupportReplySentOut:
    """Stores the reply and sends it by email to the person who wrote the ticket: a visitor's
    address, or an app user's account email, from the support sender with Reply-To the support
    mailbox. Plain text only. An open ticket moves to in_progress; a closed one stays closed.
    The reply is committed (`sending`) before the email goes. If the provider refuses it the
    reply is still stored: 201 with `email_status` failed, and POST .../resend tries again; if
    the answer is lost it stays `sending`. An app user reads the reply in the app as well, and
    gets a push that never shows its text. Each reply is recorded in the audit log, without its
    text."""
    replied = await replies.reply(user, ticket_id, data, idempotency_key, email, queue)
    if not replied.created:
        response.status_code = status.HTTP_200_OK
    return replied.reply


@staff_router.post(
    "/{ticket_id}/replies/{reply_id}/resend",
    response_model=SupportReplySentOut,
    summary="Send a reply whose email was not delivered again (staff)",
    responses={
        **_REPLY_ERRORS,
        status.HTTP_404_NOT_FOUND: _error(
            "ticket_not_found or reply_not_found: no such reply on this ticket."
        ),
        status.HTTP_409_CONFLICT: _error(
            "reply_already_sent: the reply was delivered already; reply_sending: its email is in "
            "flight or its outcome is not known yet (retry after "
            "SUPPORT_REPLY_SENDING_TIMEOUT_SECONDS); reply_unconfirmed: its delivery could not "
            "be confirmed past the provider's retention and it may have been delivered (send "
            "again only with confirm_may_duplicate); reply_attempt_limit: the reply has had its "
            "most provider attempts (SUPPORT_REPLY_MAX_ATTEMPTS), write a new reply; "
            "no_recipient: the writer deleted their account."
        ),
    },
)
async def staff_resend_reply(
    ticket_id: uuid.UUID,
    reply_id: uuid.UUID,
    user: SupportStaff,
    replies: Replies,
    email: Annotated[EmailSender, Depends(get_email_sender)],
    data: SupportReplyResendIn | None = None,
) -> SupportReplySentOut:
    """Sends the email of a reply again as a NEW attempt (a new provider key), once per call: only a
    `failed` one (the provider refused it for certain), or an `unconfirmed` one (its outcome stayed
    unknown past SUPPORT_REPLY_SENDING_TIMEOUT_SECONDS, so it may have been delivered) with
    `{"confirm_may_duplicate": true}`, audited as confirmed. A `sending` one younger than that
    answers 409 `reply_sending`; the api never sends an unknown outcome again by itself. The claim
    and its audit row are committed before the email goes; the outcome is recorded after."""
    return await replies.resend(user, ticket_id, reply_id, data, email)
