"""The live support chat's tables (#732): a pro's conversations with the team (the BDC).

The rules these tables hold, for every piece that builds on them:

- **One active chat per pro.** A chat is active while `requested` or `open` (ACTIVE_STATUSES).
  A partial unique index (ACTIVE_CHAT_INDEX) refuses a second one, so two creates racing give
  one chat. A pro may hold any number of closed chats.
- **The history is kept forever.** A closed chat stays readable and is never reopened; no purge
  removes a chat, a message or a read marker.
- **Staff-only text, stored as typed.** Only the pro and the team read a subject or a body, so
  nothing is redacted. PII: a subject or a body is never logged and never shown to another user.
- **Order.** The service takes a message's `created_at` from the database clock under the chat's
  row lock, so a chat's messages commit in (created_at, id) order. The `after` cursor and the
  read markers rely on it.
- **Account deletion** (support_chat.erasure): the rows stay as staff's record. The text of the
  pro's chats goes: the subject of each and the body of every message in it, the team's too
  (privacy-v2 7.2). A chat still active is closed with no closer.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Final

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, IdTimestampsMixin, str_enum

# The longest subject, in characters, as stored (trimmed). The subject is the chat's name.
SUBJECT_MAX_LENGTH: Final = 80
# The longest message body, in characters, as stored (trimmed).
MESSAGE_MAX_LENGTH: Final = 2000
# One active chat per pro: the index decides between two creates racing.
ACTIVE_CHAT_INDEX: Final = "uq_support_chats_pro_user_id_active"
# The convention's name for this foreign key is 64 characters, one more than Postgres keeps, so
# it is named by hand: the referred table goes by its last word.
LAST_READ_MESSAGE_FK: Final = "fk_support_chat_reads_last_read_message_id_messages"


class SupportChatStatus(StrEnum):
    REQUESTED = "requested"  # the pro asked and nobody on the team has accepted yet
    OPEN = "open"  # an agent accepted it with the first message, and both write
    CLOSED = "closed"  # the team closed it, or the pro's account was deleted; read-only for good


# A chat in one of these waits for the team or is being worked: the pro can hold one at a time.
ACTIVE_STATUSES: Final = (SupportChatStatus.REQUESTED, SupportChatStatus.OPEN)
_ACTIVE = ", ".join(f"'{status.value}'" for status in ACTIVE_STATUSES)


class SupportChat(IdTimestampsMixin, Base):
    """One conversation of a pro with the team, named by its subject.

    It starts `requested`: the pro waits and nobody writes. An agent accepts it with the first
    message, which makes it `open` and assigned to that agent (`assigned_agent_id`,
    `accepted_at`, never cleared; an admin may reassign it). It ends only when the team closes
    it (`closed_at`, `closed_by_id`), or when the pro's account is deleted (`closed_by_id`
    stays NULL). `last_message_at` is the newest message's created_at, set by every send under
    this row's lock.
    `subject` is stored as the pro typed it: staff-only text, never logged.
    """

    __tablename__ = "support_chats"
    __table_args__ = (
        CheckConstraint(
            f"char_length(subject) BETWEEN 1 AND {SUBJECT_MAX_LENGTH}", name="subject_length"
        ),
        CheckConstraint("subject ~ '[^[:space:]]'", name="subject_not_blank"),
        CheckConstraint(
            "(assigned_agent_id IS NULL) = (accepted_at IS NULL)", name="assignment_complete"
        ),
        # Nobody writes before the accept.
        CheckConstraint(
            "status <> 'requested' OR (accepted_at IS NULL AND last_message_at IS NULL)",
            name="requested_unaccepted",
        ),
        CheckConstraint("status <> 'open' OR accepted_at IS NOT NULL", name="open_accepted"),
        # The accept writes the first message in its own transaction.
        CheckConstraint(
            "accepted_at IS NULL OR last_message_at IS NOT NULL", name="accepted_has_message"
        ),
        CheckConstraint(
            "(status = 'closed') = (closed_at IS NOT NULL)", name="closed_at_matches_status"
        ),
        CheckConstraint("closed_by_id IS NULL OR status = 'closed'", name="closed_by_only_closed"),
        # The pro's list, newest first; also serves the pro_user_id foreign key.
        Index("ix_support_chats_pro_user_id_created_at", "pro_user_id", "created_at", "id"),
        Index(
            ACTIVE_CHAT_INDEX,
            "pro_user_id",
            unique=True,
            postgresql_where=text(f"status IN ({_ACTIVE})"),
        ),
        # The team's inbox, one group per status: requested by age, open by its latest
        # message, closed by when it closed.
        Index("ix_support_chats_status_created_at", "status", "created_at", "id"),
        Index("ix_support_chats_status_last_message_at", "status", "last_message_at", "id"),
        Index("ix_support_chats_status_closed_at", "status", "closed_at", "id"),
    )

    pro_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    subject: Mapped[str] = mapped_column(String(SUBJECT_MAX_LENGTH))
    status: Mapped[SupportChatStatus] = mapped_column(
        str_enum(SupportChatStatus, "status"), server_default=SupportChatStatus.REQUESTED.value
    )
    # The staff member who accepted it, or the one an admin reassigned it to.
    assigned_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The staff member who closed it; NULL when the account deletion closed it.
    closed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)


class SupportChatMessage(IdTimestampsMixin, Base):
    """One text message in a support chat. Append-only: the app never edits or deletes one,
    and only the account deletion rewrites a body (support_chat.erasure).

    `body` is the text as typed (trimmed), not redacted: staff-only, never logged.
    `from_staff` is true for the team's messages, so the unread counts tell the two sides
    apart without a join. Nothing ties it to `sender_id`: access and the erasure never rest
    on it alone.
    `created_at` is taken by the service from the database clock under the chat's row lock, so
    a chat's messages commit in (created_at, id) order, which the `after` cursor relies on.
    """

    __tablename__ = "support_chat_messages"
    __table_args__ = (
        CheckConstraint(
            f"char_length(body) BETWEEN 1 AND {MESSAGE_MAX_LENGTH}", name="body_length"
        ),
        CheckConstraint("body ~ '[^[:space:]]'", name="body_not_blank"),
        # The thread, both cursors and the unread counts walk (created_at, id) in a chat; also
        # serves the chat_id foreign key.
        Index("ix_support_chat_messages_chat_id_created_at", "chat_id", "created_at", "id"),
    )

    chat_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("support_chats.id"))
    # The pro, or a staff member.
    sender_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    from_staff: Mapped[bool]
    body: Mapped[str] = mapped_column(Text)


class SupportChatRead(IdTimestampsMixin, Base):
    """How far one user has read a support chat: their read marker, moved forward only. The
    pro has one, and each staff member their own.

    `last_read_message_at` is the marked message's created_at, copied so the marker compares
    with messages by (created_at, id) without a join (a message's created_at never changes)."""

    __tablename__ = "support_chat_reads"
    # Its index also serves the chat_id foreign key.
    __table_args__ = (UniqueConstraint("chat_id", "user_id"),)

    chat_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("support_chats.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    last_read_message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("support_chat_messages.id", name=LAST_READ_MESSAGE_FK), index=True
    )
    last_read_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
