"""Which kind of work each audited action is, for an admin who reads what a staff member did
(#727).

Every AuditAction is here exactly once, under its kind or in WITHOUT_KIND, and a test fails for
one that is not: a new action is a decision, never a row that quietly belongs nowhere.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import Final

from app.modules.audit.types import AuditAction


class ActivityKind(StrEnum):
    PROS = "pros"
    DISPUTES = "disputes"
    REQUESTS = "requests"
    SUPPORT = "support"
    STAFF = "staff"
    READS = "reads"


def _names(*actions: AuditAction) -> frozenset[str]:
    return frozenset(action.value for action in actions)


# The live support chat's messages: one row each, so many that they bury the rest of the log.
# Every read leaves them out until it is asked for them (the Vault's N3 on PR #839).
CHAT_MESSAGES: Final = _names(AuditAction.SUPPORT_CHAT_MESSAGE_SENT)

# Rows the money runbook has an admin insert with SQL (docs/stripe-money.md): no AuditAction.
RECORDED_BY_HAND: Final = frozenset({"dispute.refund_reconciled", "dispute.transfer_reconciled"})

KIND_ACTIONS: Final[Mapping[ActivityKind, frozenset[str]]] = {
    ActivityKind.PROS: _names(
        AuditAction.PRO_DOCUMENT_REVIEW,
        AuditAction.PRO_PROFILE_SET_VERIFICATION,
        AuditAction.PRO_FEE_OVERRIDE_SET,
    ),
    ActivityKind.DISPUTES: _names(
        AuditAction.DISPUTE_RESOLVE,
        AuditAction.DISPUTE_REFUND_REQUEST,
        AuditAction.DISPUTE_REFUND_OUTCOME,
        AuditAction.DISPUTE_REFUND_ABANDON,
        AuditAction.DISPUTE_REFUND_ABANDON_REFUSED,
    )
    | RECORDED_BY_HAND,
    ActivityKind.REQUESTS: _names(
        AuditAction.REQUEST_CLAIM,
        AuditAction.REQUEST_RELEASE,
        AuditAction.REQUEST_NOTE_ADD,
        AuditAction.REQUEST_MARK_CONTACTED,
        AuditAction.REQUEST_CLASSIFY,
        AuditAction.REQUEST_FOLLOWUP_SCHEDULE,
        AuditAction.REQUEST_FOLLOWUP_DONE,
        AuditAction.REQUEST_ASK_INFO,
        AuditAction.REQUEST_RESUME,
        AuditAction.REQUEST_CHANGE_STATUS,
        AuditAction.REQUEST_ASSIGN_PRO,
    ),
    ActivityKind.SUPPORT: _names(
        AuditAction.SUPPORT_TICKET_SET_STATUS,
        AuditAction.SUPPORT_TICKET_REPLY,
        AuditAction.SUPPORT_TICKET_REPLY_RESEND,
        AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE,
        AuditAction.SUPPORT_CHAT_ACCEPT,
        AuditAction.SUPPORT_CHAT_CLOSE,
        AuditAction.SUPPORT_CHAT_REASSIGN,
    )
    | CHAT_MESSAGES,
    ActivityKind.STAFF: _names(
        AuditAction.STAFF_INVITE,
        AuditAction.STAFF_INVITE_RESEND,
        AuditAction.STAFF_INVITE_ACCEPT,
        AuditAction.STAFF_DEACTIVATE,
        AuditAction.STAFF_REACTIVATE,
        AuditAction.STAFF_SET_PERMISSION,
        AuditAction.STAFF_CREATE_TEMPORARY,
        AuditAction.STAFF_SET_TEMPORARY_PASSWORD,
    ),
    ActivityKind.READS: _names(
        AuditAction.JOB_CHAT_ORIGINALS_READ,
        AuditAction.JOB_TRANSFER_READ,
        AuditAction.PRO_REVIEW_READ,
        AuditAction.REQUEST_CARD_READ,
        AuditAction.DISPUTE_READ,
    ),
}

# Overrides of a payment, a tip or a payout account, run from a script, and what an account's own
# holder did: in no kind, listed only when no kind is asked for.
WITHOUT_KIND: Final = _names(
    AuditAction.PAYMENT_INTENT_ADOPT,
    AuditAction.PAYMENT_INTENT_ALLOW_NEW,
    AuditAction.TIP_INTENT_ALLOW_NEW,
    AuditAction.PAYOUT_ACCOUNT_ADOPT,
    AuditAction.PAYOUT_ACCOUNT_ALLOW_NEW,
    AuditAction.JOB_CANCEL,
    AuditAction.ACCOUNT_DELETE,
    AuditAction.PASSWORD_CHANGE,
)

# The actions that leave what they are about in a status of their choosing: the only ones whose
# recorded status is answered. Others record one that would mislead: the one the thing already had
# (a read, a new category), or something else's (a job's transfer, a dispute's refund).
STATUS_ACTIONS: Final = _names(
    AuditAction.PRO_DOCUMENT_REVIEW,
    AuditAction.PRO_PROFILE_SET_VERIFICATION,
    AuditAction.DISPUTE_RESOLVE,
    AuditAction.REQUEST_ASK_INFO,
    AuditAction.REQUEST_CHANGE_STATUS,
    AuditAction.REQUEST_ASSIGN_PRO,
    AuditAction.SUPPORT_TICKET_SET_STATUS,
    AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE,
    AuditAction.SUPPORT_CHAT_ACCEPT,
    AuditAction.SUPPORT_CHAT_CLOSE,
    AuditAction.STAFF_DEACTIVATE,
    AuditAction.STAFF_REACTIVATE,
    AuditAction.JOB_CANCEL,
    AuditAction.ACCOUNT_DELETE,
)

_KIND_OF: Final = {action: kind for kind, actions in KIND_ACTIONS.items() for action in actions}


def kind_of(action: str) -> ActivityKind | None:
    """The action's kind; None for one in no kind, and for a name this code does not know."""
    return _KIND_OF.get(action)
