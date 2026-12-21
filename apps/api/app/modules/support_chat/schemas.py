"""The live support chat as the pro sees it (#733, #734): their own conversations with the
team, and the messages of each.

The subject and the bodies are stored as typed. They leave the API only to that pro here (and
to the team in the panel's routes): no other user ever reads them. A message is named by its
side only, me or team: never a user id or a staff member's name.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.modules.addresses.schemas import NO_NUL
from app.modules.support_chat.models import (
    MESSAGE_MAX_LENGTH,
    SUBJECT_MAX_LENGTH,
    SupportChatStatus,
)

Subject = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=SUBJECT_MAX_LENGTH, pattern=NO_NUL
    ),
]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SupportChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: Subject = Field(
        description=f"What the conversation is about, trimmed: 1 to {SUBJECT_MAX_LENGTH} "
        "characters. It names the conversation and is read by the team only."
    )


class SupportChatOut(_Out):
    """One of the caller's conversations with the team."""

    id: uuid.UUID
    subject: str = Field(description="The conversation's name, as the pro typed it.")
    status: SupportChatStatus = Field(
        description="requested: waiting for the team to accept it, nobody writes yet; open: "
        "accepted, both sides write; closed: the team closed it, read-only for good."
    )
    created_at: datetime
    accepted_at: datetime | None = Field(description="When the team accepted it; null before.")
    closed_at: datetime | None = Field(description="Set while the conversation is closed.")
    last_message_at: datetime | None = Field(
        description="When its newest message was sent; null while it has none."
    )
    unread_count: int = Field(
        description="The team's messages after the caller's read position in this conversation."
    )


class SupportChatSender(StrEnum):
    ME = "me"
    TEAM = "team"


class SupportChatMessageOut(_Out):
    id: uuid.UUID
    sender: SupportChatSender = Field(
        description="me for the caller's own messages, team for the team's (whoever on the "
        "team wrote it)."
    )
    body: str = Field(description="The text as its writer typed it (trimmed).")
    created_at: datetime


class SupportChatThread(_Out):
    chat: SupportChatOut = Field(
        description="The conversation now: a requested one has no messages yet (the waiting "
        "screen), a closed one is read-only."
    )
    items: list[SupportChatMessageOut] = Field(description="Newest first.")
    next_cursor: str | None = Field(
        description="Pass as `cursor` for older messages. Always null on an `after` page."
    )
    newest_cursor: str | None = Field(
        description="Pass as `after` on the next poll: the position of the newest message in "
        "`items`; on an `after` page with nothing new, the position it was given. Null on an "
        "older page (`cursor`) and on the first page of a conversation with no messages."
    )
    more_after: bool = Field(
        description="True when this `after` page left newer messages out (more than the page "
        "size arrived): ask again at once with `newest_cursor`. Always false on other pages."
    )
    unread_count: int = Field(
        description="The team's messages after the caller's read position in this "
        "conversation (all of it, not only this page)."
    )


class SupportChatMessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=MESSAGE_MAX_LENGTH, pattern=NO_NUL
        ),
    ] = Field(
        description=f"The text, trimmed: 1 to {MESSAGE_MAX_LENGTH} characters. Read by the "
        "team only; stored as typed."
    )


class SupportChatReadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    up_to: uuid.UUID = Field(
        description="The newest message of this conversation the caller has seen. The read "
        "position only moves forward: an older message changes nothing."
    )


class SupportChatReadOut(_Out):
    unread_count: int = Field(
        description="The caller's unread count in this conversation once the position moved."
    )


class SupportChatPage(_Out):
    items: list[SupportChatOut] = Field(description="Newest first.")
    next_cursor: str | None = Field(description="Pass as `cursor` for older conversations.")
    unread_total: int = Field(
        description="The team's unread messages across all of the caller's conversations, "
        "not only this page's: the badge on the Account tab's Live chat row."
    )
