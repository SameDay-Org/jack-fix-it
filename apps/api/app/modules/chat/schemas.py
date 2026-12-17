"""The job chat as its participants and staff see it (#71).

A sender is named by their side only ("me", "customer", "pro"): never a user id, a name, an
email or a phone. The other side's messages carry their photo, signed (uploads.party_photos).
Bodies are as stored: already redacted when written. Only staff see the
original of a redacted message (#72), and only while it is kept. A receipt (#331) says how far
a message got with the other side: it tells the sender only that the other side's app fetched
or read the thread, never when or on which device.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.modules.addresses.schemas import NO_NUL
from app.modules.chat.models import MESSAGE_MAX_LENGTH, Receipt


class Sender(StrEnum):
    ME = "me"
    CUSTOMER = "customer"
    PRO = "pro"


class ChatWarning(StrEnum):
    """Why the sender should look at what was stored; the app shows its own copy (#74)."""

    CONTACT_DETAILS_HIDDEN = "contact_details_hidden"


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatMessageOut(_Out):
    id: uuid.UUID
    sender: Sender = Field(
        description="me for the caller's own messages, else the other side: customer or pro."
    )
    body: str = Field(
        description="The text as stored: contact details (phones, emails, links, addresses) "
        "were replaced by ••• when it was sent."
    )
    redacted: bool = Field(description="True when something in the text was masked.")
    created_at: datetime
    receipt: Receipt | None = Field(
        description="On the caller's own messages (sender me): seen once the other side marked "
        "it read, delivered once their app fetched it (a page of the chat returned it), sent "
        "before that. Null on the other side's messages. A push notification does not count as "
        "delivered."
    )
    sender_photo_url: str | None = Field(
        default=None,
        description="On the other side's messages: their photo as a presigned GET URL, valid "
        "DOWNLOAD_URL_TTL_SECONDS (the pro's profile photo, the customer's ID photo), of its "
        "privacy-safe copy: an opaque key, metadata stripped. Null when they have none, until "
        "the copy is ready (minutes after the photo is set), when their account was deleted, and "
        "when the storage cannot sign it (logged). Null on the caller's own messages "
        "(sender me): the app has the caller's photo from GET /v1/auth/me. Always sent; "
        "optional in the schema so clients built before it keep compiling.",
    )


class SentMessageOut(ChatMessageOut):
    warning: ChatWarning | None = Field(
        description="contact_details_hidden when something in the text was masked (redacted is "
        "true): the app tells the sender that contact details are not shared in the chat. Null "
        "otherwise."
    )


class ChatReceiptOut(_Out):
    id: uuid.UUID = Field(description="One of the caller's own messages (sender me).")
    receipt: Receipt = Field(description="Its receipt now, as `receipt` on a message.")


class ChatPage(_Out):
    items: list[ChatMessageOut] = Field(description="Newest first.")
    next_cursor: str | None = Field(
        description="Pass as `cursor` for older messages. Always null on an `after` page."
    )
    unread_count: int = Field(
        description="The other side's messages after the caller's read marker (all of the "
        "chat, not only this page)."
    )
    # The poll's fields (#73) have defaults: always sent, optional in the schema so clients
    # built before them keep compiling. The generated types make a field with a default in its
    # JSON schema required, so a default other than null comes from a factory, which puts none
    # there (bool() is False).
    newest_cursor: str | None = Field(
        default=None,
        description="Pass as `after` on the next poll: the position of the newest message in "
        "`items`; on an `after` page with nothing new, the position it was given. Null on an "
        "older page (`cursor`) and on the first page of an empty chat. Always sent.",
    )
    more_after: bool = Field(
        default_factory=bool,
        description="True when this `after` page left newer messages out (more than the page "
        "size arrived): ask again at once with `newest_cursor`. Always false on other pages. "
        "Always sent.",
    )
    receipts: list[ChatReceiptOut] = Field(
        default_factory=list,
        description="On an `after` page: the current receipt of the caller's own newest "
        "messages (up to the page size, newest first), in `items` or not, so a poll moves the "
        "ticks of messages the client already holds. Empty on other pages: their items carry "
        "their receipts. Always sent.",
    )


class StaffChatMessageOut(_Out):
    id: uuid.UUID
    sender: Sender = Field(description="customer or pro.")
    body: str
    redacted: bool
    original: str | None = Field(
        description="What the sender typed, for a redacted message whose original is still kept "
        "(encrypted, for CHAT_ORIGINAL_RETENTION_DAYS); null otherwise, or when it cannot be "
        "read. Every response that carries one is audited."
    )
    created_at: datetime
    receipt: Receipt = Field(
        description="How far the message got with the other side (the one who did not send "
        "it): seen, delivered or sent, as its sender sees it."
    )


class StaffChatPage(_Out):
    items: list[StaffChatMessageOut] = Field(description="Newest first.")
    next_cursor: str | None = Field(description="Pass as `cursor` for older messages.")


class ChatMessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=MESSAGE_MAX_LENGTH, pattern=NO_NUL
        ),
    ] = Field(
        description="The text, trimmed. Contact details in it are masked before it is stored; "
        "only the masked text is shown. When something was masked, the original is kept "
        "encrypted for staff only and deleted after the retention period (90 days by default)."
    )


class ChatReadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    up_to: uuid.UUID = Field(
        description="The newest message the caller has seen. The marker only moves forward: an "
        "older message changes nothing."
    )


class ChatReadOut(_Out):
    unread_count: int = Field(description="The caller's unread count once the marker moved.")


class ChatOffenderFlagOut(_Out):
    id: uuid.UUID
    user_id: uuid.UUID = Field(description="The sender whose messages were redacted.")
    job_id: uuid.UUID = Field(description="The job of the redaction that opened the flag.")
    window_count: int = Field(
        description="The most redacted messages of the sender seen within one window "
        "(CHAT_OFFENDER_WINDOW_DAYS) while the flag is open."
    )
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None


class ChatOffenderFlagPage(_Out):
    items: list[ChatOffenderFlagOut] = Field(description="Newest first.")
    next_cursor: str | None = Field(description="Pass as `cursor` for older flags.")
