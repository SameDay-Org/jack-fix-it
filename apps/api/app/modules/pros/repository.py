import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Select, Subquery, delete, exists, func, or_, select, tuple_, update
from sqlalchemy import Sequence as DbSequence
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.board import Board, board_statement, read_board
from app.modules.pros.models import (
    PAYOUTS_READ_SEQUENCE,
    ProCategory,
    ProDocument,
    ProDocumentStatus,
    ProDocumentType,
    ProProfile,
    ProServiceArea,
    ProVerificationStatus,
)

# Only an approved profile with payouts enabled receives requests (context doc section 5).
_RECEIVES_REQUESTS = (
    ProProfile.verification_status == ProVerificationStatus.APPROVED,
    ProProfile.payouts_enabled,
)

# Where a page of the staff list starts: strictly before this (created_at, id).
Before = tuple[datetime, uuid.UUID]


@dataclass(frozen=True)
class PayoutsStored:
    """payouts_enabled as stored after a Stripe read's answer was recorded, and whether that
    answer changed it (an older read's answer changes nothing)."""

    payouts_enabled: bool
    changed: bool


@dataclass(frozen=True)
class DocumentSummary:
    """A pro's documents by status, superseded ones left out, and when the oldest one still
    pending was submitted (None with none pending)."""

    pending: int = 0
    approved: int = 0
    rejected: int = 0
    oldest_pending_at: datetime | None = None


@dataclass(frozen=True)
class PendingPro:
    """A profile waiting for the team's decision, as the home board names it (#777): the
    account (for its first name) and its categories."""

    id: uuid.UUID
    user_id: uuid.UUID
    created_at: datetime
    category_ids: tuple[uuid.UUID, ...]


@dataclass(frozen=True)
class PendingDocument:
    """A document waiting for review, as the home board names it (#777): whose and of
    which type. Never its file."""

    id: uuid.UUID
    pro_id: uuid.UUID
    user_id: uuid.UUID
    doc_type: ProDocumentType
    created_at: datetime


class ProProfileRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def users() -> Subquery:
        """Every profile's id (`pro_id`) and user id (`user_id`) only, as a subquery for
        another module's query."""
        return select(ProProfile.id.label("pro_id"), ProProfile.user_id.label("user_id")).subquery()

    @staticmethod
    def payable() -> Subquery:
        """The id (`pro_id`) of every profile a transfer can be made to (#68): staff approve
        it now, and it has a Stripe account with payouts enabled. A subquery for another
        module's query."""
        return (
            select(ProProfile.id.label("pro_id"))
            .where(
                ProProfile.verification_status == ProVerificationStatus.APPROVED,
                ProProfile.stripe_account_id.is_not(None),
                ProProfile.payouts_enabled,
            )
            .subquery()
        )

    async def dispatch_candidates(
        self, category_id: uuid.UUID, service_area_ids: Collection[uuid.UUID]
    ) -> list[ProProfile]:
        if not service_area_ids:
            return []
        in_category = select(ProCategory.pro_id).where(ProCategory.category_id == category_id)
        in_areas = select(ProServiceArea.pro_id).where(
            ProServiceArea.service_area_id.in_(service_area_ids)
        )
        statement = select(ProProfile).where(
            *_RECEIVES_REQUESTS,
            ProProfile.id.in_(in_category),
            ProProfile.id.in_(in_areas),
        )
        return list((await self._session.scalars(statement)).all())

    async def approved_in(
        self, category_id: uuid.UUID, service_area_ids: Collection[uuid.UUID]
    ) -> list[ProProfile]:
        """The approved profiles in the category and in one of the areas, payouts enabled or
        not: the pros staff may weigh for a request (#82)."""
        if not service_area_ids:
            return []
        in_category = select(ProCategory.pro_id).where(ProCategory.category_id == category_id)
        in_areas = select(ProServiceArea.pro_id).where(
            ProServiceArea.service_area_id.in_(service_area_ids)
        )
        statement = select(ProProfile).where(
            ProProfile.verification_status == ProVerificationStatus.APPROVED,
            ProProfile.id.in_(in_category),
            ProProfile.id.in_(in_areas),
        )
        return list((await self._session.scalars(statement)).all())

    async def with_coverage(
        self,
        pro_id: uuid.UUID,
        category_id: uuid.UUID,
        service_area_ids: Collection[uuid.UUID],
        *,
        lock: bool = False,
    ) -> tuple[ProProfile, bool, bool] | None:
        """(the profile, whether it lists the category, whether it lists one of the areas), in
        one query; None when no profile has this id (#82). `lock` (#511): the profile row, then
        its category row and its rows for these areas, FOR SHARE until the caller's transaction
        ends, in three queries: a change to any of them committed first is read, one made after
        waits for that commit."""
        if lock:
            return await self._locked_coverage(pro_id, category_id, service_area_ids)
        in_category = exists().where(
            ProCategory.pro_id == pro_id, ProCategory.category_id == category_id
        )
        in_area = exists().where(
            ProServiceArea.pro_id == pro_id,
            ProServiceArea.service_area_id.in_(service_area_ids),
        )
        statement = select(ProProfile, in_category, in_area).where(ProProfile.id == pro_id)
        row = (await self._session.execute(statement)).one_or_none()
        return None if row is None else (row[0], bool(row[1]), bool(row[2]))

    async def _locked_coverage(
        self, pro_id: uuid.UUID, category_id: uuid.UUID, service_area_ids: Collection[uuid.UUID]
    ) -> tuple[ProProfile, bool, bool] | None:
        # The profile first: every writer of a profile, its categories or its areas locks the
        # profile's row FOR UPDATE before anything else, so these waits never cross.
        profile = await self._session.scalar(
            select(ProProfile)
            .where(ProProfile.id == pro_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        if profile is None:
            return None
        in_category = await self._session.scalar(
            select(ProCategory.pro_id)
            .where(ProCategory.pro_id == pro_id, ProCategory.category_id == category_id)
            .with_for_update(read=True)
        )
        in_area: list[uuid.UUID] = []
        if service_area_ids:
            in_area = list(
                (
                    await self._session.scalars(
                        select(ProServiceArea.service_area_id)
                        .where(
                            ProServiceArea.pro_id == pro_id,
                            ProServiceArea.service_area_id.in_(service_area_ids),
                        )
                        .order_by(ProServiceArea.service_area_id)
                        .with_for_update(read=True)
                    )
                ).all()
            )
        return profile, in_category is not None, bool(in_area)

    @staticmethod
    def photo_keys_among(keys: Collection[str]) -> Select[str | None]:
        """The photo keys among `keys` that profiles hold, for another module's query."""
        return select(ProProfile.photo_key).where(ProProfile.photo_key.in_(keys))

    async def get_id_by_user_id(self, user_id: uuid.UUID) -> uuid.UUID | None:
        return await self._session.scalar(
            select(ProProfile.id).where(ProProfile.user_id == user_id)
        )

    async def public_fields(
        self, pro_ids: Collection[uuid.UUID], *, hireable_only: bool
    ) -> list[tuple[uuid.UUID, uuid.UUID, int | None, ProVerificationStatus]]:
        """(id, user_id, years_of_experience, verification_status) only: never the bio, the
        photo key or the Stripe account. With `hireable_only`, only the pros who still receive
        requests (approved, payouts enabled): the others cannot be hired or paid out (#189).
        The rating and the jobs completed are computed by the reviews module (#78): the stored
        rating_avg and jobs_count columns are never read."""
        if not pro_ids:
            return []
        hireable = _RECEIVES_REQUESTS if hireable_only else ()
        statement = select(
            ProProfile.id,
            ProProfile.user_id,
            ProProfile.years_of_experience,
            ProProfile.verification_status,
        ).where(ProProfile.id.in_(pro_ids), *hireable)
        return [
            (row[0], row[1], row[2], row[3])
            for row in (await self._session.execute(statement)).all()
        ]

    @staticmethod
    def photos(
        user_ids: Collection[uuid.UUID] | None, deleted_users: Select[uuid.UUID]
    ) -> Select[uuid.UUID, str | None]:
        """(owner_id, file_key) of the profiles with a photo among `user_ids` (None: all),
        leaving out the accounts among `deleted_users`, as a statement."""
        statement = select(
            ProProfile.user_id.label("owner_id"), ProProfile.photo_key.label("file_key")
        ).where(ProProfile.photo_key.is_not(None), ProProfile.user_id.not_in(deleted_users))
        return statement if user_ids is None else statement.where(ProProfile.user_id.in_(user_ids))

    async def visible_profile(
        self, pro_id: uuid.UUID, active_users: Select[uuid.UUID]
    ) -> tuple[uuid.UUID, str | None, int | None, datetime, list[uuid.UUID]] | None:
        """(user_id, bio, years_of_experience, created_at, category ids) of the profile when
        it is approved and its account is among `active_users`; None otherwise (no such
        profile, pending, rejected, an account suspended or no longer a pro's): one statement
        whatever the reason (#78)."""
        statement = (
            select(
                ProProfile.user_id,
                ProProfile.bio,
                ProProfile.years_of_experience,
                ProProfile.created_at,
                func.array_agg(ProCategory.category_id).filter(
                    ProCategory.category_id.is_not(None)
                ),
            )
            .outerjoin(ProCategory, ProCategory.pro_id == ProProfile.id)
            .where(
                ProProfile.id == pro_id,
                ProProfile.verification_status == ProVerificationStatus.APPROVED,
                ProProfile.user_id.in_(active_users),
            )
            .group_by(ProProfile.id)
        )
        row = (await self._session.execute(statement)).one_or_none()
        if row is None:
            return None
        user_id, bio, years, created_at, category_ids = row
        # array_agg over no row is NULL.
        return user_id, bio, years, created_at, list(category_ids or [])

    async def public_details(
        self, pro_id: uuid.UUID
    ) -> tuple[str | None, datetime, list[uuid.UUID]] | None:
        """(bio, created_at, category ids) of one profile, in one query, for the profile a
        customer sees (#53): never the photo key, the documents, the service areas or the
        Stripe account. None when there is no such profile."""
        statement = (
            select(
                ProProfile.bio,
                ProProfile.created_at,
                func.array_agg(ProCategory.category_id).filter(
                    ProCategory.category_id.is_not(None)
                ),
            )
            .outerjoin(ProCategory, ProCategory.pro_id == ProProfile.id)
            .where(ProProfile.id == pro_id)
            .group_by(ProProfile.id)
        )
        row = (await self._session.execute(statement)).one_or_none()
        if row is None:
            return None
        bio, created_at, category_ids = row
        # array_agg over no row is NULL.
        return bio, created_at, list(category_ids or [])

    async def insert_if_missing(self, user_id: uuid.UUID) -> bool:
        """Creates the user's empty profile (pending); True when this call created it.

        ON CONFLICT (user_id) DO NOTHING: of two concurrent first calls, one inserts and the
        other finds the row, with no unique violation.
        """
        statement = (
            insert(ProProfile)
            .values(user_id=user_id)
            .on_conflict_do_nothing(index_elements=[ProProfile.user_id])
            .returning(ProProfile.id)
        )
        return (await self._session.scalar(statement)) is not None

    async def set_photo_if_missing(self, user_id: uuid.UUID, key: str) -> bool:
        """Sets the profile's photo only while it has none; True when this call set it."""
        result = await self._session.execute(
            update(ProProfile)
            .where(ProProfile.user_id == user_id, ProProfile.photo_key.is_(None))
            .values(photo_key=key)
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]  # CursorResult of an UPDATE

    async def get_by_user_id(self, user_id: uuid.UUID, *, lock: bool = False) -> ProProfile | None:
        """`lock`: FOR UPDATE until the transaction ends, so two edits of one profile run one
        after the other (their set replacements would otherwise collide)."""
        statement = select(ProProfile).where(ProProfile.user_id == user_id)
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(statement)

    async def get_by_id(self, pro_id: uuid.UUID, *, lock: bool = False) -> ProProfile | None:
        """`lock`: FOR UPDATE until the transaction ends."""
        statement = select(ProProfile).where(ProProfile.id == pro_id)
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(statement)

    async def get_by_stripe_account_id(
        self, account_id: str, *, lock: bool = False
    ) -> ProProfile | None:
        """The profile holding this Stripe account (unique). `lock`: FOR UPDATE until the
        transaction ends."""
        statement = select(ProProfile).where(ProProfile.stripe_account_id == account_id)
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(statement)

    async def fee_override_bps(self, pro_id: uuid.UUID) -> int | None:
        """The pro's fee override, read as a column and never as the entity: a profile already
        in the session (a payment loads cards, a quote loads the pro) would hand back a value
        loaded before a newer commit. NULL, or no such pro: None."""
        return await self._session.scalar(
            select(ProProfile.fee_override_bps).where(ProProfile.id == pro_id)
        )

    async def set_fee_override(self, pro_id: uuid.UUID, bps: int | None) -> None:
        """Writes the pro's fee override (#716); None clears it. The caller holds the row's
        lock (get_by_id) and has checked what its role may set."""
        await self._session.execute(
            update(ProProfile)
            .where(ProProfile.id == pro_id)
            .values(fee_override_bps=bps, updated_at=func.now())
        )

    async def set_stripe_account_id(self, pro_id: uuid.UUID, account_id: str) -> None:
        await self._session.execute(
            update(ProProfile)
            .where(ProProfile.id == pro_id)
            .values(stripe_account_id=account_id, updated_at=func.now())
        )

    async def set_stripe_account_requested_now(self, pro_id: uuid.UUID) -> None:
        await self._session.execute(
            update(ProProfile)
            .where(ProProfile.id == pro_id)
            .values(stripe_account_requested_at=func.now(), updated_at=func.now())
        )

    async def clear_stripe_account_requested(self, pro_id: uuid.UUID) -> None:
        await self._session.execute(
            update(ProProfile)
            .where(ProProfile.id == pro_id)
            .values(stripe_account_requested_at=None, updated_at=func.now())
        )

    async def next_payouts_read(self) -> int:
        """The number of a Stripe account read about to start (#524): a read that starts later
        draws a higher one. Not transactional: a rolled-back read leaves a gap, nothing else."""
        statement = select(DbSequence(PAYOUTS_READ_SEQUENCE).next_value())
        return (await self._session.execute(statement)).scalar_one()

    async def record_payouts_read(
        self, pro_id: uuid.UUID, enabled: bool, read: int
    ) -> PayoutsStored | None:
        """Stores what Stripe read number `read` said of the account's payouts, unless a later
        read's answer is already stored: the last read wins, whichever answer lands last. The
        row is locked for this write only, never over a Stripe call. Only a change of the value
        touches updated_at. None when no profile has this id; the caller commits."""
        row = (
            await self._session.execute(
                select(ProProfile.payouts_enabled, ProProfile.payouts_read_seq)
                .where(ProProfile.id == pro_id)
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            return None
        stored, stored_read = row
        if stored_read is not None and stored_read > read:
            return PayoutsStored(payouts_enabled=stored, changed=False)
        changed = stored != enabled
        # The column's onupdate would stamp updated_at on the read number alone: an unchanged
        # answer keeps it as it is, set to itself (#524 round 1).
        values: dict[str, object] = {"payouts_read_seq": read, "updated_at": ProProfile.updated_at}
        if changed:
            values |= {"payouts_enabled": enabled, "updated_at": func.now()}
        await self._session.execute(
            update(ProProfile).where(ProProfile.id == pro_id).values(values)
        )
        return PayoutsStored(payouts_enabled=enabled, changed=changed)

    async def receives_requests(self, pro_id: uuid.UUID) -> bool:
        statement = select(exists().where(ProProfile.id == pro_id, *_RECEIVES_REQUESTS))
        return bool(await self._session.scalar(statement))

    async def category_ids(self, pro_id: uuid.UUID) -> list[uuid.UUID]:
        statement = select(ProCategory.category_id).where(ProCategory.pro_id == pro_id)
        return list((await self._session.scalars(statement)).all())

    async def service_area_ids(self, pro_id: uuid.UUID) -> list[uuid.UUID]:
        statement = select(ProServiceArea.service_area_id).where(ProServiceArea.pro_id == pro_id)
        return list((await self._session.scalars(statement)).all())

    async def staff_page(
        self,
        *,
        status: ProVerificationStatus,
        limit: int,
        before: Before | None,
        left_out: Select[uuid.UUID] | None,
    ) -> list[ProProfile]:
        """The profiles in `status` for staff (#41), newest first by (created_at, id), after
        the cursor, leaving out the accounts among `left_out` (None: none, #607)."""
        statement = select(ProProfile).where(ProProfile.verification_status == status)
        if left_out is not None:
            statement = statement.where(ProProfile.user_id.not_in(left_out))
        if before is not None:
            statement = statement.where(
                tuple_(ProProfile.created_at, ProProfile.id) < tuple_(*before)
            )
        statement = statement.order_by(ProProfile.created_at.desc(), ProProfile.id.desc())
        return list((await self._session.scalars(statement.limit(limit))).all())

    async def count_by_status(
        self, *, left_out: Select[uuid.UUID], left_out_of: ProVerificationStatus
    ) -> dict[ProVerificationStatus, int]:
        """How many profiles each verification status has, the accounts among `left_out` not
        counted in `left_out_of` (#607); a status with none is left out."""
        statement = (
            select(ProProfile.verification_status, func.count())
            .where(
                or_(
                    ProProfile.verification_status != left_out_of,
                    ProProfile.user_id.not_in(left_out),
                )
            )
            .group_by(ProProfile.verification_status)
        )
        return {status: count for status, count in (await self._session.execute(statement)).all()}

    async def pending_board(self, *, left_out: Select[uuid.UUID], limit: int) -> Board[PendingPro]:
        """The profiles waiting for a decision (count_by_status's pending: the accounts
        among `left_out` not counted, #607), the newest first, each with its category ids,
        for the home board (#777). One statement."""
        trades = (
            select(func.array_agg(ProCategory.category_id))
            .where(ProCategory.pro_id == ProProfile.id)
            .scalar_subquery()
        )
        statement = board_statement(
            select(ProProfile.id, ProProfile.user_id, ProProfile.created_at, trades).where(
                ProProfile.verification_status == ProVerificationStatus.PENDING,
                ProProfile.user_id.not_in(left_out),
            ),
            ProProfile.id,
            ProProfile.created_at,
            oldest_first=False,
            limit=limit,
        )
        return await read_board(
            self._session,
            statement,
            lambda row: PendingPro(row[0], row[1], row[2], tuple(row[3] or ())),
        )

    async def category_ids_of(
        self, pro_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[uuid.UUID]]:
        """The category ids of each of these profiles, in one query; a profile with none is
        left out."""
        if not pro_ids:
            return {}
        statement = select(ProCategory.pro_id, ProCategory.category_id).where(
            ProCategory.pro_id.in_(pro_ids)
        )
        found: dict[uuid.UUID, list[uuid.UUID]] = {}
        for pro_id, category_id in (await self._session.execute(statement)).all():
            found.setdefault(pro_id, []).append(category_id)
        return found

    async def service_area_counts(self, pro_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, int]:
        """How many areas each of these profiles serves, in one query; none is left out."""
        if not pro_ids:
            return {}
        statement = (
            select(ProServiceArea.pro_id, func.count())
            .where(ProServiceArea.pro_id.in_(pro_ids))
            .group_by(ProServiceArea.pro_id)
        )
        return {pro_id: count for pro_id, count in (await self._session.execute(statement)).all()}

    async def set_verification(
        self,
        pro_id: uuid.UUID,
        status: ProVerificationStatus,
        *,
        reason: str | None,
        reviewed_by: uuid.UUID,
    ) -> ProProfile:
        """Writes staff's decision (#41) in one statement: the status, why (None clears it),
        who and when by the database clock. Returns the profile as written. The caller holds
        the row's lock (get_by_id)."""
        statement = (
            update(ProProfile)
            .where(ProProfile.id == pro_id)
            .values(
                verification_status=status,
                rejection_reason=reason,
                reviewed_by=reviewed_by,
                reviewed_at=func.now(),
                updated_at=func.now(),
            )
            .returning(ProProfile)
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one()

    async def replace_categories(self, pro_id: uuid.UUID, ids: Sequence[uuid.UUID]) -> None:
        await self._session.execute(delete(ProCategory).where(ProCategory.pro_id == pro_id))
        self._session.add_all(ProCategory(pro_id=pro_id, category_id=i) for i in ids)
        await self._session.flush()

    async def replace_service_areas(self, pro_id: uuid.UUID, ids: Sequence[uuid.UUID]) -> None:
        await self._session.execute(delete(ProServiceArea).where(ProServiceArea.pro_id == pro_id))
        self._session.add_all(ProServiceArea(pro_id=pro_id, service_area_id=i) for i in ids)
        await self._session.flush()


class ProDocumentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def pending_board(self, limit: int) -> Board[PendingDocument]:
        """The documents waiting for review, the newest first, each with its pro's
        account, for the home board (#777). A deleted account has none: its documents go
        with it (pros.erasure). One statement."""
        statement = board_statement(
            select(
                ProDocument.id,
                ProDocument.pro_id,
                ProProfile.user_id,
                ProDocument.doc_type,
                ProDocument.created_at,
            )
            .join(ProProfile, ProProfile.id == ProDocument.pro_id)
            .where(ProDocument.status == ProDocumentStatus.PENDING),
            ProDocument.id,
            ProDocument.created_at,
            oldest_first=False,
            limit=limit,
        )
        return await read_board(
            self._session,
            statement,
            lambda row: PendingDocument(row[0], row[1], row[2], row[3], row[4]),
        )

    @staticmethod
    def file_keys_among(keys: Collection[str]) -> Select[str]:
        """The file keys among `keys` that documents hold (superseded ones too), for another
        module's query."""
        return select(ProDocument.file_key).where(ProDocument.file_key.in_(keys))

    async def supersede_pending(self, pro_id: uuid.UUID, doc_type: ProDocumentType) -> int:
        """Marks the pending documents of this type superseded; returns how many."""
        result = await self._session.execute(
            update(ProDocument)
            .where(
                ProDocument.pro_id == pro_id,
                ProDocument.doc_type == doc_type,
                ProDocument.status == ProDocumentStatus.PENDING,
            )
            .values(status=ProDocumentStatus.SUPERSEDED, updated_at=func.now())
        )
        return int(result.rowcount)  # type: ignore[attr-defined]  # CursorResult of an UPDATE

    async def add(self, document: ProDocument) -> ProDocument:
        """Inserts now (flush), so a reused file key surfaces here as a unique violation."""
        self._session.add(document)
        await self._session.flush()
        await self._session.refresh(document)
        return document

    async def current_of(self, pro_id: uuid.UUID) -> list[ProDocument]:
        """The pro's documents except superseded ones, newest first."""
        statement = (
            select(ProDocument)
            .where(
                ProDocument.pro_id == pro_id,
                ProDocument.status != ProDocumentStatus.SUPERSEDED,
            )
            .order_by(ProDocument.created_at.desc(), ProDocument.id.desc())
        )
        return list((await self._session.scalars(statement)).all())

    async def summaries(self, pro_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, DocumentSummary]:
        """Each of these pros' documents by status, superseded ones left out, in one query; a
        pro with no document is left out."""
        if not pro_ids:
            return {}
        statement = (
            select(
                ProDocument.pro_id,
                ProDocument.status,
                func.count(),
                func.min(ProDocument.created_at),
            )
            .where(
                ProDocument.pro_id.in_(pro_ids),
                ProDocument.status != ProDocumentStatus.SUPERSEDED,
            )
            .group_by(ProDocument.pro_id, ProDocument.status)
        )
        counts: dict[uuid.UUID, dict[ProDocumentStatus, int]] = {}
        oldest_pending: dict[uuid.UUID, datetime] = {}
        for pro_id, status, count, oldest in (await self._session.execute(statement)).all():
            counts.setdefault(pro_id, {})[status] = count
            if status == ProDocumentStatus.PENDING:
                oldest_pending[pro_id] = oldest
        return {
            pro_id: DocumentSummary(
                pending=by_status.get(ProDocumentStatus.PENDING, 0),
                approved=by_status.get(ProDocumentStatus.APPROVED, 0),
                rejected=by_status.get(ProDocumentStatus.REJECTED, 0),
                oldest_pending_at=oldest_pending.get(pro_id),
            )
            for pro_id, by_status in counts.items()
        }

    async def get_of_pro_for_update(
        self, pro_id: uuid.UUID, document_id: uuid.UUID
    ) -> ProDocument | None:
        """The pro's document as last committed, its row locked until the caller's transaction
        ends: two reviews of one document run one after the other. None when the pro has no
        such document."""
        statement = (
            select(ProDocument)
            .where(ProDocument.id == document_id, ProDocument.pro_id == pro_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def set_review(
        self,
        document_id: uuid.UUID,
        status: ProDocumentStatus,
        *,
        reason: str | None,
        reviewed_by: uuid.UUID,
    ) -> ProDocument:
        """Writes staff's review (#41) in one statement: the status, why, who and when by the
        database clock. Returns the document as written. The caller holds the row's lock
        (get_of_pro_for_update)."""
        statement = (
            update(ProDocument)
            .where(ProDocument.id == document_id)
            .values(
                status=status,
                rejection_reason=reason,
                reviewed_by=reviewed_by,
                reviewed_at=func.now(),
                updated_at=func.now(),
            )
            .returning(ProDocument)
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one()
