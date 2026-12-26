"""Support tickets as their writer and staff see them ("Talk to Jack", #274), and the public
form's (#643).

The message is the writer's own text, stored as typed. Only a ticket's detail returns it, the
staff's and its writer's own (#783): no list carries it, and no other user ever reads it. A
visitor's contact (name, email) is in the staff detail only.
"""

import uuid
from datetime import datetime
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from app.modules.addresses.schemas import NO_NUL
from app.modules.auth.schemas import NormalizedEmail
from app.modules.support.models import (
    APP_VERSION_MAX_LENGTH,
    CONTACT_EMAIL_MAX_LENGTH,
    CONTACT_NAME_MAX_LENGTH,
    MESSAGE_MAX_LENGTH,
    ReplyEmailStatus,
    TicketPlatform,
    TicketRole,
    TicketStatus,
    TicketTopic,
)
from app.modules.users.schemas import deleted_party
from app.modules.users.types import UserRole

Message = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=MESSAGE_MAX_LENGTH, pattern=NO_NUL
    ),
]
# What a version string looks like ("1.4.0", "1.4.0 (52)", "1.4.0-beta.2"): [A-Z] and [0-9],
# not \w or \d, which also match non-ASCII letters and digits. Staff read it as typed.
AppVersion = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=APP_VERSION_MAX_LENGTH,
        pattern=r"^[0-9A-Za-z][0-9A-Za-z .()+_-]*$",
    ),
]


def _ascii_local_part(value: str) -> str:
    """The part before the @ of a visitor's address is plain ASCII (#829): EmailStr also accepts
    SMTPUTF8 local parts ("\u00fcser@example.com"), which the email provider may always refuse,
    and a reply to such a ticket could then never be sent. The same rule SUPPORT_REPLY_TO
    follows. New tickets only: an existing ticket's address is never re-validated."""
    if not value.rpartition("@")[0].isascii():
        raise ValueError(
            "The part of the address before the @ must use plain letters, digits and symbols "
            "(no accents or other alphabets)"
        )
    return value


# The public form's address: a normalized one whose local part is ASCII.
PublicContactEmail = Annotated[NormalizedEmail, AfterValidator(_ascii_local_part)]

# The public form's honeypot (#643): a field people never see. Bounded so it carries no body of
# its own.
HONEYPOT_MAX_LENGTH: Final = 200
ContactName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=CONTACT_NAME_MAX_LENGTH, pattern=NO_NUL
    ),
]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SupportTicketIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: TicketTopic = Field(description="What the ticket is about.")
    message: Message = Field(
        description="The text, trimmed. Stored as typed and read by the team, and by its writer "
        "in the app: a phone or an email written here is kept, so the team can reach the writer."
    )
    job_id: uuid.UUID | None = Field(
        default=None,
        description="The job the ticket is about: one of which the caller is the customer or "
        "the pro. Leave out when the ticket is about no job.",
    )
    app_version: AppVersion | None = Field(
        default=None, description='The app\'s version, e.g. "1.4.0 (52)".'
    )
    platform: TicketPlatform | None = Field(
        default=None, description="The device the ticket was written on."
    )


class PublicSupportTicketIn(BaseModel):
    """The public support form (#643): a visitor with no account, or one who cannot sign in."""

    model_config = ConfigDict(extra="forbid")

    name: ContactName = Field(
        description=f"Who is writing, trimmed: 1 to {CONTACT_NAME_MAX_LENGTH} characters."
    )
    # The address validator refuses one over 254 characters (CONTACT_EMAIL_MAX_LENGTH).
    email: PublicContactEmail = Field(
        description="Where the team answers, trimmed and lowercased: a valid address with a plain "
        f"ASCII part before the @, at most {CONTACT_EMAIL_MAX_LENGTH} characters. A confirmation "
        "is sent to it."
    )
    topic: TicketTopic = Field(description="What the ticket is about.")
    message: Message = Field(
        description="The text, trimmed. Stored as typed and read by the team only."
    )
    website: str = Field(
        default="",
        max_length=HONEYPOT_MAX_LENGTH,
        description="The form's honeypot, hidden from people: leave it empty. A request with "
        "it filled in is answered as usual and stored nowhere.",
    )
    locale: Literal["en", "es"] = Field(
        default="en", description="The page's language: the confirmation email's."
    )


