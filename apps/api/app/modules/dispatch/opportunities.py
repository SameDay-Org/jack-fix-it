"""A pro's opportunities (D9.2, #49): the requests dispatched to them, and opening one.

A pro sees only their own dispatches that are still active (sent or viewed) on requests still
open for quotes (finding_pro, quote_ready). Anything else, another pro's included, answers the
same 404, as does a pro without a profile. The request comes through the requests module's
pro-safe reader (ADR 0003), so no customer, contact, street, coordinates, utm or BDC field
ever reaches this module; the free text comes with contact details masked (app.redaction).
Opening one marks the dispatch viewed, once. The detail carries the platform's take rate
(#246) for the quote form's preview and the quote caps (#258) the form checks before sending;
a malformed rate or cap is a 503 not_configured, before the dispatch is marked viewed.

The detail shows the request's photos and videos as their privacy-safe copies only (#173):
the reader hands this module no original key (file_key), and sign_safe_media, the one place a
pro's media is signed, refuses any key outside the safe copies' prefix. The list shows none.
Logs carry dispatch, request, media and pro ids only.
"""

import base64
import binascii
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.errors import NotFoundError
from app.integrations.storage import Storage
from app.modules.categories.service import CategoryService
from app.modules.dispatch.models import DispatchStatus, RequestDispatch
from app.modules.dispatch.repository import DispatchRepository
from app.modules.dispatch.schemas import (
    OpportunityCategory,
    OpportunityDetail,
    OpportunityLocation,
    OpportunityMedia,
    OpportunityPage,
    OpportunitySummary,
)
from app.modules.fees.service import PlatformFeeService
from app.modules.pros.service import ProService
from app.modules.requests.errors import InvalidRequestError
from app.modules.requests.media_copies import SAFE_KEY_PREFIX
from app.modules.requests.service import ProRequestReader, RequestForPro, SafeMedia
from app.modules.settings.service import SettingsService
from app.modules.users.types import UserAccount

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OpportunityConfig:
    excerpt_chars: int
    list_default_limit: int
    list_max_limit: int
    media_url_ttl_seconds: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "OpportunityConfig":
        return cls(
            excerpt_chars=settings.opportunity_excerpt_chars,
            list_default_limit=settings.request_list_default_limit,
            list_max_limit=settings.request_list_max_limit,
            media_url_ttl_seconds=settings.download_url_ttl_seconds,
        )


