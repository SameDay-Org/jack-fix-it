"""Who may call a panel route (#724, staff admin P4): every /v1/admin route makes exactly one of
three decisions, and a route that makes none fails CI (tests/test_staff_route_permissions.py).

- By permission: `require_permission(...)`, through the aliases below. An admin passes; an agent
  passes when they hold ANY of the permissions it lists (#723) and gets 403 permission_required
  otherwise.
- Admins only: `AdminUser` (auth.permissions).
- Any active staff member: `PanelUser` (auth.permissions), and the route is in
  OPEN_TO_ANY_STAFF with the reason.

The account is checked first, as on every route: 401 without a good token or for a suspended
account, 403 password_change_required with a temporary password (#856), 403 forbidden for a
customer or a pro. Then the permissions are read from the database, on every request and
before the route runs: nothing is kept in the token or in memory, so one an admin takes away is
refused at the agent's next request. A request already past the check finishes.

A limit that counts a route's calls takes the same alias as the route, so a refused call spends
nothing of it.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Final

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.modules.auth.permissions import PanelUser
from app.modules.staff.errors import PermissionRequiredError
from app.modules.staff.service import AgentPermissions
from app.modules.staff.types import Permission, sorted_permissions
from app.modules.users.types import UserAccount

logger = logging.getLogger(__name__)

# (method, path) of the /v1/admin routes any active agent or admin may call, whatever their
# permissions, each with the reason. Every other one asks for a permission or for an admin.
OPEN_TO_ANY_STAFF: Final[Mapping[tuple[str, str], str]] = {
    ("GET", "/v1/admin/me"): "Who is asking and what they may do, for the panel's menu (#726).",
    ("GET", "/v1/admin/home"): "The first page: its cards are the ones the caller may open.",
    ("GET", "/v1/admin/staff"): "First names and roles of the team, for the assignee pickers.",
    ("GET", "/v1/admin/metrics"): "The dashboard's totals: no name, contact or id.",
    ("GET", "/v1/admin/disputes"): "Every staff member follows the disputes; an admin decides.",
    ("GET", "/v1/admin/disputes/{dispute_id}"): (
        "As the list, with both sides' text and photos and the job's payment, refund and "
        "transfer. Every read is audited."
    ),
}


@dataclass(frozen=True)
class RequirePermission:
    """The dependency `require_permission` makes: the caller's account when they hold any of
    `any_of`. A value and not a closure: the same permissions are the same dependency, run once
    per request, and a test can read which ones a route asks for."""

    any_of: frozenset[Permission]

    async def __call__(
        self, user: PanelUser, session: Annotated[AsyncSession, Depends(get_session)]
    ) -> UserAccount:
        if self.any_of.isdisjoint(await AgentPermissions(session).of(user)):
            logger.info(
                "staff_permission_refused",
                extra={
                    "staff_id": str(user.id),
                    "any_of": [permission.value for permission in sorted_permissions(self.any_of)],
                },
            )
            raise PermissionRequiredError
        return user


def require_permission(*any_of: Permission) -> RequirePermission:
    """A dependency giving the calling staff member when they are an admin, or an agent who
    holds at least one of `any_of` now, else 403 permission_required."""
    if not any_of:
        raise ValueError("require_permission needs at least one permission")
    return RequirePermission(frozenset(any_of))


# The panel's work areas, each by the permission that opens it.
RequestsStaff = Annotated[UserAccount, Depends(require_permission(Permission.MANAGE_REQUESTS))]
SupportStaff = Annotated[UserAccount, Depends(require_permission(Permission.SUPPORT_CHAT))]
MoneyStaff = Annotated[UserAccount, Depends(require_permission(Permission.FINANCIAL_ACTIONS))]
ProFeeStaff = Annotated[UserAccount, Depends(require_permission(Permission.EDIT_PRO_FEE))]
ProDecisionStaff = Annotated[UserAccount, Depends(require_permission(Permission.APPROVE_PROS))]
ProDocumentStaff = Annotated[UserAccount, Depends(require_permission(Permission.REVIEW_DOCUMENTS))]
# Reading a pro: whoever decides on the profile and whoever reviews its documents.
ProReviewStaff = Annotated[
    UserAccount, Depends(require_permission(Permission.APPROVE_PROS, Permission.REVIEW_DOCUMENTS))
]