class SupportTicketCreatedOut(_Out):
    id: uuid.UUID
    status: TicketStatus = Field(description="open: a new ticket waits for the team.")
    created_at: datetime


class MySupportTicketOut(_Out):
    """One of the caller's tickets in their list: no free text, so never the message or an
    answer of the team."""

    id: uuid.UUID
    topic: TicketTopic
    job_id: uuid.UUID | None
    status: TicketStatus
    created_at: datetime
    closed_at: datetime | None = Field(description="Set while the ticket is closed.")
    reply_count: int = Field(description="How many answers the team wrote on the ticket (#783).")
    last_reply_at: datetime | None = Field(
        description="When the team's newest answer was written; null without one (#783)."
    )
    has_unread_reply: bool = Field(
        description="True while an answer of the team is newer than the caller's read position "
        "on the ticket (POST /v1/support/tickets/{ticket_id}/read moves it): the dot in the list "
        "(#783)."
    )


class MySupportTicketPage(_Out):
    items: list[MySupportTicketOut] = Field(description="Newest first.")
    next_cursor: str | None = Field(description="Pass as `cursor` for older tickets.")


class MySupportReplyOut(_Out):
    """One answer of the team, as the ticket's writer reads it in the app (#783)."""

    id: uuid.UUID
    body: str = Field(description="The answer as written, plain text: never markup.")
    staff_first_name: str | None = Field(
        description="The first name alone of who wrote it; null when they have none or it shows "
        "a contact detail."
    )
    created_at: datetime


class MySupportTicketDetailOut(MySupportTicketOut):
    """One of the caller's tickets, with what they wrote and what the team answered (#783)."""

    message: str = Field(description="The caller's own message, as they typed it.")
    replies: list[MySupportReplyOut] = Field(
        description="The team's answers, oldest first; at most 100, the newest kept."
    )


class SupportTicketReadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    up_to: uuid.UUID = Field(
        description="The newest answer on this ticket the caller has seen. The read position "
        "only moves forward: an older answer changes nothing."
    )


class SupportTicketReadOut(_Out):
    has_unread_reply: bool = Field(
        description="Whether the team wrote a newer answer, once the position moved."
    )


class StaffSupportTicketItem(_Out):
    id: uuid.UUID
    user_id: uuid.UUID | None = Field(
        description="Who wrote the ticket; null for a visitor's, from the public form (role "
        "visitor), whose contact is in the ticket's detail."
    )
    user_first_name: str | None = Field(
        description="The writer's first name alone; null when they have none or it shows a "
        "contact detail."
    )
    user_deleted: bool = deleted_party("writer")
    role: TicketRole = Field(
        description="The writer's role when they wrote the ticket; visitor: the public form, "
        "no account."
    )
    topic: TicketTopic
    job_id: uuid.UUID | None = Field(description="The job the ticket is about, if any.")
    job_request_id: uuid.UUID | None = Field(
        description="The request of the ticket's job, for the panel's request page; null "
        "without a job (#503)."
    )
    job_request_code: str | None = Field(
        description="That request's public code, as staff name and search it; null without a "
        "job (#503)."
    )
    status: TicketStatus
    created_at: datetime
    reply_count: int = Field(
        description="How many replies staff sent on the ticket (#775): the panel shows it as "
        "answered when above zero."
    )
    inbound_count: int = Field(
        description="How many email answers of the person are stored on the ticket (#878)."
    )
    needs_reply: bool = Field(
        description="True while the person wrote last: the ticket is not closed and an email "
        "answer of theirs was stored no earlier than the latest staff reply, not counting a reply "
        "whose email the provider refused (#878)."
    )


class StaffSupportTicketPage(_Out):
    items: list[StaffSupportTicketItem] = Field(description="Newest first.")
    next_cursor: str | None = Field(description="Pass as `cursor` for older tickets.")


