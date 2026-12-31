"""What an admin reads of the audit log (#727): one staff member's activity and its summary, and
the search of the whole log.

- Admins only: the router's AdminUser is the check, and there is no other. An agent does not read
  even their own activity.
- Reads only, and not audited (audit.service says why). Each one logs one line instead, with ids,
  days and counts alone: the access log says neither who asked nor for what.
- A list is newest first by the order the rows were written in, a number the database gives each
  one (#981), with a cursor. A change that waited for another's lock writes its row after the
  other's, so it is listed as the later, whatever the clock said: the order is the evidence, and
  the time beside a row is what the clock said, which can be equal or go back. The rows from
  before the numbers are the oldest, by (created_at, id).
- The live support chat's messages are one row each and bury everything else, so both lists leave
  them out until asked, and the summary counts them apart: a count is what its list shows.
- `from` and `to` are whole days in BUSINESS_TIME_ZONE, both inclusive, as the metrics read them.
- A row's facts come from subjects.py. `before` and `after` never leave the audit module: they
  hold Stripe ids and idempotency keys. A reason leaves it with its contact details masked.
- The cents are what disputes.resolved_by decided, on the day the dispute was resolved. The
  dispute rows counted are those the person wrote: an admin who sends another's refund to Stripe
  again has rows, and no cents.
"""

import base64
import binascii
import logging
import uuid
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from enum import StrEnum

from sqlalchemy import TIMESTAMP, ColumnElement, Date, cast, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.errors import NotFoundError
from app.modules.activity.errors import InvalidActivityInputError, InvalidActivityRangeError
from app.modules.activity.kinds import (
    CHAT_MESSAGES,
    KIND_ACTIONS,
    STATUS_ACTIONS,
    ActivityKind,
    kind_of,
)
from app.modules.activity.schemas import (
    ActivityCounts,
    ActivityItem,
    ActivityPage,
    ActivitySummaryOut,
    AuditSearchItem,
    AuditSearchPage,
)
from app.modules.activity.subjects import Subjects, read_subjects
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction, AuditEntityType, AuditEntry, AuditRows
from app.modules.disputes.outcomes import decided_cents
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole

logger = logging.getLogger(__name__)

_STAFF_ROLES = frozenset({UserRole.AGENT, UserRole.ADMIN})


@dataclass(frozen=True)
class ActivityConfig:
    list_default_limit: int
    list_max_limit: int
    time_zone: str

    @classmethod
    def from_settings(cls, settings: Settings) -> "ActivityConfig":
        return cls(
            list_default_limit=settings.request_list_default_limit,
            list_max_limit=settings.request_list_max_limit,
            time_zone=settings.business_time_zone,
        )


@dataclass(frozen=True)
class Days:
    """The days a read covers, both inclusive; None: no bound on that side."""

    first: date | None = None
    last: date | None = None


@dataclass(frozen=True)
class Paging:
    limit: int | None = None
    cursor: str | None = None