class OpportunityService:
    def __init__(self, session: AsyncSession, storage: Storage, config: OpportunityConfig) -> None:
        self._session = session
        self._dispatches = DispatchRepository(session)
        self._requests = ProRequestReader(session)
        self._categories = CategoryService(session)
        self._pros = ProService(session)
        self._settings = SettingsService(session)
        self._fees = PlatformFeeService(session)
        self._storage = storage
        self._config = config

    async def list_own(
        self, user: UserAccount, limit: int | None, cursor: str | None
    ) -> OpportunityPage:
        """Newest dispatch first. `limit` above the maximum is capped, not refused. The
        detail's 404 for a pro without a profile (GET /v1/pros/me creates it, #154)."""
        size = min(limit or self._config.list_default_limit, self._config.list_max_limit)
        before = _decode_cursor(cursor) if cursor else None
        pro_id = await self._pros.get_profile_id_for_user(user.id)
        if pro_id is None:  # no profile yet: nothing was ever dispatched to it
            raise NotFoundError
        rows = await self._dispatches.page_for_pro(
            pro_id, ProRequestReader.open_ids(), size + 1, before
        )
        page, more = rows[:size], len(rows) > size
        views = await self._requests.open_views([row.request_id for row in page])
        categories = await self._category_summaries(views.values())
        items = [
            OpportunitySummary(
                dispatch_id=row.id,
                public_code=view.public_code,
                category=categories.get(view.category_id) if view.category_id else None,
                # Cut from the redacted text, so a cut can never split a phone in two.
                description_excerpt=view.description[: self._config.excerpt_chars],
                location=_location(view),
                preferred_date=view.preferred_date,
                preferred_period=view.preferred_period,
                sent_at=row.sent_at,
                viewed=row.status is DispatchStatus.VIEWED,
                text_redacted=view.description_redacted,
            )
            for row in page
            if (view := views.get(row.request_id)) is not None
        ]
        logger.info("opportunities_listed", extra={"pro_id": str(pro_id), "count": len(items)})
        return OpportunityPage(
            items=items, next_cursor=_encode_cursor(page[-1]) if more and page else None
        )

    async def open_own(self, user: UserAccount, dispatch_id: uuid.UUID) -> OpportunityDetail:
        """The detail; the first open marks the dispatch viewed, in this transaction, which it
        commits. 404, one body, for anything the pro may not open."""
        pro_id = await self._pros.get_profile_id_for_user(user.id)
        dispatch = (
            await self._dispatches.get_active_for_pro(dispatch_id, pro_id)
            if pro_id is not None
            else None
        )
        view = (
            (await self._requests.open_views([dispatch.request_id])).get(dispatch.request_id)
            if dispatch is not None
            else None
        )
        if dispatch is None or view is None or pro_id is None:
            raise NotFoundError
        # Before any write: a malformed rate or cap (503, logged by the settings service) marks
        # nothing. The rate is this pro's own (#611), the one a quote would be created at now.
        take_rate_bps = await self._fees.rate_for(pro_id)
        quote_max_amount_cents = await self._settings.quote_max_amount_cents()
        quote_max_duration_minutes = await self._settings.quote_max_duration_minutes()
        first_view = await self._dispatches.mark_viewed(dispatch.id, datetime.now(UTC))
        viewed_at = await self._dispatches.viewed_at(dispatch.id)
        await self._session.commit()
        categories = await self._category_summaries([view])
        media = await self._requests.safe_media(view.id)
        ttl = self._config.media_url_ttl_seconds
        expires_at = datetime.now(UTC) + timedelta(seconds=ttl)
        logger.info(
            "opportunity_opened",
            extra={
                "dispatch_id": str(dispatch.id),
                "service_request_id": str(view.id),
                "pro_id": str(pro_id),
                "first_view": first_view,
                "text_redacted": view.text_redacted,
            },
        )
        return OpportunityDetail(
            dispatch_id=dispatch.id,
            public_code=view.public_code,
            category=categories.get(view.category_id) if view.category_id else None,
            description=view.description,
            intake_answers=view.intake_answers,
            location=_location(view),
            preferred_date=view.preferred_date,
            preferred_period=view.preferred_period,
            sent_at=dispatch.sent_at,
            viewed_at=viewed_at,
            text_redacted=view.text_redacted,
            media=[
                signed
                for item in media.ready
                if (signed := sign_safe_media(self._storage, item, ttl, expires_at)) is not None
            ],
            media_pending=media.pending,
            take_rate_bps=take_rate_bps,
            quote_max_amount_cents=quote_max_amount_cents,
            quote_max_duration_minutes=quote_max_duration_minutes,
        )

    async def _category_summaries(
        self, views: Iterable[RequestForPro]
    ) -> dict[uuid.UUID, OpportunityCategory]:
        ids = {view.category_id for view in views if view.category_id is not None}
        return {
            summary.id: OpportunityCategory(id=summary.id, slug=summary.slug, names=summary.names)
            for summary in await self._categories.summaries(ids)
        }


def sign_safe_media(
    storage: Storage, media: SafeMedia, ttl_seconds: int, expires_at: datetime
) -> OpportunityMedia | None:
    """The one way a pro's media is signed (#173): only a safe copy's key (SAFE_KEY_PREFIX), so
    never the customer's original, whatever the row holds. Anything else signs nothing and
    logs pro_media_key_refused with the media id; the caller serves the rest. A copy without a
    content type is incomplete and is refused the same way."""
    key, content_type = media.safe_key, media.content_type
    if key is None or not key.startswith(SAFE_KEY_PREFIX) or content_type is None:
        logger.error("pro_media_key_refused", extra={"media_id": str(media.id)})
        return None
    return OpportunityMedia(
        kind=media.kind,
        content_type=content_type,
        url=storage.presign_get(key, ttl_seconds),
        expires_at=expires_at,
    )


def _location(view: RequestForPro) -> OpportunityLocation:
    return OpportunityLocation(zip_code=view.area.zip_code, city=view.area.city)


def _encode_cursor(dispatch: RequestDispatch) -> str:
    raw = f"{dispatch.sent_at.isoformat()}|{dispatch.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        sent_at, dispatch_id = raw.split("|")
        decoded = datetime.fromisoformat(sent_at)
        if decoded.tzinfo is None:
            raise ValueError("naive timestamp")
        return decoded.astimezone(UTC), uuid.UUID(dispatch_id)
    except (binascii.Error, UnicodeDecodeError, ValueError, OverflowError):
        raise InvalidRequestError from None
