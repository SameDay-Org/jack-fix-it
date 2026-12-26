"""What other modules see of the audit log (#58, Vault round 1 B2; staff reads of chat
originals, #72; staff changes to a support ticket, #274): the action names, the audited entity,
the operator and the audited values, and what an admin's read of the log takes and gets (#727),
never the ORM model (ADR 0003)."""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

from sqlalchemy import ColumnElement

# A JSON scalar of an audited state: ids, statuses, Stripe object ids, ISO timestamps.
AuditValue = str | int | bool | None
AuditState = Mapping[str, AuditValue]

# The longest --reason the staff scripts take: a sentence or two, not a document.
REASON_MAX_LENGTH: Final = 500


class AuditAction(StrEnum):
    PAYMENT_INTENT_ADOPT = "payment.adopt_intent"
    PAYMENT_INTENT_ALLOW_NEW = "payment.allow_new_intent"
    # A tip's lost PaymentIntent create Stripe never made, cleared by staff (#273, #510).
    TIP_INTENT_ALLOW_NEW = "tip.allow_new_intent"
    PAYOUT_ACCOUNT_ADOPT = "pro_profile.adopt_payout_account"
    PAYOUT_ACCOUNT_ALLOW_NEW = "pro_profile.allow_new_payout_account"
    # A staff read of a job's chat that returned at least one original (#72).
    JOB_CHAT_ORIGINALS_READ = "job.read_chat_originals"
    # A staff member moved a support ticket to another status (#274).
    SUPPORT_TICKET_SET_STATUS = "support_ticket.set_status"
    # A staff member answered a support ticket by email, and retried a reply that was not
    # delivered (#775). Neither row carries the text.
    SUPPORT_TICKET_REPLY = "support_ticket.reply"
    SUPPORT_TICKET_REPLY_RESEND = "support_ticket.reply_resend"
    # The person's email answer was stored on a ticket and the ticket went back to open (#878).
    # No staff member did it: the row has NO actor (SYSTEM_ACTIONS). Ids, statuses and a count
    # only: never the text or an address.
    SUPPORT_TICKET_INBOUND_MESSAGE = "support_ticket.inbound_message"
    # The team's live support chat actions (#736): an accept (requested to open, assigned to
    # the staff member, with the first message), a message, a close, and an admin's hand-over
    # to another staff member. Ids and statuses only: never a subject or a body.
    SUPPORT_CHAT_ACCEPT = "support_chat.accept"
    SUPPORT_CHAT_MESSAGE_SENT = "support_chat.message_sent"
    SUPPORT_CHAT_CLOSE = "support_chat.close"
    SUPPORT_CHAT_REASSIGN = "support_chat.reassign"
    # A staff read of a pro for review: the detail shows the legal name and hands out the
    # URLs of the verification documents (#41).
    PRO_REVIEW_READ = "pro_profile.read_for_review"
    # A staff member approved or rejected a verification document (#41).
    PRO_DOCUMENT_REVIEW = "pro_document.review"
    # A staff member approved or rejected a pro profile (#41).
    PRO_PROFILE_SET_VERIFICATION = "pro_profile.set_verification"
    # A staff member set, changed or cleared a pro's fee override (#716): the old and the new
    # rate in basis points (null: none) and the reason they typed, contact details masked.
    PRO_FEE_OVERRIDE_SET = "pro_profile.set_fee_override"
    # A staff read of a job's transfer to its pro (#68).
    JOB_TRANSFER_READ = "job.read_transfer"
    # A staff read of a request's card: the customer's name, phone, email and address (#81).
    REQUEST_CARD_READ = "service_request.read_card"
    # A staff member took a request, or let go of one (#81).
    REQUEST_CLAIM = "service_request.claim"
    REQUEST_RELEASE = "service_request.release"
    # The BDC's actions on a request (#82): an internal note, the first contact, the category,
    # a follow-up scheduled or done.
    REQUEST_NOTE_ADD = "service_request.add_note"
    REQUEST_MARK_CONTACTED = "service_request.mark_contacted"
    REQUEST_CLASSIFY = "service_request.classify"
    REQUEST_FOLLOWUP_SCHEDULE = "service_request.schedule_followup"
    REQUEST_FOLLOWUP_DONE = "service_request.followup_done"
    # The BDC asked the customer for more information, resumed the request, or changed its
    # status (#82 part 2).
    REQUEST_ASK_INFO = "service_request.ask_info"
    REQUEST_RESUME = "service_request.resume"
    REQUEST_CHANGE_STATUS = "service_request.change_status"
    # The BDC offered the request to a pro they chose (#82 part 2).
    REQUEST_ASSIGN_PRO = "service_request.assign_pro"
    # A staff read of a dispute: both sides' text and the photos' URLs (#76).
    DISPUTE_READ = "dispute.read"
    # An admin resolved a dispute: released, partly released or refunded money (#76). For a
    # refund, written when Stripe says the money is back, in the transaction that settles.
    DISPUTE_RESOLVE = "dispute.resolve"
    # An admin asked for a dispute's refund: a Stripe attempt, or a read of the refund Stripe
    # holds. Committed before Stripe is called (#433 round 1 B2).
    DISPUTE_REFUND_REQUEST = "dispute.refund_request"
    # What came of it when it did not settle the dispute: a call that failed or never
    # answered, a refund Stripe has not finished, failed or canceled (#433 round 1 B2).
    DISPUTE_REFUND_OUTCOME = "dispute.refund_outcome"
    # Staff abandoned a dispute's refund Stripe refused for good, failed or canceled, once Stripe
    # showed none that could still move money, so an admin may decide again (#434).
    DISPUTE_REFUND_ABANDON = "dispute.refund_abandon"
    # An abandon the operator confirmed that was refused, or could not finish (#450 round 1):
    # its outcome code, so a confirmed attempt never leaves no trace.
    DISPUTE_REFUND_ABANDON_REFUSED = "dispute.refund_abandon_refused"
    # A job cancelled by its own customer or pro (#69): who, from which status, the split.
    JOB_CANCEL = "job.cancel"
    # The account holder deleted their own account (#97): its role and what the deletion
    # changed, as counts.
    ACCOUNT_DELETE = "user.delete"
    # Staff management (#721): an admin invited a BDC agent, or sent the invite again (the old
    # link dies); the agent chose their password with the link.
    STAFF_INVITE = "staff.invite"
    STAFF_INVITE_RESEND = "staff.invite_resend"
    STAFF_INVITE_ACCEPT = "staff.invite_accept"
    # An admin deactivated a BDC agent (status suspended, every session ended, the open invite
    # revoked) or reactivated them (status active, no session restored) (#722): since #885 with a
    # new temporary password, and what STAFF_SET_TEMPORARY_PASSWORD says of one.
    STAFF_DEACTIVATE = "staff.deactivate"
    STAFF_REACTIVATE = "staff.reactivate"
    # An admin turned one of a BDC agent's permissions on or off (#723), or gave the defaults to
    # one with none stored (scripts/agent_permissions.py, #724): the agent's sorted permission
    # set before and after.
    STAFF_SET_PERMISSION = "staff.set_permission"
    # An admin made a BDC agent's account with a temporary password, or set a new temporary
    # password for an agent (every session ended, the unaccepted invites removed) (#856). The
    # kind of password and its expiry only: never a password or a hash.
    STAFF_CREATE_TEMPORARY = "staff.create_with_temporary_password"
    STAFF_SET_TEMPORARY_PASSWORD = "staff.set_temporary_password"  # noqa: S105 - an action name
    # An account holder replaced their own password with one they chose, their current one
    # checked (#856): the kind of password before and after.
    PASSWORD_CHANGE = "user.change_password"  # noqa: S105 - an action name


