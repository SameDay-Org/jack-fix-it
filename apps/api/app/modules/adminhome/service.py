"""The panel's home board (#777): what needs the BDC now, in one read.

- One read, at most eleven statements, whatever the cards hold: one for an agent's permissions,
  one per card from the module that owns its table (app.board: the count, the bounds and the
  rows shown come from one statement), one for the reader's own two numbers, and one each for
  the names the rows shown need (categories, cities, first names). Nothing is written.
- Cards, in this order: `requests_waiting` (received or reviewing, held by no agent, not on
  hold for the customer; guests' web requests count); `requests_stalled`;
  `requests_unattended` (#909, for admins: open and held by someone who cannot work them, an
  agent without manage_requests or a deactivated one, whom it names); `followups_due` (the
  reader's own, due by the end of today in BUSINESS_TIME_ZONE, overdue included: the nav
  badge's count); `pros_pending` (the Pending list's rule: a deleted account is not one, #607);
  `documents_review` (documents waiting for review); `disputes_open`; `support_open` (tickets
  open or in progress: a ticket has no replies yet, so none is "answered"); `chats_waiting`.
- A card with no source here has no data yet: `requests_stalled` (#501), `chats_waiting`
  (#735). It is listed with `available` false, so the response's shape does not change later.
- Rows: at most ITEMS_PER_CARD. The one waiting longest first where the order is a queue
  (requests, disputes, follow-ups by due time), else the newest first.
- A row is named by facts, never by a sentence (schemas.HomeItemLabel): a category, the ZIP's
  official city, a request code, a topic, a first name (a pro's, or a request's holder's), a
  document type. Nothing a person typed, no contact, no street, no last name.
- `badge`: urgent once a row has waited longer than its card's target (targets.HomeTargets),
  new until then; none on a card without a target.
- A source that fails degrades only itself: its card answers `available` false with count 0
  (a name lookup: null in the labels; the reader's numbers: null), a warning is logged with
  ids and the error's class, the failed statement's transaction is rolled back and the next
  source reads in a new one. The others still answer.
- `version` is a digest of each card's availability, count, bounds, newest row and rows shown:
  ids and times only. It is the same while nothing changed, and it does not move when a badge
  turns urgent with time or when only the reader's own numbers change.
- Access: any active staff member (the router), who sees the cards whose rows they may open
  (#724): CARD_PERMISSIONS says which permission opens each, as the route behind its
  href_path asks for, and ADMIN_CARDS which are an admin's work. A card left out is neither
  listed nor read; nor is `me.followups_due`, its card's count, and `me.claimed_open` is null
  to an agent who cannot open a request. `me.resolved_today` counts what the reader did, and
  stays. The permissions are read on every call; if that read fails the whole board does,
  never one that shows more. Nothing here is an amount of money: the totals are in the
  metrics, for who may read them (#909).

Never logged: a name, a code or a label. Logs carry the staff member's id, the source's name
and the error's class.
"""

import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.board import Board, local_midnight
from app.config import Settings
from app.db_errors import summary_of
from app.modules.addresses.service import AddressService
from app.modules.adminhome.repository import HomeRepository
from app.modules.adminhome.schemas import (
    AdminHomeOut,
    HomeBadge,
    HomeCard,
    HomeCardKey,
    HomeItem,
    HomeItemLabel,
    HomeMe,
)
from app.modules.adminhome.targets import HomeTargets
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction, AuditMatch
from app.modules.categories.schemas import CategorySummary
from app.modules.categories.service import CategoryService
from app.modules.disputes.staff import open_disputes_board
from app.modules.ops.actions import OpsRecords
from app.modules.pros.service import ProDocumentType, ProService, ProVerificationStatus
from app.modules.requests.queue import RequestQueueReader
from app.modules.service_areas.schemas import zip5
from app.modules.service_areas.service import ServiceAreaService
from app.modules.staff.service import AgentPermissions
from app.modules.staff.types import Permission
from app.modules.support.service import TicketStatus, TicketTopic, open_tickets_board
from app.modules.users.service import UserService
from app.modules.users.types import PartyNames, UserAccount, UserRole

logger = logging.getLogger(__name__)

# The most rows a card shows.
ITEMS_PER_CARD: Final = 5

# Every card, in the order the response lists them.
CARD_ORDER: Final = (
    HomeCardKey.REQUESTS_WAITING,
    HomeCardKey.REQUESTS_STALLED,
    HomeCardKey.REQUESTS_UNATTENDED,
    HomeCardKey.FOLLOWUPS_DUE,
    HomeCardKey.PROS_PENDING,
    HomeCardKey.DOCUMENTS_REVIEW,
    HomeCardKey.DISPUTES_OPEN,
    HomeCardKey.SUPPORT_OPEN,
    HomeCardKey.CHATS_WAITING,
)

