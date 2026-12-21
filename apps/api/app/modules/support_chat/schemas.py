"""The live support chat as the pro sees it (#733): their own conversations with the team.

The subject is the pro's own text, stored as typed. It leaves the API only to that pro here
(and to the team in the panel's routes): no other user ever reads it.
"""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.modules.addresses.schemas import NO_NUL
from app.modules.support_chat.models import SUBJECT_MAX_LENGTH, SupportChatStatus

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


class SupportChatPage(_Out):
    items: list[SupportChatOut] = Field(description="Newest first.")
    next_cursor: str | None = Field(description="Pass as `cursor` for older conversations.")
    unread_total: int = Field(
        description="The team's unread messages across all of the caller's conversations, "
        "not only this page's: the badge on the Account tab's Live chat row."
    )
