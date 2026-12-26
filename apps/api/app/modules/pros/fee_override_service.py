"""Staff set, change or clear one pro's fee override (#716, fee override part 2): the only
writer of `pro_profiles.fee_override_bps`. What each role may set is pros/fee_override.py; the
route takes an admin, or an agent with edit_pro_fee (#724).

One transaction, in this order:
1. the profile's row, FOR UPDATE (404 without one): two changes of one pro take turns, and
   the stored value the role rule reads cannot change before the commit;
2. the caller's account and permission as last committed, share-locked until the commit
   (AgentPermissions.current_holder): one suspended, demoted or left without edit_pro_fee
   since the route let them in, while this waited for the profile, gets 403 and nothing is
   written (#909). The role decided with is that read's, never the token's (an admin demoted
   to agent since is an agent);
3. nobody changes their own fee (#724): a pro who became staff keeps their pro profile, and
   on that one they get 403 `own_pro_profile_not_allowed`, whatever the value and whatever
   their role, an admin's too (as in pros/review.py);
4. the role rule (403 `fee_override_not_allowed`), on the new value and on the stored one;
5. a deleted pro (#97) is never changed again: 409 `pro_deleted`, the same value included.
   Their override stays as it was (pros/erasure.py);
6. the same value again changes and writes nothing: 200, no audit row;
7. otherwise the column and one audit_log row (the actor, the old and the new rate, the reason
   with its contact details masked), flushed together: a failed audit write changes nothing.

The change applies to quotes created after its commit: a quote stores its rate when it is
created (PlatformFeeService.rate_for) and the payment uses the quote's. One being sent at that
moment keeps the rate it read. Nobody is notified. A quote sent with a rate the app read before
the change is refused with the new one (409 fee_rate_changed, #884); an opportunity read after it
just shows the new rate. No answer to the pro says that staff changed their fee, or who did.

Logs carry ids only: never a rate next to a pro, and never the reason.
"""

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ForbiddenError
from app.modules.audit.service import AuditService
from app.modules.audit.types import (
    ActorNotStaffError,
    AuditAction,
    AuditEntity,
    AuditEntityType,
)
from app.modules.pros.errors import (
    FeeOverrideNotAllowedError,
    OwnProProfileError,
    ProDeletedError,
    ProNotFoundError,
)
from app.modules.pros.fee_override import may_change
from app.modules.pros.repository import ProProfileRepository
from app.modules.pros.schemas import ProFeeOverrideIn, ProFeeOverrideOut
from app.modules.staff.service import AgentPermissions
from app.modules.staff.types import Permission
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserStatus

logger = logging.getLogger(__name__)

# The audited state's one key, before and after: the rate in basis points, null for none.
AUDITED_FIELD = "fee_override_bps"
PRO_DELETED_MESSAGE = "This pro deleted their account: their platform fee cannot be changed."


class ProFeeOverrideService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._profiles = ProProfileRepository(session)
        self._users = UserService(session)
        self._permissions = AgentPermissions(session)
        self._audit = AuditService(session)

    async def set(
        self, staff: UserAccount, pro_id: uuid.UUID, data: ProFeeOverrideIn
    ) -> ProFeeOverrideOut:
        """Sets, changes or clears the pro's override, audited, and commits."""
        profile = await self._profiles.get_by_id(pro_id, lock=True)
        if profile is None:
            raise ProNotFoundError
        try:
            actor = await self._permissions.current_holder(staff.id, Permission.EDIT_PRO_FEE)
        except ForbiddenError:
            await self._session.rollback()
            raise
        if profile.user_id == actor.id:
            await self._session.rollback()
            logger.info(
                "pro_fee_override_refused",
                extra={"pro_id": str(pro_id), "staff_id": str(actor.id), "why": "own_profile"},
            )
            raise OwnProProfileError
        current, new = profile.fee_override_bps, data.fee_override_bps
        if not may_change(actor.role, current, new):
            await self._session.rollback()
            logger.info(
                "pro_fee_override_refused",
                extra={"pro_id": str(pro_id), "staff_id": str(actor.id), "why": "role"},
            )
            raise FeeOverrideNotAllowedError
        # A plain read, no lock: the erasure locks the account and then the profile, so it
        # waits for this change's profile lock and cannot deadlock with it (as #607's).
        account = await self._users.get_by_id(profile.user_id)
        if account is not None and account.status == UserStatus.DELETED:
            await self._session.rollback()
            logger.info(
                "pro_fee_override_refused",
                extra={"pro_id": str(pro_id), "staff_id": str(actor.id), "why": "pro_deleted"},
            )
            raise ProDeletedError(PRO_DELETED_MESSAGE)
        if new == current:
            await self._session.commit()  # a repeat: nothing changed, only the locks go
            return ProFeeOverrideOut(pro_id=pro_id, fee_override_bps=current)
        await self._profiles.set_fee_override(pro_id, new)
        try:
            # In the change's transaction: an audit write that fails rolls the change back.
            await self._audit.record_staff_action(
                actor.id,
                AuditAction.PRO_FEE_OVERRIDE_SET,
                AuditEntity(AuditEntityType.PRO_PROFILE, pro_id),
                {AUDITED_FIELD: current},
                {AUDITED_FIELD: new},
                reason=data.reason,
            )
        except ActorNotStaffError:
            await self._session.rollback()
            raise ForbiddenError from None
        await self._session.commit()
        logger.info(
            "pro_fee_override_set", extra={"pro_id": str(pro_id), "staff_id": str(actor.id)}
        )
        return ProFeeOverrideOut(pro_id=pro_id, fee_override_bps=new)