# The permissions that open a card's rows, any of them (#724): the ones the route behind the
# row's href_path takes. None: every staff member opens them. Every card says one or the
# other.
_REQUESTS: Final = frozenset({Permission.MANAGE_REQUESTS})
_PROS: Final = frozenset({Permission.APPROVE_PROS, Permission.REVIEW_DOCUMENTS})
_SUPPORT: Final = frozenset({Permission.SUPPORT_CHAT})
CARD_PERMISSIONS: Final[Mapping[HomeCardKey, frozenset[Permission] | None]] = {
    HomeCardKey.REQUESTS_WAITING: _REQUESTS,
    HomeCardKey.REQUESTS_STALLED: _REQUESTS,
    HomeCardKey.REQUESTS_UNATTENDED: _REQUESTS,
    HomeCardKey.FOLLOWUPS_DUE: _REQUESTS,
    HomeCardKey.PROS_PENDING: _PROS,
    HomeCardKey.DOCUMENTS_REVIEW: _PROS,
    HomeCardKey.DISPUTES_OPEN: None,
    HomeCardKey.SUPPORT_OPEN: _SUPPORT,
    HomeCardKey.CHATS_WAITING: _SUPPORT,
}
# The cards only an admin sees, whatever an agent's permissions: only an admin lets go of a
# request someone else holds.
ADMIN_CARDS: Final = frozenset({HomeCardKey.REQUESTS_UNATTENDED})

# What a staff member closed (`me.resolved_today`; Cesar, 2026-12-20), as the audit log holds
# it: a follow-up done, a dispute resolved, a pro approved or rejected, a ticket closed.
CLOSING_ACTIONS: Final = (
    AuditMatch(AuditAction.REQUEST_FOLLOWUP_DONE),
    AuditMatch(AuditAction.DISPUTE_RESOLVE),
    AuditMatch(
        AuditAction.PRO_PROFILE_SET_VERIFICATION,
        "verification_status",
        (ProVerificationStatus.APPROVED.value, ProVerificationStatus.REJECTED.value),
    ),
    AuditMatch(AuditAction.SUPPORT_TICKET_SET_STATUS, "status", (TicketStatus.CLOSED.value,)),
)


def utc_now() -> datetime:
    return datetime.now(UTC)


def home_cards_for(role: UserRole, permissions: frozenset[Permission]) -> tuple[HomeCardKey, ...]:
    """The cards a staff member with this role and these permissions sees, in the board's
    order. A card left out here is not read at all."""
    return tuple(
        key
        for key in CARD_ORDER
        if _opens(key, permissions) and (role is UserRole.ADMIN or key not in ADMIN_CARDS)
    )


def _opens(key: HomeCardKey, permissions: frozenset[Permission]) -> bool:
    any_of = CARD_PERMISSIONS[key]
    return any_of is None or not any_of.isdisjoint(permissions)


@dataclass(frozen=True)
class HomeConfig:
    targets: HomeTargets
    time_zone: str

    @classmethod
    def from_settings(cls, settings: Settings) -> "HomeConfig":
        return cls(
            targets=HomeTargets.from_settings(settings), time_zone=settings.business_time_zone
        )


@dataclass(frozen=True)
class _Row:
    """A row of a card before its names are read: ids, times and fixed values only."""

    id: uuid.UUID
    # Since when it waits: what the card's bounds and the badge count from.
    since: datetime
    created_at: datetime
    href_path: str
    due_at: datetime | None = None
    # The request's category, or every category of the pro.
    category_ids: tuple[uuid.UUID, ...] = ()
    zip_code: str | None = None
    # Whose first name the label carries: the pro's, or the request's holder's.
    user_id: uuid.UUID | None = None
    request_code: str | None = None
    topic: TicketTopic | None = None
    document_type: ProDocumentType | None = None


@dataclass(frozen=True)
class _Card:
    count: int
    oldest_at: datetime | None
    newest_at: datetime | None
    newest_id: uuid.UUID | None
    rows: tuple[_Row, ...]


@dataclass(frozen=True)
class _Names:
    """What the rows shown are named with; empty where a lookup failed or had nothing to read."""

    categories: Sequence[CategorySummary] = ()  # by slug
    cities: Mapping[str, str] = field(default_factory=dict)  # by 5-digit ZIP
    first_names: PartyNames | None = None

    def label(self, row: _Row) -> HomeItemLabel:
        own = set(row.category_ids)
        return HomeItemLabel(
            category=next((c for c in self.categories if c.id in own), None),
            city=self.cities.get(zip5(row.zip_code)) if row.zip_code else None,
            request_code=row.request_code,
            topic=row.topic,
            first_name=self.first_names.get(row.user_id)
            if self.first_names is not None and row.user_id is not None
            else None,
            document_type=row.document_type,
        )


_Source = Callable[[UserAccount, datetime], Awaitable[_Card]]


