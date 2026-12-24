"""The kind of every audited action (#727), pinned by name: moving one is a decision."""

from typing import Final

import pytest

from app.modules.activity.kinds import (
    CHAT_MESSAGES,
    KIND_ACTIONS,
    STATUS_ACTIONS,
    WITHOUT_KIND,
    ActivityKind,
    kind_of,
)
from app.modules.audit.types import AuditAction

KINDS: Final = {
    "pros": {
        "pro_document.review",
        "pro_profile.set_verification",
        "pro_profile.set_fee_override",
    },
    "disputes": {
        "dispute.resolve",
        "dispute.refund_request",
        "dispute.refund_outcome",
        "dispute.refund_abandon",
        "dispute.refund_abandon_refused",
        # Recorded by hand, with SQL (docs/stripe-money.md).
        "dispute.refund_reconciled",
        "dispute.transfer_reconciled",
    },
    "requests": {
        "service_request.claim",
        "service_request.release",
        "service_request.add_note",
        "service_request.mark_contacted",
        "service_request.classify",
        "service_request.schedule_followup",
        "service_request.followup_done",
        "service_request.ask_info",
        "service_request.resume",
        "service_request.change_status",
        "service_request.assign_pro",
    },
    "support": {
        "support_ticket.set_status",
        "support_ticket.reply",
        "support_ticket.reply_resend",
        "support_ticket.inbound_message",
        "support_chat.accept",
        "support_chat.message_sent",
        "support_chat.close",
        "support_chat.reassign",
    },
    "staff": {
        "staff.invite",
        "staff.invite_resend",
        "staff.invite_accept",
        "staff.deactivate",
        "staff.reactivate",
        "staff.set_permission",
        "staff.create_with_temporary_password",
        "staff.set_temporary_password",
    },
    "reads": {
        "job.read_chat_originals",
        "job.read_transfer",
        "pro_profile.read_for_review",
        "service_request.read_card",
        "dispute.read",
    },
}
NO_KIND: Final = {
    "payment.adopt_intent",
    "payment.allow_new_intent",
    "tip.allow_new_intent",
    "pro_profile.adopt_payout_account",
    "pro_profile.allow_new_payout_account",
    "job.cancel",
    "user.delete",
    "user.change_password",
}


SETS_STATUS: Final = {
    "pro_document.review",
    "pro_profile.set_verification",
    "dispute.resolve",
    "service_request.ask_info",
    "service_request.change_status",
    "service_request.assign_pro",
    "support_ticket.set_status",
    # It puts the ticket back to open, and no other row says so (#878).
    "support_ticket.inbound_message",
    "support_chat.accept",
    "support_chat.close",
    "staff.deactivate",
    "staff.reactivate",
    "job.cancel",
    "user.delete",
}


def test_each_action_is_in_the_kind_it_was_given() -> None:
    assert {kind.value: set(actions) for kind, actions in KIND_ACTIONS.items()} == KINDS
    assert set(WITHOUT_KIND) == NO_KIND
    assert set(CHAT_MESSAGES) == {"support_chat.message_sent"}
    assert set(STATUS_ACTIONS) == SETS_STATUS


def test_every_action_has_a_kind_or_is_said_to_have_none() -> None:
    """Fails for a new AuditAction until someone decides where an admin finds it."""
    decided = [action for actions in (*KIND_ACTIONS.values(), WITHOUT_KIND) for action in actions]

    assert len(decided) == len(set(decided))
    assert {action.value for action in AuditAction} - set(decided) == set()


@pytest.mark.parametrize("kind", ActivityKind)
def test_a_rows_kind_is_the_one_that_lists_it(kind: ActivityKind) -> None:
    assert {kind_of(action) for action in KINDS[kind.value]} == {kind}


@pytest.mark.parametrize("action", [*sorted(NO_KIND), "made.up", ""])
def test_a_row_of_no_kind_has_none(action: str) -> None:
    assert kind_of(action) is None
