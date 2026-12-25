"""The live support chat as the pro sees it (#733, #734): their own conversations with the
team, and the messages of each; and as the team sees it in the panel (#735): the inbox, its
counts and every conversation's thread, and what the team does with one (#736): accept it with
the first message, write, close, hand it over.

The subject and the bodies are stored as typed. They leave the API only to that pro and to the
team: no other user ever reads them. To the pro a message is named by its side only, me or
team: never a user id or a staff member's name. To the team a message is the pro's or the
staff's, and a staff message carries its writer's first name.
"""

import unicodedata
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from app.modules.addresses.schemas import NO_NUL
from app.modules.support_chat.models import (
    MESSAGE_MAX_LENGTH,
    SUBJECT_MAX_LENGTH,
    SupportChatStatus,
)
from app.modules.users.schemas import deleted_party

# The only format characters (Unicode category Cf) a subject may hold (#811): the zero width
# non-joiner U+200C, which Persian and the Indic scripts need inside words, and the zero width
# joiner U+200D, which joins emoji sequences (a family, a profession) and shapes the Indic
# scripts. Every other Cf character is refused, since none of them shows and some change what
# the team reads:
# - the bidi embeddings, overrides and isolates (U+202A-U+202E, U+2066-U+2069) and the
#   direction marks (U+200E, U+200F, U+061C), which can reverse the text around them;
# - the zero width space U+200B, the word joiner U+2060, the invisible operators
#   (U+2061-U+2064) and the byte order mark U+FEFF;
# - the soft hyphen U+00AD;
# - the tag characters (U+E0001, U+E0020-U+E007F), which spell text nobody sees; so a
#   subdivision flag (England, Scotland, Wales), built from them, is refused too.
SUBJECT_FORMAT_ALLOWED: Final = frozenset({"\N{ZERO WIDTH NON-JOINER}", "\N{ZERO WIDTH JOINER}"})
# The categories with nothing to see: format, the separators (space, line, paragraph), the
# controls and the unassigned code points (Python 3.12's unicodedata: Unicode 15.0).
_UNSEEN_CATEGORIES: Final = frozenset({"Cf", "Zs", "Zl", "Zp", "Cc", "Cn"})


def _readable_subject(subject: str) -> str:
    """A subject the team reads as the pro typed it (#811), checked on the trimmed text: no
    format character but the two joiners, and at least one character outside the unseen
    categories (so not only joiners, spaces, controls or unassigned code points)."""
    categories = [unicodedata.category(char) for char in subject]
    for char, category in zip(subject, categories, strict=True):
        if category == "Cf" and char not in SUBJECT_FORMAT_ALLOWED:
            raise ValueError("an invisible format character")
    if all(category in _UNSEEN_CATEGORIES for category in categories):
        raise ValueError("no visible character")
    return subject


# The length (1 to SUBJECT_MAX_LENGTH) counts the trimmed text, every character as typed,
# the joiners included; a NUL is refused.
Subject = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=SUBJECT_MAX_LENGTH, pattern=NO_NUL
    ),
    AfterValidator(_readable_subject),
]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SupportChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: Subject = Field(
        description=f"What the conversation is about, trimmed: 1 to {SUBJECT_MAX_LENGTH} "
        "characters, at least one of them visible. No invisible format character (zero-width "
        "space, text direction control, tag) but the zero width joiner and non-joiner. It "
        "names the conversation and is read by the team only."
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


# --- The team's side (#735) -------------------------------------------------------------


class SupportChatInboxItem(_Out):
    """One conversation in the panel's inbox and at the top of its thread."""

    id: uuid.UUID
    subject: str = Field(description="The conversation's name, as the pro typed it.")
    status: SupportChatStatus
    pro_first_name: str | None = Field(
        description="The pro's first name alone; null when they have none, it shows a contact "
        "detail, or the account was deleted."
    )
    pro_deleted: bool = deleted_party("pro")
    assignee_id: uuid.UUID | None = Field(
        description="Who on the team it is assigned to: the one who accepted it, or the one an "
        "admin reassigned it to. Null while it waits to be accepted."
    )
    assignee_first_name: str | None = Field(
        description="The assignee's first name alone; null when there is no assignee, or they "
        "have none or it shows a contact detail."
    )
    closed_by_id: uuid.UUID | None = Field(
        description="Who on the team closed it. Null while it is not closed, and when the pro's "
        "account deletion closed it."
    )
    closed_by_first_name: str | None = Field(
        description="The closer's first name alone; null as closed_by_id is, or when they have "
        "none or it shows a contact detail."
    )
    created_at: datetime
    accepted_at: datetime | None = Field(description="When the team accepted it; null before.")
    last_message_at: datetime | None = Field(
        description="When the newest message was written; null before the first."
    )
    closed_at: datetime | None = Field(description="Set while the conversation is closed.")
    unread_count: int = Field(
        description="The pro's messages after the caller's own read position in this "
        "conversation: all of them when the caller never read it. Each staff member has their "
        "own."
    )


class SupportChatInboxPage(_Out):
    items: list[SupportChatInboxItem] = Field(
        description="requested: oldest first; open: latest message first; closed: latest "
        "closed first."
    )
    next_cursor: str | None = Field(
        description="Pass as `cursor`, with the same `group`, for the next page."
    )


class SupportChatInboxSummary(_Out):
    requested: int = Field(description="Conversations waiting for someone to accept them.")
    unread_chats: int = Field(
        description="The caller's own open conversations (assigned to them) with a message of "
        "the pro after the caller's read position: the panel's badge and tab title. For an "
        "admin, also the open conversations whose assignee cannot attend them (no longer an "
        "active agent or admin, or an agent without support_chat), which only an admin can "
        "hand over."
    )


class SupportChatStaffSender(StrEnum):
    PRO = "pro"
    STAFF = "staff"


class SupportChatStaffMessageOut(_Out):
    id: uuid.UUID
    sender: SupportChatStaffSender = Field(description="Who wrote it: the pro, or the team.")
    staff_first_name: str | None = Field(
        description="The staff writer's first name alone; null for the pro's messages, and "
        "when the writer has none or it shows a contact detail."
    )
    body: str = Field(description="The text as its writer typed it (trimmed).")
    created_at: datetime


class SupportChatStaffThread(_Out):
    chat: SupportChatInboxItem = Field(
        description="The conversation as the inbox lists it, with the caller's unread count."
    )
    items: list[SupportChatStaffMessageOut] = Field(description="Newest first.")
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
        description="The pro's messages after the caller's own read position in this "
        "conversation (all of it, not only this page)."
    )


class SupportChatAcceptOut(_Out):
    """An accepted conversation (#736): now open and assigned to the caller, with the first
    message the caller wrote."""

    chat: SupportChatInboxItem = Field(
        description="The conversation as the inbox lists it, with the caller's unread count."
    )
    message: SupportChatStaffMessageOut = Field(description="The first message, as stored.")


class SupportChatAssigneeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: uuid.UUID = Field(
        description="The staff member who takes the conversation over: an active agent or admin."
    )
