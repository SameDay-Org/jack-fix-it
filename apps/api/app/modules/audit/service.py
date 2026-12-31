"""The audit log of staff actions on money (#58, Vault round 1 B2; docs/mvp-plan.md).

Every staff override of a payment or payout account (scripts/resolve_payment_intent.py,
scripts/resolve_payout_account.py) names its operator, an active admin, and writes one row
here in the same transaction as the change: `record` checks the operator again, inserts and
flushes the row, and the caller commits both. An audit write that fails, or an operator who is
no longer an active admin, rolls the change back. A refusal or a dry run writes nothing. Rows
are append-only (a trigger refuses UPDATE, DELETE and TRUNCATE).

What came of such an action later, when the money moves only once a provider finishes it (a
dispute's refund, #433 round 1), is recorded through `record_outcome`, under the admin whose
action it is: no role check again, since the outcome happened whatever their role is now.

Staff reads of what only staff may see are audited too (#72: the originals of redacted chat
messages): `record_read` writes the row of a read by an active agent or admin, and the caller
commits it before answering, so nothing is shown unaudited.

Staff management by an admin (#721: inviting a BDC agent, sending the invite again) goes through
`record`, the admin checked again in the transaction; the agent's acceptance of the invite
through `record_staff_action`, as the agent.

Staff actions that are not about money and that the BDC takes too (#274: a support ticket's
status; #41: the review of a pro's documents and profile) go through `record_staff_action`:
the actor must be an active agent or admin as this transaction reads the account (a caller
that never checked a role is refused here), and the row is flushed in the caller's
transaction, as for `record`. One action about money goes through it as well, because the BDC
takes it too: a pro's fee override (#716), whose caller decides what each role may set
(pros/fee_override.py) with the role `current_staff` reads, before it writes.

Admins read the log itself (#727: a staff member's activity, the search of the whole log):
`entries` and `counts_by_action`, for the activity module, whose routes take an admin only. Those
reads are NOT audited: a row per look would bury what was done under who looked at it, in the
very log being read. The activity module logs who read whose rows and of which days, and how
many rows a list answered. The rows do show `reason`, staff's free text (a dispute's resolution
note among it, shown elsewhere only by the dispute's own audited read). Its contact details are
masked before it is stored (app.redaction, #984), and `entries` masks them on every read too: a
row written before, or by hand in SQL, holds what was typed and is never rewritten.

before and after carry ids, statuses, Stripe object ids and ISO timestamps only: never PII
(names, emails, phones, addresses) or secrets.
"""

import asyncio
import uuid
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import datetime

from sqlalchemy import ColumnElement, Select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.repository import AuditRepository, Before
from app.modules.audit.types import (
    SYSTEM_ACTIONS,
    ActorNotStaffError,
    AuditAction,
    AuditEntity,
    AuditEntityType,
    AuditEntry,
    AuditMatch,
    AuditRows,
    AuditState,
    Operator,
    OperatorNotAdminError,
    ReaderNotStaffError,
)
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole, UserStatus
from app.redaction import redact_contacts, without_contacts


def _active_staff(account: UserAccount | None) -> bool:
    return (
        account is not None
        and account.role in (UserRole.AGENT, UserRole.ADMIN)
        and account.status == UserStatus.ACTIVE
    )


def _active_admin(account: UserAccount | None) -> bool:
    return (
        account is not None
        and account.role == UserRole.ADMIN
        and account.status == UserStatus.ACTIVE
    )


def _masked(entries: Sequence[AuditEntry]) -> list[AuditEntry]:
    """The rows, the contact details app.redaction recognizes in their reasons masked as in the
    chat (#72). Pure CPU, for a worker thread."""
    return [
        entry if entry.reason is None else replace(entry, reason=redact_contacts(entry.reason).text)
        for entry in entries
    ]


async def _to_store(reason: str | None) -> str | None:
    """What staff typed as a reason, its contacts masked before it is written: a row is never
    rewritten, so what is typed in one outlives the account it is about (#984). In a worker
    thread, as the reads."""
    return None if reason is None else await asyncio.to_thread(without_contacts, reason)


