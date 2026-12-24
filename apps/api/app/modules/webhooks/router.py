from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, FastAPI, Header, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse, NotFoundError, PayloadTooLargeError
from app.integrations.resend_inbound import ReceivedEmailReader, get_received_email_reader
from app.modules.support.inbound import InboundConfig, SignatureHeaders, SupportInboundService
from app.modules.webhooks.schemas import WebhookReceived
from app.modules.webhooks.service import StripeWebhookService, WebhookConfig
from app.queue import JobQueue, get_job_queue
from app.rate_limit import (
    AdmittingRateLimiter,
    RateLimiter,
    client_ip,
    enforce_limit,
    get_rate_limiter,
)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


def get_stripe_webhook_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    queue: Annotated[JobQueue, Depends(get_job_queue)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> StripeWebhookService:
    return StripeWebhookService(session, queue, WebhookConfig.from_settings(settings))


def get_stripe_connect_webhook_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    queue: Annotated[JobQueue, Depends(get_job_queue)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> StripeWebhookService:
    return StripeWebhookService(session, queue, WebhookConfig.connect_from_settings(settings))


async def read_body(request: Request, limit: int) -> bytes:
    """The raw body, refused past `limit` bytes. Content-Length is checked first but not
    trusted: the stream is counted as it is read."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise PayloadTooLargeError
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise PayloadTooLargeError
    return bytes(body)


_EVENT_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "description": "The event exactly as Stripe sent it; the signature covers these bytes.",
        "content": {"application/json": {"schema": {"type": "object"}}},
    }
}
_EVENT_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    status.HTTP_400_BAD_REQUEST: _error(
        "invalid_signature: Stripe-Signature is missing, does not match the body or is too "
        "old; invalid_payload: the signed body is not a Stripe event."
    ),
    status.HTTP_413_CONTENT_TOO_LARGE: _error("payload_too_large: the body is too large."),
    status.HTTP_500_INTERNAL_SERVER_ERROR: _error(
        "internal_error: the event could not be stored or queued; Stripe delivers it again."
    ),
    status.HTTP_503_SERVICE_UNAVAILABLE: _error(
        "not_configured: the signing secret is not set; Stripe delivers it again."
    ),
}


@router.post(
    "/stripe",
    summary="Receive a Stripe event",
    openapi_extra=_EVENT_BODY,
    responses=_EVENT_RESPONSES,
)
async def receive_stripe_event(
    request: Request,
    webhooks: Annotated[StripeWebhookService, Depends(get_stripe_webhook_service)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    stripe_signature: Annotated[str | None, Header(alias="Stripe-Signature")] = None,
) -> WebhookReceived:
    """The platform's events. No access token: the Stripe-Signature HMAC over the raw body
    (STRIPE_WEBHOOK_SECRET) is the credential. Each event is stored once by its id and handled
    by the worker; a duplicate delivery answers 200 too. Any non-2xx makes Stripe deliver the
    event again."""
    webhooks.ensure_configured()
    body = await read_body(request, settings.stripe_webhook_max_body_bytes)
    await webhooks.receive(body, stripe_signature)
    return WebhookReceived()


@router.post(
    "/stripe/connect",
    summary="Receive a Stripe Connect event",
    openapi_extra=_EVENT_BODY,
    responses=_EVENT_RESPONSES,
)
async def receive_stripe_connect_event(
    request: Request,
    webhooks: Annotated[StripeWebhookService, Depends(get_stripe_connect_webhook_service)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    stripe_signature: Annotated[str | None, Header(alias="Stripe-Signature")] = None,
) -> WebhookReceived:
    """The events of the pros' connected accounts (#280), from Stripe's Connect endpoint, which
    signs with its own secret (STRIPE_CONNECT_WEBHOOK_SECRET): a platform-signed body is
    refused here, and a Connect-signed one on the platform route. Only account.updated is
    handled; any other type is stored as ignored. Otherwise as the platform route."""
    webhooks.ensure_configured()
    body = await read_body(request, settings.stripe_webhook_max_body_bytes)
    await webhooks.receive(body, stripe_signature)
    return WebhookReceived()


INBOUND_RATE_SCOPE: Final = "support-inbound-webhook"


def require_support_inbound(settings: Annotated[Settings, Depends(get_app_settings)]) -> None:
    """404 while SUPPORT_INBOUND_ENABLED is off (#878): the route is not there, and nothing of
    the request is read, counted or looked up."""
    if not settings.support_inbound_enabled:
        raise NotFoundError


def get_support_inbound_service(
    enabled: Annotated[None, Depends(require_support_inbound)],
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    reader: Annotated[ReceivedEmailReader, Depends(get_received_email_reader)],
    limiter: Annotated[AdmittingRateLimiter, Depends(get_rate_limiter)],
) -> SupportInboundService:
    return SupportInboundService(session, InboundConfig.from_settings(settings), reader, limiter)


@router.post(
    "/resend/inbound",
    summary="Receive a Resend received-email event",
    dependencies=[Depends(require_support_inbound)],
    openapi_extra={
        "requestBody": {
            "required": True,
            "description": "The event exactly as Resend sent it; the signature covers these bytes.",
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    },
    responses={
        status.HTTP_400_BAD_REQUEST: _error("invalid_payload: the signed body is not an event."),
        status.HTTP_401_UNAUTHORIZED: _error(
            "invalid_signature: a svix-* header is missing or malformed, the signature does not "
            "match the body, or its timestamp is too old or too far ahead."
        ),
        status.HTTP_404_NOT_FOUND: _error("not_found: email answers are not taken (the switch)."),
        status.HTTP_413_CONTENT_TOO_LARGE: _error("payload_too_large: the body is too large."),
        status.HTTP_429_TOO_MANY_REQUESTS: _error("rate_limited: too many deliveries."),
        status.HTTP_503_SERVICE_UNAVAILABLE: _error(
            "inbound_unavailable: the mail could not be read now; Resend delivers it again."
        ),
    },
)
async def receive_resend_inbound_event(
    request: Request,
    inbound: Annotated[SupportInboundService, Depends(get_support_inbound_service)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    svix_id: Annotated[str | None, Header(alias="svix-id")] = None,
    svix_timestamp: Annotated[str | None, Header(alias="svix-timestamp")] = None,
    svix_signature: Annotated[str | None, Header(alias="svix-signature")] = None,
) -> WebhookReceived:
    """A person's email answer to a staff reply (#878, support.inbound). No access token: the
    Svix signature over the raw body (SUPPORT_INBOUND_WEBHOOK_SECRET) is the credential. A
    person's mail to a ticket's reply address is stored on that ticket, once per received email.
    A mail that is not (no ticket's address, an automatic one, an empty one, one over a cap on
    stored answers or over its ticket's reads of the day) is acknowledged and stored nowhere, with
    the same 200: it never tells what happened to a mail. A 503 stores nothing either and asks for
    the event again: the mail could not be read now.
    Limited per caller address before the signature is looked at; any non-2xx makes Resend deliver
    the event again."""
    await enforce_limit(
        limiter,
        INBOUND_RATE_SCOPE,
        client_ip(request),
        limit=settings.support_inbound_webhook_rate_limit,
        window_seconds=settings.support_inbound_webhook_rate_window_seconds,
        timeout_seconds=settings.rate_limit_timeout_seconds,
    )
    body = await read_body(request, settings.support_inbound_webhook_max_body_bytes)
    await inbound.receive(
        body,
        SignatureHeaders(message_id=svix_id, timestamp=svix_timestamp, signature=svix_signature),
    )
    return WebhookReceived()


STRIPE_RAW_BODY_ENDPOINTS: Final = frozenset({receive_stripe_event, receive_stripe_connect_event})
RAW_BODY_ENDPOINTS: Final = STRIPE_RAW_BODY_ENDPOINTS | {receive_resend_inbound_event}


def raw_body_limits(app: FastAPI, settings: Settings) -> dict[str, int]:
    """The paths of the routes that read their raw body, each with its own cap: the app-wide
    HTTP_MAX_BODY_BYTES (#523) gives way to it there. A route that is not mounted fails here,
    at startup."""
    return {
        app.url_path_for(endpoint.__name__): (
            settings.stripe_webhook_max_body_bytes
            if endpoint in STRIPE_RAW_BODY_ENDPOINTS
            else settings.support_inbound_webhook_max_body_bytes
        )
        for endpoint in RAW_BODY_ENDPOINTS
    }
