"""What GET /v1/admin/home answers (#777).

No sentence leaves the API: an item carries safe facts (`label`) and the panel writes the words
in the reader's language. A label never holds a phone, an email, a street, a last name or text
someone typed.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from app.modules.categories.schemas import CategorySummary
from app.modules.pros.service import ProDocumentType
from app.modules.support.service import TicketTopic


class HomeCardKey(StrEnum):
    REQUESTS_WAITING = "requests_waiting"
    REQUESTS_STALLED = "requests_stalled"
    REQUESTS_UNATTENDED = "requests_unattended"
    FOLLOWUPS_DUE = "followups_due"
    PROS_PENDING = "pros_pending"
    DOCUMENTS_REVIEW = "documents_review"
    DISPUTES_OPEN = "disputes_open"
    SUPPORT_OPEN = "support_open"
    CHATS_WAITING = "chats_waiting"


class HomeBadge(StrEnum):
    NEW = "new"
    URGENT = "urgent"


class HomeItemLabel(BaseModel):
    """The facts the panel names an item with. Each card fills its own; the rest are null."""

    category: CategorySummary | None = Field(
        description="requests_waiting and requests_unattended: the request's category, null "
        "until it is classified. pros_pending: the pro's first category by slug, null with none."
    )
    city: str | None = Field(
        description="requests_waiting and requests_unattended: the official city of the "
        "address's ZIP, never the one the customer typed; null outside the served areas."
    )
    request_code: str | None = Field(
        description="followups_due and disputes_open: the request's public code, e.g. JF-000124."
    )
    topic: TicketTopic | None = Field(description="support_open: what the ticket is about.")
    first_name: str | None = Field(
        description="pros_pending and documents_review: the pro's first name alone. "
        "requests_unattended: the first name of who holds the request. Null when it is missing "
        "or shows a contact detail."
    )
    document_type: ProDocumentType | None = Field(
        description="documents_review: which document waits."
    )


class HomeItem(BaseModel):
    id: uuid.UUID = Field(
        description="The row's own id: the request, the follow-up, the pro profile, the "
        "document, the dispute or the ticket."
    )
    label: HomeItemLabel
    created_at: datetime
    due_at: datetime | None = Field(
        description="followups_due: when the follow-up is due. Null on every other card."
    )
    href_path: str = Field(
        description="The panel page that opens the item: /admin/requests/{id} (a follow-up "
        "opens its request), /admin/pros/{id} (a document opens its pro), "
        "/admin/disputes/{id}, /admin/support/{id}."
    )
    badge: HomeBadge | None = Field(
        description="urgent once the item has waited longer than its card's target_seconds, new "
        "until then; null on a card with no target."
    )


class HomeCard(BaseModel):
    key: HomeCardKey
    available: bool = Field(
        description="False when the card has no data yet (requests_stalled, chats_waiting) or "
        "its source failed on this read: count is 0 and items is empty, which says nothing "
        "about what waits."
    )
    count: int = Field(description="Every row that waits, exact, whatever items shows.")
    oldest_at: datetime | None = Field(
        description="Since when the longest-waiting row waits: its created_at; on followups_due "
        "the earliest due_at. Null with none."
    )
    newest_at: datetime | None = Field(
        description="The same time of the latest row (on followups_due the latest due_at)."
    )
    target_seconds: int | None = Field(
        description="How long a row may wait before it is urgent; null on a card with no target."
    )
    items: list[HomeItem] = Field(
        description="At most five. requests_waiting and disputes_open: the one waiting longest "
        "first; requests_unattended: the oldest first. followups_due: the most overdue first. "
        "The others: the newest first."
    )


class HomeMe(BaseModel):
    """The reader's own numbers. Null: that number could not be read this time, or it counts
    what the reader has no access to."""

    claimed_open: int | None = Field(
        description="Requests the reader holds that are received, reviewing, finding a pro or "
        "quote ready; null to an agent without manage_requests."
    )
    followups_due: int | None = Field(
        description="The followups_due card's count; null without that card."
    )
    resolved_today: int | None = Field(
        description="What the reader closed since midnight in BUSINESS_TIME_ZONE: follow-ups "
        "done, disputes resolved, pros approved or rejected, tickets closed."
    )


class AdminHomeOut(BaseModel):
    generated_at: datetime
    version: str = Field(
        description="Opaque. The same while nothing changed; another once a card's "
        "availability, count, bounds or rows change. Made of counts, ids and times only."
    )
    cards: list[HomeCard] = Field(
        description="The cards the reader may see, in a fixed order. A card left out is one "
        "the reader has no access to: requests_unattended is for admins."
    )
    me: HomeMe