class StaffSupportTicketOut(StaffSupportTicketItem):
    message: str = Field(description="The writer's text, as typed: it may hold contact details.")
    closed_at: datetime | None = Field(description="Set while the ticket is closed.")
    app_version: str | None
    platform: TicketPlatform | None
    contact_name: str | None = Field(
        description="A visitor's name as typed in the public form; null for an app user's "
        "ticket. It may hold contact details."
    )
    contact_email: str | None = Field(
        description="The address to answer a visitor at; null for an app user's ticket."
    )
    updated_at: datetime
    replies: list["SupportReplyOut"] = Field(
        description="The replies staff sent, oldest first; at most 100, the newest kept (#775)."
    )
    last_reply_at: datetime | None = Field(
        description="When the latest reply was written; null without one (#775)."
    )
    inbound_messages: list["SupportInboundMessageOut"] = Field(
        description="The person's email answers to the staff replies, oldest first; at most "
        "100, the newest kept (#878). Each is as stored when it arrived (`created_at`): show "
        "them with `replies`, by time."
    )


class SupportReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: Message = Field(
        description="The reply, plain text, trimmed: it goes by email to the person who wrote "
        "the ticket, as written. Never HTML."
    )


class SupportReplyResendIn(BaseModel):
    """The body of a resend, optional: none means `confirm_may_duplicate` is false."""

    model_config = ConfigDict(extra="forbid")

    confirm_may_duplicate: bool = Field(
        default=False,
        description="True to send, as a NEW attempt, a reply whose delivery is `unconfirmed` "
        "(it may already have reached the writer, so a second copy is possible). Ignored for "
        "every other status: only the explicit choice sends such a reply.",
    )


class SupportReplyOut(_Out):
    id: uuid.UUID
    body: str = Field(description="The reply as written, plain text.")
    staff_first_name: str | None = Field(
        description="The staff member's first name alone; null when they have none or it shows "
        "a contact detail."
    )
    staff_role: UserRole = Field(description="Their role now: agent or admin.")
    created_at: datetime
    email_status: ReplyEmailStatus = Field(
        description="sent: the email was accepted by the provider; failed: the provider refused "
        "it, try again (POST .../resend); sending: a try is in flight or its outcome is not "
        "known (resend is refused for a few minutes); unconfirmed: its outcome stayed unknown "
        "for those minutes, so it may have been delivered (a new send needs "
        "confirm_may_duplicate)."
    )


class SupportInboundMessageOut(_Out):
    """One email answer of the person (#878). A stranger's text: show it as text, never as
    markup, and its address as what the mail claims."""

    id: uuid.UUID
    body: str | None = Field(
        description="The mail's text alone, plain: never HTML, at most 10,000 characters. The "
        "quoted mail and the signature are taken off where they can be told; a ticket's reply "
        "address in it has lost its token. Null when no text of the person's was found: in a mail "
        "that came with files, besides the quoted mail (a photo sent alone, `attachment_count` "
        "above 0); or, with `truncated` true, in the part that was read of a longer mail, where "
        "nothing shows. Say so in the reader's language, and that the whole mail is in the support "
        "mailbox for 30 days from `received_at`, and nowhere after that. Never say that the person "
        "wrote nothing: they may have typed inside the quote, or in the part that was not read."
    )
    truncated: bool = Field(
        description="True when the mail's text was longer than what is kept, or than what is read "
        "of a mail: the whole mail is in the support mailbox, for 30 days from `received_at`. With "
        "a null `body`, nothing shows in the part that was read: the answer may be in the rest."
    )
    sender_email: str = Field(
        description="The address the mail claims to come from. UNVERIFIED: the mail reached "
        "the ticket because it was sent to the ticket's reply address, which says nothing about "
        "who wrote it. Label it so."
    )
    received_at: datetime = Field(description="When the provider received the mail.")
    created_at: datetime = Field(description="When it was stored on the ticket.")
    attachment_count: int = Field(
        description="How many files came with the mail. None is stored or served: they are in "
        "the support mailbox, for 30 days from `received_at`."
    )


class SupportReplySentOut(SupportReplyOut):
    """What sending or sending again answers: the reply and its ticket's status."""

    ticket_status: TicketStatus = Field(
        description="The ticket's status after the reply: an open ticket moves to in_progress, "
        "a closed one stays closed."
    )


class SupportTicketStatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: TicketStatus = Field(
        description="The ticket's new status. Any status may follow any other (a closed ticket "
        "can be reopened); the same status again changes nothing."
    )