class AuditService:
    def __init__(self, session: AsyncSession) -> None:
        self._audit = AuditRepository(session)
        self._users = UserService(session)

    @staticmethod
    def count_since(
        actor_id: uuid.UUID,
        since: datetime | ColumnElement[datetime],
        matches: Sequence[AuditMatch],
    ) -> Select[int]:
        """How many of the actions `matches` names `actor_id` took from `since` on, as a
        statement for another module's query (#777: what a staff member closed today, on
        the panel's home). A count only: no row, value or reason leaves the log. The
        caller passes its own reader as `actor_id`, never an id from a request."""
        return AuditRepository.count_since(actor_id, since, matches)

    @staticmethod
    def count_all_since(
        since: datetime | ColumnElement[datetime], actions: Sequence[AuditAction]
    ) -> Select[int]:
        """How many of `actions` any staff member took from `since` on, as a statement for
        another module's query (#818: the support replies' daily email cap). A count only: no
        row, value or reason leaves the log."""
        return AuditRepository.count_all_since(since, actions)

    @staticmethod
    def count_by_actor_since(
        actor_user_id: uuid.UUID,
        since: datetime | ColumnElement[datetime],
        actions: Sequence[AuditAction],
    ) -> Select[int]:
        """How many of `actions` this staff member took from `since` on, as a statement for
        another module's query (#829: one member's share of the support replies' daily emails).
        A count only: no row, value or reason leaves the log."""
        return AuditRepository.count_by_actor_since(actor_user_id, since, actions)

    async def entries(
        self, rows: AuditRows, *, limit: int, before: Before | None
    ) -> list[AuditEntry]:
        """Up to `limit` rows of the log, newest first, strictly before the cursor's position,
        for an admin (#727): anyone's rows, so the caller checks the reader's role. The contact
        details in a reason are masked. Not audited (the module's docstring says why)."""
        found = await self._audit.entries(rows, limit=limit, before=before)
        # The whole page in a worker thread (#528): the event loop serves other calls meanwhile.
        return await asyncio.to_thread(_masked, found)

    async def counts_by_action(self, rows: AuditRows) -> dict[str, int]:
        """How many rows of the log hold each action, for an admin (#727), as `entries` reads
        them: the caller checks the reader's role."""
        return await self._audit.counts_by_action(rows)

    async def entities_with(
        self,
        action: AuditAction,
        entity_type: AuditEntityType,
        entity_ids: Collection[uuid.UUID],
    ) -> set[uuid.UUID]:
        """Which of these entities `action` was ever taken on, by anyone (#724: the agents whose
        permissions an admin has set). Ids only: no row, value or reason leaves the log."""
        return await self._audit.entities_with(action, entity_type, entity_ids)

    @staticmethod
    def count_for_entity_since(
        entity: AuditEntity,
        since: datetime | ColumnElement[datetime],
        actions: Sequence[AuditAction],
    ) -> Select[int]:
        """How many of `actions` were recorded about `entity` from `since` on, as a statement for
        another module's query (#878: the email answers stored on one support ticket in the last
        day). A count only: no row, value or reason leaves the log."""
        return AuditRepository.count_for_entity_since(entity.type.value, entity.id, since, actions)

    async def admin_operator(self, email: str) -> uuid.UUID | None:
        """The user id of the active admin account with this email; None for anyone else
        (unknown, another role, suspended)."""
        account = await self._users.get_by_email(email.strip().lower())
        return account.id if account is not None and _active_admin(account) else None

    async def record(
        self,
        operator: Operator,
        action: AuditAction,
        entity: AuditEntity,
        before: AuditState,
        after: AuditState,
    ) -> None:
        """Adds the action's row to the caller's transaction and flushes it, so a failure
        surfaces before the caller commits the change it describes. OperatorNotAdminError when
        the operator is no longer an active admin (demoted or suspended since the check)."""
        if not _active_admin(await self._users.get_by_id(operator.user_id)):
            raise OperatorNotAdminError
        await self._audit.add(
            actor_user_id=operator.user_id,
            action=action.value,
            entity_type=entity.type.value,
            entity_id=entity.id,
            before=before,
            after=after,
            reason=await _to_store(operator.reason),
        )

    async def active_staff(self, user_id: uuid.UUID) -> bool:
        """Whether the user is an active agent or admin as last committed, read now and
        share-locked until the caller's transaction ends, as active_admin: a staff member
        demoted or suspended since they were authenticated is seen, and cannot be demoted
        before the commit of what this guards (#82)."""
        return await self.current_staff(user_id) is not None

    async def current_staff(self, user_id: uuid.UUID) -> UserAccount | None:
        """The user's account when they are an active agent or admin as last committed, read
        now and share-locked until the caller's transaction ends (as active_staff); None for
        anyone else. Its role is the one to decide with: the role a token was issued with can
        be older than a demotion committed since (#499 round 1)."""
        account = await self._users.get_current_shared(user_id)
        return account if _active_staff(account) else None

    async def active_admin(self, user_id: uuid.UUID) -> bool:
        """Whether the user is an active admin as last committed, read now and share-locked
        until the caller's transaction ends: an admin demoted or suspended since an earlier
        check (during a provider call) is seen, and cannot be demoted between this check and
        the commit of what it guards (#433 round 2)."""
        return _active_admin(await self._users.get_current_shared(user_id))

    async def record_outcome(
        self,
        actor_id: uuid.UUID,
        action: AuditAction,
        entity: AuditEntity,
        before: AuditState,
        after: AuditState,
        *,
        reason: str | None = None,
    ) -> None:
        """Adds the row of what came of a money action an active admin already took, and that
        `record` audited when they took it (#433 round 1: a dispute's refund, which Stripe
        finishes later), or that a staff script checked them for when it started (#450 round 2:
        a refund repair the operator confirmed and that was refused, the loss of their admin
        role included), to the caller's transaction and flushes it. `actor_id` is that admin
        (or the admin acting on it now), taken from the row that holds the action or the
        script's checked operator, never from a request. No role check: the outcome happened
        whatever the admin's role is now, and refusing to record it would leave money moved, or
        a refused attempt, with no row. It authorizes nothing."""
        await self._audit.add(
            actor_user_id=actor_id,
            action=action.value,
            entity_type=entity.type.value,
            entity_id=entity.id,
            before=before,
            after=after,
            reason=await _to_store(reason),
        )

    async def record_party_action(
        self,
        actor_id: uuid.UUID,
        action: AuditAction,
        entity: AuditEntity,
        before: AuditState,
        after: AuditState,
    ) -> None:
        """Adds the row of a money action a job's own customer or pro took on it (#69: a
        cancel, with the refund and the fee it decides) to the caller's transaction and flushes
        it, so a failure surfaces before the caller commits the change it describes. No role
        check here: the caller proved, under the job's lock, that `actor_id` is that party.
        Ids, statuses, amounts and codes only: never their free text."""
        await self._audit.add(
            actor_user_id=actor_id,
            action=action.value,
            entity_type=entity.type.value,
            entity_id=entity.id,
            before=before,
            after=after,
            reason=None,
        )

    async def record_staff_action(
        self,
        actor_id: uuid.UUID,
        action: AuditAction,
        entity: AuditEntity,
        before: AuditState,
        after: AuditState,
        *,
        reason: str | None = None,
    ) -> None:
        """Adds the row of an action any staff member may take (the BDC's agents included) to
        the caller's transaction and flushes it, so a failure surfaces before the caller
        commits the change it describes. ActorNotStaffError when the actor is not an active
        agent or admin, as this transaction reads the account: the route checked the role
        already, so this refuses a caller that did not. `reason` is why, its contacts already
        masked (#41: why a document or a pro was rejected). It authorizes no amount and no
        rate: a pro's fee override (#716), the one money action the BDC takes, comes through
        here only after its caller checked the role's own range under the profile's lock.
        Every other money override goes through `record`, which takes an admin only."""
        if not _active_staff(await self._users.get_by_id(actor_id)):
            raise ActorNotStaffError
        await self._audit.add(
            actor_user_id=actor_id,
            action=action.value,
            entity_type=entity.type.value,
            entity_id=entity.id,
            before=before,
            after=after,
            reason=await _to_store(reason),
        )

    async def record_system_event(
        self, action: AuditAction, entity: AuditEntity, before: AuditState, after: AuditState
    ) -> None:
        """Adds the row of something the system did on an event from outside, with NO actor
        (#878: a person's email answer stored on a support ticket), to the caller's transaction
        and flushes it, so a failure surfaces before the caller commits the change it describes.
        Only for SYSTEM_ACTIONS: any other action raises ValueError here, and the table's CHECK
        refuses it too, so nothing a person did can be written without them. Ids, statuses and
        counts only: never text or an address."""
        if action not in SYSTEM_ACTIONS:
            raise ValueError("not a system action")
        await self._audit.add(
            actor_user_id=None,
            action=action.value,
            entity_type=entity.type.value,
            entity_id=entity.id,
            before=before,
            after=after,
            reason=None,
        )

    async def record_read(
        self, reader_id: uuid.UUID, action: AuditAction, entity: AuditEntity, read: AuditState
    ) -> None:
        """Adds the row of a staff read to the caller's transaction and flushes it; `read`
        says what was shown (ids and counts). ReaderNotStaffError when the reader is not an
        active agent or admin."""
        if not _active_staff(await self._users.get_by_id(reader_id)):
            raise ReaderNotStaffError
        await self._audit.add(
            actor_user_id=reader_id,
            action=action.value,
            entity_type=entity.type.value,
            entity_id=entity.id,
            before={},
            after=read,
            reason=None,
        )
