import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.modules.activity.kinds import ActivityKind
from app.modules.disputes.outcomes import DisputeResolution, DisputeStatus
from app.modules.support.service import TicketTopic
from app.modules.users.types import UserRole


class ActivityAccount(BaseModel):
    """An account a row names: who acted, or who was acted on."""

    id: uuid.UUID
    name: str | None = Field(
        description='First name and last initial ("Ana P."); null when the account has no name, '
        "when it shows a contact detail, and for a deleted account."
    )
    role: UserRole
    deleted: bool = Field(description="True when the account was deleted (#97).")


class ActivityPro(BaseModel):
    id: uuid.UUID = Field(description="The pro's profile, as in /v1/admin/pros/{pro_id}.")
    name: str | None = Field(
        description='First name and last initial ("María P."); null when one is missing or it '
        "shows a contact detail, and for a deleted account."
    )
    deleted: bool = Field(description="True when the pro's account was deleted (#97).")


class ActivityRequest(BaseModel):
    id: uuid.UUID
    code: str = Field(description="The public code.", examples=["JF-000124"])


class ActivityDispute(BaseModel):
    """The dispute as it stands NOW, which a later action may have changed since the row."""

    status: DisputeStatus
    resolution: DisputeResolution | None
    customer_refund_cents: int | None = Field(
        description="What the decision gives back to the customer; null while it is open."
    )
    pro_release_cents: int | None = Field(
        description="What the decision releases to the pro; null while it is open."
    )


class ActivitySubject(BaseModel):
    """What a row is about, by facts only: never a contact, and no text someone typed but a
    name. Each row fills the ones that apply; the rest are null, and so is a fact whose row is
    gone."""

    pro: ActivityPro | None = Field(
        description="The pro whose profile or document it was, or whom a request was given to."
    )
    request: ActivityRequest | None = Field(
        description="The request, or the one behind the job, the dispute or the ticket's job."
    )
    dispute: ActivityDispute | None = Field(description="Of a row about a dispute.")
    ticket_topic: TicketTopic | None = Field(description="Of a row about a support ticket.")
    account: ActivityAccount | None = Field(
        description="The staff member who was managed, the account that changed itself, or the "
        "pro of a support chat."
    )


class ActivityItem(BaseModel):
    """One row of the audit log."""

    id: uuid.UUID
    created_at: datetime
    action: str = Field(
        description="An AuditAction, or the name of a row an admin recorded by hand "
        "(docs/stripe-money.md).",
        examples=["pro_profile.set_verification"],
    )
    kind: ActivityKind | None = Field(
        description="Null for a row in none of the six: an override of a payment, a tip or a "
        "payout account run from a script, a job cancelled, an account deleted, or a change of "
        "one's own password."
    )
    status: str | None = Field(
        description="The status the action left the thing it is about in: `approved` or "
        "`rejected` for a review, the new one of a request, a dispute, a ticket, a chat, a job or "
        "an account. Null for an action that sets none, such as a read.",
        examples=["approved"],
    )
    entity_type: str = Field(description="An AuditEntityType.", examples=["pro_profile"])
    entity_id: uuid.UUID
    reason: str | None = Field(
        description="Why, in a staff member's words: free text, never markup, with the contact "
        "details masked (shown as •••). It can be a dispute's resolution note."
    )
    subject: ActivitySubject


class ActivityPage(BaseModel):
    items: list[ActivityItem] = Field(description="Newest first.")
    next_cursor: str | None = Field(
        description="Pass as `cursor`, with the same filters, for the next page; null on the last."
    )


class ActivityCounts(BaseModel):
    """How many rows of each kind."""

    pros: int
    disputes: int
    requests: int
    support: int = Field(description="Without the live chat messages (`chat_messages`).")
    staff: int
    reads: int


class ActivitySummaryOut(BaseModel):
    counts: ActivityCounts
    chat_messages: int = Field(
        description="The `support_chat.message_sent` rows, which the activity leaves out until "
        "asked (`include_chat_messages`). The message that accepts a chat is part of its "
        "`support_chat.accept` row, counted in `support`."
    )
    refunded_cents: int = Field(
        description="What this person's decisions on disputes gave back to customers: as "
        "decided, whatever Stripe has paid since."
    )
    released_cents: int = Field(
        description="What this person's decisions on disputes released to pros: as decided, "
        "whatever Stripe has paid since."
    )


class AuditSearchItem(ActivityItem):
    actor: ActivityAccount | None = Field(
        description="Who did it: staff, or the customer or pro who cancelled a job, deleted "
        "their account or changed their password. Null for a row no account wrote."
    )


class AuditSearchPage(BaseModel):
    items: list[AuditSearchItem] = Field(description="Newest first.")
    next_cursor: str | None = Field(
        description="Pass as `cursor`, with the same filters, for the next page; null on the last."
    )