# The actions nobody took: the system did, on an event from outside (a received email). Their
# rows, and only theirs, have no actor: the table's CHECK names the same actions, so a staff
# action can never be written anonymously.
SYSTEM_ACTIONS: Final = frozenset({AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE})


class AuditEntityType(StrEnum):
    PAYMENT = "payment"
    TIP = "tip"
    PRO_PROFILE = "pro_profile"
    PRO_DOCUMENT = "pro_document"
    JOB = "job"
    SUPPORT_TICKET = "support_ticket"
    SUPPORT_CHAT = "support_chat"
    SERVICE_REQUEST = "service_request"
    DISPUTE = "dispute"
    USER = "user"


@dataclass(frozen=True)
class AuditEntity:
    type: AuditEntityType
    id: uuid.UUID


@dataclass(frozen=True)
class Operator:
    """Who performs a staff action, and why: an active admin's user id
    (AuditService.admin_operator), checked again when the action is recorded."""

    user_id: uuid.UUID
    reason: str | None = None


@dataclass(frozen=True)
class AuditMatch:
    """Which rows a count takes (AuditService.count_since): those of `action`; with
    `after_key`, only the ones whose audited `after` holds one of `after_values` under
    it (a status the action led to)."""

    action: AuditAction
    after_key: str | None = None
    after_values: tuple[str, ...] = ()


@dataclass(frozen=True)
class AuditRows:
    """Which rows of the log a read takes (#727): all of them, narrowed by every field that is
    set. Actions are plain strings: a row an admin recorded by hand (docs/stripe-money.md) may
    hold one AuditAction does not have. `start` is inclusive and `end` exclusive, as
    expressions: a day's edges are Postgres's to find."""

    actor_user_id: uuid.UUID | None = None
    actions: frozenset[str] | None = None
    without_actions: frozenset[str] = frozenset()
    entity_type: AuditEntityType | None = None
    entity_id: uuid.UUID | None = None
    start: ColumnElement[datetime] | None = None
    end: ColumnElement[datetime] | None = None


@dataclass(frozen=True)
class AuditEntry:
    """A row of the log as an admin reads it (#727). Never `before` or `after` themselves:
    they hold Stripe ids and idempotency keys. Of `after`, only the status it recorded and the
    pro it names."""

    id: uuid.UUID
    created_at: datetime
    actor_user_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: uuid.UUID
    # Staff's free text: AuditService.entries masks the contact details in it (#72).
    reason: str | None
    # after.status, or a pro's after.verification_status: not always one the action set, nor
    # always the entity's own.
    status: str | None
    # after.pro_id, a pro_profiles id: whose document it was, or whom a request was given to.
    pro_id: uuid.UUID | None


class OperatorNotAdminError(Exception):
    """The operator is not (or no longer) an active admin account: nothing changes."""


class ReaderNotStaffError(Exception):
    """The reader is not (or no longer) an active agent or admin account: nothing is shown."""


class ActorNotStaffError(Exception):
    """The actor is not (or no longer) an active agent or admin account: nothing changes."""


def timestamp(value: datetime | None) -> str | None:
    """A timestamp as an audited value."""
    return None if value is None else value.isoformat()
