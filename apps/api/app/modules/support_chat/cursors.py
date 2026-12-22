"""Cursors of the live support chat: a position in a list, `(timestamp, id)`, as an opaque
string. The pro's list and both threads use a row's `(created_at, id)` (#733, #734); the team's
inbox (#735) uses its group's sort key, and its cursor names the group, so a cursor of one
group never positions another.

A cursor only positions a page: whatever it holds, a list never leaves the rows its statement
names (the caller's own chats, one chat's messages, one group). It holds a timestamp and an id:
never logged.
"""

import base64
import binascii
import uuid
from datetime import UTC, datetime

from app.modules.support_chat.errors import InvalidSupportChatInputError
from app.modules.support_chat.models import SupportChat, SupportChatMessage, SupportChatStatus

# A position in a list: a row's sort key and id. A page starts strictly past it.
Position = tuple[datetime, uuid.UUID]


def encode_position(at: datetime, row_id: uuid.UUID) -> str:
    """A position as a cursor; `decode_position` reads it back."""
    return _encode(f"{at.isoformat()}|{row_id}")


def encode_row(row: SupportChat | SupportChatMessage) -> str:
    """The cursor right at a row, by its `(created_at, id)`."""
    return encode_position(row.created_at, row.id)


def decode_position(cursor: str) -> Position:
    """A cursor of `encode_position`; anything else is a 422."""
    parts = _decode(cursor).split("|")
    if len(parts) != 2:
        raise InvalidSupportChatInputError
    return _position(*parts)


def encode_group_position(group: SupportChatStatus, at: datetime, row_id: uuid.UUID) -> str:
    """A position in one group of the team's inbox, naming the group."""
    return _encode(f"{group.value}|{at.isoformat()}|{row_id}")


def decode_group_position(cursor: str, group: SupportChatStatus) -> Position:
    """A cursor of `encode_group_position` for this group; one of another group, or anything
    else, is a 422."""
    parts = _decode(cursor).split("|")
    if len(parts) != 3 or parts[0] != group.value:
        raise InvalidSupportChatInputError
    return _position(parts[1], parts[2])


def _encode(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode(cursor: str) -> str:
    try:
        return base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise InvalidSupportChatInputError from None


def _position(at: str, row_id: str) -> Position:
    try:
        decoded = datetime.fromisoformat(at)
        if decoded.tzinfo is None:
            raise ValueError("naive timestamp")
        return decoded.astimezone(UTC), uuid.UUID(row_id)
    except (ValueError, OverflowError):
        raise InvalidSupportChatInputError from None