class ActivityService:
    def __init__(self, session: AsyncSession, config: ActivityConfig) -> None:
        self._session = session
        self._config = config
        self._audit = AuditService(session)
        self._users = UserService(session)

    async def of_staff(
        self,
        admin: UserAccount,
        user_id: uuid.UUID,
        *,
        kind: ActivityKind | None,
        days: Days,
        include_chat_messages: bool,
        paging: Paging,
    ) -> ActivityPage:
        """The rows this staff member wrote, of one kind or of any."""
        rows = replace(
            self._rows_of(days),
            actor_user_id=user_id,
            actions=None if kind is None else KIND_ACTIONS[kind],
            without_actions=frozenset() if include_chat_messages else CHAT_MESSAGES,
        )
        await self._ensure_staff(user_id)
        page, next_cursor = await self._page(rows, paging)
        subjects = await read_subjects(self._session, page, actors=False)
        _log_read(
            admin,
            "activity",
            days,
            user_id=user_id,
            kind=kind,
            include_chat_messages=include_chat_messages,
            rows=len(page),
        )
        return ActivityPage(
            items=[_item(entry, subjects) for entry in page], next_cursor=next_cursor
        )

    async def summary(
        self, admin: UserAccount, user_id: uuid.UUID, days: Days
    ) -> ActivitySummaryOut:
        """How many rows of each kind this staff member wrote, and the cents of the disputes they
        resolved."""
        rows = replace(self._rows_of(days), actor_user_id=user_id)
        await self._ensure_staff(user_id)
        by_kind: Counter[ActivityKind] = Counter()
        chat_messages = 0
        for action, count in (await self._audit.counts_by_action(rows)).items():
            kind = kind_of(action)
            if action in CHAT_MESSAGES:
                chat_messages += count
            elif kind is not None:
                by_kind[kind] += count
        decided = await decided_cents(self._session, user_id, rows.start, rows.end)
        _log_read(admin, "summary", days, user_id=user_id)
        return ActivitySummaryOut(
            counts=ActivityCounts(**{kind.value: by_kind[kind] for kind in ActivityKind}),
            chat_messages=chat_messages,
            refunded_cents=decided.refunded,
            released_cents=decided.released,
        )

    async def search(
        self,
        admin: UserAccount,
        *,
        action: AuditAction | None,
        actor_id: uuid.UUID | None,
        entity_type: AuditEntityType | None,
        entity_id: uuid.UUID | None,
        days: Days,
        include_chat_messages: bool,
        paging: Paging,
    ) -> AuditSearchPage:
        """The whole log, narrowed by every filter given. Asking for one action shows its rows,
        the chat's messages included."""
        rows = replace(
            self._rows_of(days),
            actor_user_id=actor_id,
            actions=None if action is None else frozenset({action.value}),
            without_actions=CHAT_MESSAGES
            if action is None and not include_chat_messages
            else frozenset(),
            entity_type=entity_type,
            entity_id=entity_id,
        )
        page, next_cursor = await self._page(rows, paging)
        subjects = await read_subjects(self._session, page, actors=True)
        _log_read(
            admin,
            "search",
            days,
            action=action,
            actor_id=actor_id,
            entity_type=entity_type,
            entity_id=entity_id,
            include_chat_messages=include_chat_messages,
            rows=len(page),
        )
        return AuditSearchPage(
            items=[
                AuditSearchItem(
                    **dict(_item(entry, subjects)), actor=subjects.account(entry.actor_user_id)
                )
                for entry in page
            ],
            next_cursor=next_cursor,
        )

    async def _page(self, rows: AuditRows, paging: Paging) -> tuple[list[AuditEntry], str | None]:
        """One page of `rows`, and the cursor of the next (None on the last). A `limit` above
        the maximum is capped."""
        before = _decode_cursor(paging.cursor) if paging.cursor else None
        size = min(paging.limit or self._config.list_default_limit, self._config.list_max_limit)
        found = await self._audit.entries(rows, limit=size + 1, before=before)
        page = found[:size]
        return page, _encode_cursor(page[-1]) if len(found) > size else None

    async def _ensure_staff(self, user_id: uuid.UUID) -> None:
        """404 unless the account is an agent or an admin, whatever its status: what a
        deactivated agent did stays readable."""
        account = await self._users.get_by_id(user_id)
        if account is None or account.role not in _STAFF_ROLES:
            raise NotFoundError

    def _rows_of(self, days: Days) -> AuditRows:
        """The rows written on these days."""
        if days.first is not None and days.last is not None and days.first > days.last:
            raise InvalidActivityRangeError
        zone = self._config.time_zone
        return AuditRows(
            start=None if days.first is None else _midnight(zone, days.first),
            end=None if days.last is None else _midnight(zone, days.last, days_later=1),
        )


def _midnight(time_zone: str, day: date, *, days_later: int = 0) -> ColumnElement[datetime]:
    """The start of `day` in `time_zone`, `days_later` days on, by Postgres's own time zones: a
    daylight-saving day is 23 or 25 hours long, and the day after 9999-12-31 is no error."""
    return func.timezone(time_zone, cast(cast(day, Date) + days_later, TIMESTAMP))


def _item(entry: AuditEntry, subjects: Subjects) -> ActivityItem:
    return ActivityItem(
        id=entry.id,
        created_at=entry.created_at,
        action=entry.action,
        kind=kind_of(entry.action),
        status=entry.status if entry.action in STATUS_ACTIONS else None,
        entity_type=entry.entity_type,
        entity_id=entry.entity_id,
        reason=entry.reason,
        subject=subjects.of(entry),
    )


def _log_read(
    admin: UserAccount, read: str, days: Days, **about: uuid.UUID | StrEnum | int | None
) -> None:
    """Who read what, in place of an audit row: ids, days, counts and fixed names only."""
    what = {"first_day": days.first, "last_day": days.last, **about}
    logger.info(
        "audit_log_read",
        extra={
            "admin_id": str(admin.id),
            "read": read,
            **{
                name: value if isinstance(value, int) else str(value)
                for name, value in what.items()
                if value is not None
            },
        },
    )


def _encode_cursor(entry: AuditEntry) -> str:
    raw = f"{entry.created_at.isoformat()}|{entry.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """A cursor only positions the page: the filters are the request's own, and the log is open
    to admins anyway."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        created_at, entry_id = raw.split("|")
        decoded = datetime.fromisoformat(created_at)
        if decoded.tzinfo is None:
            raise ValueError("naive timestamp")
        return decoded.astimezone(UTC), uuid.UUID(entry_id)
    except (binascii.Error, UnicodeDecodeError, ValueError, OverflowError):
        raise InvalidActivityInputError from None