class AdminHomeService:
    def __init__(
        self,
        session: AsyncSession,
        config: HomeConfig,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._session = session
        self._config = config
        self._clock = clock
        self._requests = RequestQueueReader(session)
        self._ops = OpsRecords(session)
        self._pros = ProService(session)
        self._categories = CategoryService(session)
        self._areas = ServiceAreaService(session)
        self._users = UserService(session)
        self._home = HomeRepository(session)
        self._permissions = AgentPermissions(session)
        # A card with no source has no data yet (see the module doc).
        self._sources: Mapping[HomeCardKey, _Source] = {
            HomeCardKey.REQUESTS_WAITING: self._requests_waiting,
            HomeCardKey.REQUESTS_UNATTENDED: self._requests_unattended,
            HomeCardKey.FOLLOWUPS_DUE: self._followups_due,
            HomeCardKey.PROS_PENDING: self._pros_pending,
            HomeCardKey.DOCUMENTS_REVIEW: self._documents_review,
            HomeCardKey.DISPUTES_OPEN: self._disputes_open,
            HomeCardKey.SUPPORT_OPEN: self._support_open,
        }

    async def read(self, user: UserAccount) -> AdminHomeOut:
        """The board for `user`, a staff member the route checked (see the module doc). Ends
        its transaction."""
        now = self._clock()
        try:
            # Not guarded: without the permissions there is no board to show.
            permissions = await self._permissions.of(user)
            keys = home_cards_for(user.role, permissions)
            read: dict[HomeCardKey, _Card | None] = {}
            for key in keys:
                source = self._sources.get(key)
                if source is not None:
                    read[key] = await self._guarded(key.value, user, source(user, now))
            names = await self._names([card for card in read.values() if card], user)
            own = await self._guarded("me", user, self._own_numbers(user, now))
        finally:
            await self._session.rollback()
        followups = read.get(HomeCardKey.FOLLOWUPS_DUE)
        claimed_open, resolved_today = (None, None) if own is None else own
        if _REQUESTS.isdisjoint(permissions):
            claimed_open = None
        return AdminHomeOut(
            generated_at=now,
            version=_version([(key, read.get(key)) for key in keys]),
            cards=[self._card_out(key, read.get(key), names, now) for key in keys],
            me=HomeMe(
                claimed_open=claimed_open,
                followups_due=None if followups is None else followups.count,
                resolved_today=resolved_today,
            ),
        )

    async def _guarded[T](self, source: str, user: UserAccount, read: Awaitable[T]) -> T | None:
        """`read`'s answer; None when it fails, whatever the failure: the board answers
        without it. The transaction the failure left is rolled back, so the next source reads
        in a new one."""
        try:
            return await read
        # By class and SQLSTATE only: a database error's text can hold SQL literals.
        except Exception as error:  # noqa: BLE001
            await self._session.rollback()
            summary = summary_of(error)
            logger.warning(
                "admin_home_source_failed",
                extra={
                    "source": source,
                    "staff_id": str(user.id),
                    "error": type(error).__name__,
                    **(summary.as_extra() if summary is not None else {}),
                },
            )
            return None

    async def _requests_waiting(self, user: UserAccount, now: datetime) -> _Card:
        board = await self._requests.waiting_board(AddressService.zips(), ITEMS_PER_CARD)
        return _card(
            board,
            lambda row: _Row(
                id=row.id,
                since=row.created_at,
                created_at=row.created_at,
                href_path=f"/admin/requests/{row.id}",
                category_ids=() if row.category_id is None else (row.category_id,),
                zip_code=row.zip_code,
            ),
        )

    async def _requests_unattended(self, user: UserAccount, now: datetime) -> _Card:
        board = await self._requests.unattended_board(
            AgentPermissions.attending_ids(Permission.MANAGE_REQUESTS),
            AddressService.zips(),
            ITEMS_PER_CARD,
        )
        return _card(
            board,
            lambda row: _Row(
                id=row.id,
                since=row.created_at,
                created_at=row.created_at,
                href_path=f"/admin/requests/{row.id}",
                category_ids=() if row.category_id is None else (row.category_id,),
                zip_code=row.zip_code,
                user_id=row.holder_id,
            ),
        )

    async def _followups_due(self, user: UserAccount, now: datetime) -> _Card:
        board = await self._ops.due_board(
            user.id, time_zone=self._config.time_zone, now=now, limit=ITEMS_PER_CARD
        )
        return _card(
            board,
            lambda row: _Row(
                id=row.id,
                since=row.due_at,
                created_at=row.created_at,
                href_path=f"/admin/requests/{row.request_id}",
                due_at=row.due_at,
                request_code=row.public_code,
            ),
        )

    async def _pros_pending(self, user: UserAccount, now: datetime) -> _Card:
        board = await self._pros.pending_board(ITEMS_PER_CARD)
        return _card(
            board,
            lambda row: _Row(
                id=row.id,
                since=row.created_at,
                created_at=row.created_at,
                href_path=f"/admin/pros/{row.id}",
                category_ids=row.category_ids,
                user_id=row.user_id,
            ),
        )

    async def _documents_review(self, user: UserAccount, now: datetime) -> _Card:
        board = await self._pros.pending_documents_board(ITEMS_PER_CARD)
        return _card(
            board,
            lambda row: _Row(
                id=row.id,
                since=row.created_at,
                created_at=row.created_at,
                href_path=f"/admin/pros/{row.pro_id}",
                user_id=row.user_id,
                document_type=row.doc_type,
            ),
        )

    async def _disputes_open(self, user: UserAccount, now: datetime) -> _Card:
        board = await open_disputes_board(self._session, ITEMS_PER_CARD)
        return _card(
            board,
            lambda row: _Row(
                id=row.id,
                since=row.created_at,
                created_at=row.created_at,
                href_path=f"/admin/disputes/{row.id}",
                request_code=row.public_code,
            ),
        )

    async def _support_open(self, user: UserAccount, now: datetime) -> _Card:
        board = await open_tickets_board(self._session, ITEMS_PER_CARD)
        return _card(
            board,
            lambda row: _Row(
                id=row.id,
                since=row.created_at,
                created_at=row.created_at,
                href_path=f"/admin/support/{row.id}",
                topic=row.topic,
            ),
        )

    async def _own_numbers(self, user: UserAccount, now: datetime) -> tuple[int, int]:
        """(requests the reader holds that are still open, what they closed today)."""
        return await self._home.own_numbers(
            RequestQueueReader.claimed_open_count(user.id),
            AuditService.count_since(
                user.id, local_midnight(self._config.time_zone, now), CLOSING_ACTIONS
            ),
        )

    async def _names(self, cards: Sequence[_Card], user: UserAccount) -> _Names:
        """The names of the rows shown, one statement per kind and none for a kind no row
        needs."""
        rows = [row for card in cards for row in card.rows]
        category_ids = {category_id for row in rows for category_id in row.category_ids}
        zips = {row.zip_code for row in rows if row.zip_code is not None}
        user_ids = {row.user_id for row in rows if row.user_id is not None}
        categories = (
            await self._guarded("categories", user, self._categories.summaries(category_ids))
            if category_ids
            else None
        )
        cities = (
            await self._guarded("cities", user, self._areas.canonical_cities(zips))
            if zips
            else None
        )
        first_names = (
            await self._guarded("first_names", user, self._users.first_names(user_ids))
            if user_ids
            else None
        )
        return _Names(categories=categories or (), cities=cities or {}, first_names=first_names)

    def _card_out(
        self, key: HomeCardKey, card: _Card | None, names: _Names, now: datetime
    ) -> HomeCard:
        target = self._config.targets.of(key)
        target_seconds = None if target is None else int(target.total_seconds())
        if card is None:
            return HomeCard(
                key=key,
                available=False,
                count=0,
                oldest_at=None,
                newest_at=None,
                target_seconds=target_seconds,
                items=[],
            )
        return HomeCard(
            key=key,
            available=True,
            count=card.count,
            oldest_at=card.oldest_at,
            newest_at=card.newest_at,
            target_seconds=target_seconds,
            items=[
                HomeItem(
                    id=row.id,
                    label=names.label(row),
                    created_at=row.created_at,
                    due_at=row.due_at,
                    href_path=row.href_path,
                    badge=_badge(row.since, target, now),
                )
                for row in card.rows
            ],
        )


def _card[T](board: Board[T], row: Callable[[T], _Row]) -> _Card:
    return _Card(
        count=board.count,
        oldest_at=board.oldest_at,
        newest_at=board.newest_at,
        newest_id=board.newest_id,
        rows=tuple(row(item) for item in board.rows),
    )


def _badge(since: datetime, target: timedelta | None, now: datetime) -> HomeBadge | None:
    if target is None:
        return None
    return HomeBadge.URGENT if now - since > target else HomeBadge.NEW


def _version(cards: Sequence[tuple[HomeCardKey, _Card | None]]) -> str:
    """A digest of what the cards hold (see the module doc): ids, counts and times, never a
    name or a label."""
    lines = []
    for key, card in cards:
        if card is None:
            lines.append(f"{key.value}|-")
            continue
        lines.append(
            "|".join(
                [
                    key.value,
                    str(card.count),
                    _stamp(card.oldest_at),
                    _stamp(card.newest_at),
                    str(card.newest_id),
                    ",".join(str(row.id) for row in card.rows),
                ]
            )
        )
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:32]


def _stamp(moment: datetime | None) -> str:
    return "" if moment is None else moment.astimezone(UTC).isoformat()
