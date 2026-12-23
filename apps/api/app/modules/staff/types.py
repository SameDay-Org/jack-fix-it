"""What a BDC agent may do in the panel (#723, staff admin P3).

Seven permissions. An admin always has all of them and needs no row; an agent has the ones
stored in `staff_permissions`, one row per granted permission. A new agent starts with every
permission except the two that move money or decide a dispute.
"""

from enum import StrEnum
from typing import Final


class Permission(StrEnum):
    APPROVE_PROS = "approve_pros"
    REVIEW_DOCUMENTS = "review_documents"
    RESOLVE_DISPUTES = "resolve_disputes"
    FINANCIAL_ACTIONS = "financial_actions"
    EDIT_PRO_FEE = "edit_pro_fee"
    MANAGE_REQUESTS = "manage_requests"
    SUPPORT_CHAT = "support_chat"


# What an admin always has.
ALL_PERMISSIONS: Final = frozenset(Permission)
# What a new agent gets (the invite, the staff script) and what the migration gave every agent
# that existed: everything except the two that move money or decide a dispute. The migration
# carries its own copy of this list: a migration is a snapshot and never imports app code.
DEFAULT_AGENT_PERMISSIONS: Final = ALL_PERMISSIONS - {
    Permission.FINANCIAL_ACTIONS,
    Permission.RESOLVE_DISPUTES,
}


def sorted_permissions(permissions: frozenset[Permission]) -> list[Permission]:
    """The one order every answer and audit row uses: by name."""
    return sorted(permissions, key=lambda permission: permission.value)
