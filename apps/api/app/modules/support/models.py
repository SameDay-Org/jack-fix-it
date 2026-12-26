import uuid
from datetime import datetime
from enum import StrEnum
from typing import Final

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.config import SUPPORT_REPLY_TOKEN_LENGTH
from app.db import Base, IdTimestampsMixin, str_enum

# The longest ticket message, in characters, as stored (trimmed).
MESSAGE_MAX_LENGTH: Final = 2000
# The longest app version the app may report, e.g. "1.4.0 (52)".
APP_VERSION_MAX_LENGTH: Final = 32
# A visitor's contact on a ticket from the public form (#643): the name as typed, the email as
# an address takes at most.
CONTACT_NAME_MAX_LENGTH: Final = 80
CONTACT_EMAIL_MAX_LENGTH: Final = 254
# One ticket per user and Idempotency-Key (#380): the index decides between two creates racing
# with the same key. Keys are per user, so another user's never collides.
IDEMPOTENCY_KEY_INDEX: Final = "uq_support_tickets_user_id_idempotency_key"
# The same for a staff member's replies (#775): one reply per staff member and key.
REPLY_IDEMPOTENCY_KEY_INDEX: Final = "uq_support_ticket_replies_staff_user_id_idempotency_key"
# The longest page language a visitor's ticket keeps (#775).
CONTACT_LOCALE_MAX_LENGTH: Final = 8
# A person's email answer (#878): the longest text kept of one, the longest sender address
# (RFC 5321) and the longest provider id of a received email (a UUID today).
INBOUND_BODY_MAX_LENGTH: Final = 10_000
INBOUND_SENDER_MAX_LENGTH: Final = 254
INBOUND_PROVIDER_ID_MAX_LENGTH: Final = 64
# One stored message per received email: the index decides between two deliveries of one.
INBOUND_PROVIDER_EMAIL_ID_INDEX: Final = "uq_support_ticket_inbound_messages_provider_email_id"


class TicketTopic(StrEnum):
    """What the ticket is about, as the user picked it in the app."""

    ACCOUNT = "account"
    PAYMENT = "payment"
    JOB = "job"
    SAFETY = "safety"
    APP_PROBLEM = "app_problem"
    OTHER = "other"


class TicketStatus(StrEnum):
    OPEN = "open"  # nobody on the team took it yet, or its writer answered by email (#878)
    IN_PROGRESS = "in_progress"  # someone on the team is on it
    CLOSED = "closed"  # answered or settled; staff, or the writer's email answer, may reopen it


class TicketRole(StrEnum):
    """Who wrote the ticket, as they were when they wrote it: an app user (agents and admins
    use the panel and write no tickets), or a visitor with no account, from the public form."""

    CUSTOMER = "customer"
    PRO = "pro"
    VISITOR = "visitor"  # the public form (#643): no user, a contact name and email instead


class TicketPlatform(StrEnum):
    """The device the ticket was written on, as the app reports it."""

    IOS = "ios"
    ANDROID = "android"


class SupportTicket(IdTimestampsMixin, Base):
    """One message from a customer or a pro to the team ("Talk to Jack", #274), or from a
    visitor with no account through the public form (#643).

    `message` is stored as typed, not redacted: staff read it, and its writer in the app
    (#783), who may need to give a phone or an email to be reached. PII: never logged, never
    shown to another user.
    A visitor's ticket has no user: `role` is visitor, and `contact_name` and `contact_email`
    say who wrote it (staff read them in the ticket's detail only). An app user's ticket has
    neither.
    `role` is the writer's role when the ticket was written (a later role change does not
    rewrite it). `job_id` is a job the writer takes part in, when the ticket is about one.
    `status` changes by a staff action, or by the writer's email answer, which puts the ticket
    back to open (#878); each is audited (audit_log). `closed_at` is set while the ticket is
    closed and cleared when it is reopened.
    """

    __tablename__ = "support_tickets"
    __table_args__ = (
        CheckConstraint(
            f"char_length(message) BETWEEN 1 AND {MESSAGE_MAX_LENGTH}", name="message_length"
        ),
        CheckConstraint("message ~ '[^[:space:]]'", name="message_not_blank"),
        CheckConstraint(
            "(status = 'closed') = (closed_at IS NOT NULL)", name="closed_at_matches_status"
        ),
        CheckConstraint(
            f"char_length(app_version) BETWEEN 1 AND {APP_VERSION_MAX_LENGTH}",
            name="app_version_length",
        ),
        # A visitor's ticket and only it has no user, and a contact instead (#643).
        CheckConstraint("(user_id IS NULL) = (role = 'visitor')", name="visitor_has_no_user"),
        CheckConstraint(
            "(user_id IS NULL) = (contact_email IS NOT NULL)", name="visitor_has_contact"
        ),
        CheckConstraint(
            "(contact_name IS NULL) = (contact_email IS NULL)", name="contact_complete"
        ),
        CheckConstraint(
            f"char_length(contact_name) BETWEEN 1 AND {CONTACT_NAME_MAX_LENGTH} "
            "AND contact_name ~ '[^[:space:]]'",
            name="contact_name_length",
        ),
        CheckConstraint(
            f"char_length(contact_email) BETWEEN 3 AND {CONTACT_EMAIL_MAX_LENGTH} "
            "AND contact_email = lower(contact_email)",
            name="contact_email_form",
        ),
        # The writer's own list, newest first; also serves the user_id foreign key.
        Index("ix_support_tickets_user_id_created_at", "user_id", "created_at", "id"),
        # The staff list, newest first: one status, or all of them.
        Index("ix_support_tickets_status_created_at", "status", "created_at", "id"),
        Index("ix_support_tickets_created_at", "created_at", "id"),
        Index(
            IDEMPOTENCY_KEY_INDEX,
            "user_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        CheckConstraint(
            f"reply_token ~ '^[0-9a-f]{{{SUPPORT_REPLY_TOKEN_LENGTH}}}$'", name="reply_token_form"
        ),
        # One ticket per reply token (#878).
        Index(
            "uq_support_tickets_reply_token",
            "reply_token",
            unique=True,
            postgresql_where=text("reply_token IS NOT NULL"),
        ),
    )

    # NULL for a visitor's ticket (#643).
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    role: Mapped[TicketRole] = mapped_column(str_enum(TicketRole, "role"))
    topic: Mapped[TicketTopic] = mapped_column(str_enum(TicketTopic, "topic"))
    message: Mapped[str] = mapped_column(Text)
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id"), index=True)
    status: Mapped[TicketStatus] = mapped_column(
        str_enum(TicketStatus, "status"), server_default=TicketStatus.OPEN.value
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    app_version: Mapped[str | None] = mapped_column(String(APP_VERSION_MAX_LENGTH))
    platform: Mapped[TicketPlatform | None] = mapped_column(str_enum(TicketPlatform, "platform"))
    # The create's Idempotency-Key (#380), NULL without one, and the SHA-256 (hex) of the body
    # it came with, so a retry with another body is refused; the message is never stored a
    # second time in clear. A key older than the window stays here until the same user sends
    # it again, which clears it from this ticket.
    idempotency_key: Mapped[uuid.UUID | None]
    idempotency_fingerprint: Mapped[str | None] = mapped_column(String(64))
    # A visitor's ticket only (#643): who to answer, as the public form took them (the email
    # trimmed and lowercased).
    contact_name: Mapped[str | None] = mapped_column(String(CONTACT_NAME_MAX_LENGTH))
    contact_email: Mapped[str | None] = mapped_column(String(CONTACT_EMAIL_MAX_LENGTH))
    # A visitor's page language, from the public form (#775): the language of a reply by email.
    # NULL for an app user's ticket (their account has it) and for a visitor's before #775.
    contact_locale: Mapped[str | None] = mapped_column(String(CONTACT_LOCALE_MAX_LENGTH))
    # What a person's email answer names the ticket by (#878): 128 random bits in lower-case
    # hex, in the Reply-To of the staff replies sent while SUPPORT_INBOUND_ENABLED is on
    # (`<local>+<token>@<domain>`). NULL until the first such reply, and again once the writer's
    # account is deleted (erasure.py), so a later answer matches nothing. A SECRET: whoever
    # holds it can write into the ticket's thread. Never logged, audited or sent by the API.
    reply_token: Mapped[str | None] = mapped_column(String(SUPPORT_REPLY_TOKEN_LENGTH))
    # How far the writer has read the team's answers in the app (#783): the created_at of the
    # newest reply they marked read, moved forward only. NULL until the first mark, and always
    # for a visitor's ticket, which nobody reads in the app.
    user_last_read_reply_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ReplyEmailStatus(StrEnum):
    """Whether the reply's email reached the provider (#775)."""

    SENDING = "sending"  # a try is claimed: in flight, or its outcome is not known
    SENT = "sent"
    FAILED = "failed"  # the provider refused it, for certain: staff may try again
    # An outcome that stayed unknown past the provider's idempotency retention: it may have been
    # delivered, and nothing can find out. Terminal: only an explicit, confirmed new send leaves it.
    UNCONFIRMED = "unconfirmed"


class SupportTicketReply(IdTimestampsMixin, Base):
    """What a staff member answered on a ticket, sent by email to its writer (#775), who also
    reads it in the app when they have an account (#783).

    `body` is the staff member's own text, plain, as written: PII, never logged, never in an
    audit row. The writer's address is not stored here: the ticket knows it (a visitor's
    contact_email, an app user's account). `email_status` is `sending` from the moment a try is
    claimed (committed BEFORE the email goes), `sent` once the provider accepted the message,
    `failed` when it refused it for certain; a try whose outcome is not known stays `sending` and
    is NEVER sent again by the api: after the sending timeout it counts as `unconfirmed`, and only
    a staff member's explicit confirmation sends it again (a new attempt, a new key).
    `claim_seq` is the token of the current claim: an outcome counts only for the claim it came
    from.
    `send_attempts` counts the tries and keys each one to the provider: every try is a new message
    (a new attempt, a new key) dispatched once. The idempotency key and fingerprint make a retried
    send answer the first reply instead of writing a second.
    `created_at` is the database's clock at the insert, under the ticket's row lock, so a
    ticket's replies commit in the order of their times: the writer's read position relies on
    it (#783), and so does who wrote last (#878, whose messages take theirs the same way).
    """

    __tablename__ = "support_ticket_replies"
    __table_args__ = (
        CheckConstraint(
            f"char_length(body) BETWEEN 1 AND {MESSAGE_MAX_LENGTH}", name="body_length"
        ),
        CheckConstraint("body ~ '[^[:space:]]'", name="body_not_blank"),
        CheckConstraint("send_attempts >= 1", name="send_attempts_positive"),
        CheckConstraint("claim_seq >= 1", name="claim_seq_positive"),
        # A ticket's thread, oldest first; also serves the ticket_id foreign key.
        Index("ix_support_ticket_replies_ticket_id_created_at", "ticket_id", "created_at", "id"),
        # A staff member's replies of the last day; also serves the staff_user_id foreign key.
        Index("ix_support_ticket_replies_staff_user_id_created_at", "staff_user_id", "created_at"),
        Index(
            REPLY_IDEMPOTENCY_KEY_INDEX,
            "staff_user_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    ticket_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("support_tickets.id"))
    staff_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text)
    email_status: Mapped[ReplyEmailStatus] = mapped_column(
        str_enum(ReplyEmailStatus, "email_status")
    )
    send_attempts: Mapped[int] = mapped_column(SmallInteger, server_default="1")
    # The token of the CURRENT claim: every claim (the first send, a retry of the same attempt, a
    # new attempt) moves it by one, and a try's outcome is recorded only while its own claim is
    # still the current one, so a late answer never overwrites what a newer claim did (#797).
    claim_seq: Mapped[int] = mapped_column(Integer, server_default="1")
    # When the current claim was made, by the database's clock at the claim's statement (not the
    # transaction's start): how long a reply has been `sending`. A coarse clock, only used to end
    # the wait; it never authorizes a dispatch.
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )
    idempotency_key: Mapped[uuid.UUID | None]
    idempotency_fingerprint: Mapped[str | None] = mapped_column(String(64))


class SupportTicketInboundMessage(IdTimestampsMixin, Base):
    """What the person answered by email to a staff reply (#878), as the provider received it.

    Everything here is UNVERIFIED and a stranger's: the mail reached the ticket because it was
    sent to the ticket's reply token, which proves the sender holds the token, not who they are.
    `sender_email` is the address the mail claims (one cleaned line, shown as unverified),
    `body` its text alone (never HTML; the quoted history and the signature taken off as far as
    that can be told, cut to INBOUND_BODY_MAX_LENGTH, `truncated` when it or the mail was too long),
    `attachment_count` how many files came with it (none is stored: they are in the support
    mailbox for 30 days). `body` is NULL for a mail of files where no text of the person's was
    found, a photo sent alone; and, with `truncated`, for a mail of which only a part was read
    and nothing in that part shows: the answer may be in the rest. The panel says either in its
    own words, and never shows a file's name.
    PII: `body` and `sender_email` are never logged and never in an audit row.
    `provider_email_id` is the provider's id of the received email: one message per id, so a
    delivery sent again stores nothing. `received_at` is when the provider received the mail;
    `created_at` when the api stored it (the clock under the ticket's lock, as a reply's).
    Deleted with the writer's account (erasure.py).
    """

    __tablename__ = "support_ticket_inbound_messages"
    __table_args__ = (
        CheckConstraint(
            f"char_length(body) BETWEEN 1 AND {INBOUND_BODY_MAX_LENGTH}", name="body_length"
        ),
        CheckConstraint("body ~ '[^[:space:]]'", name="body_not_blank"),
        CheckConstraint("char_length(sender_email) >= 1", name="sender_email_not_empty"),
        CheckConstraint("char_length(provider_email_id) >= 1", name="provider_email_id_not_empty"),
        CheckConstraint("attachment_count >= 0", name="attachment_count_range"),
        # A mail with neither, read to its end, is dropped (inbound.py): there is nothing of it to
        # show. One that was cut before any text that shows is kept, to say so.
        CheckConstraint(
            "body IS NOT NULL OR attachment_count > 0 OR truncated", name="text_or_attachment"
        ),
        # A ticket's thread, oldest first; also serves the ticket_id foreign key.
        Index(
            "ix_support_ticket_inbound_messages_ticket_id_created_at",
            "ticket_id",
            "created_at",
            "id",
        ),
        Index(INBOUND_PROVIDER_EMAIL_ID_INDEX, "provider_email_id", unique=True),
    )

    ticket_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("support_tickets.id"))
    provider_email_id: Mapped[str] = mapped_column(String(INBOUND_PROVIDER_ID_MAX_LENGTH))
    sender_email: Mapped[str] = mapped_column(String(INBOUND_SENDER_MAX_LENGTH))
    body: Mapped[str | None] = mapped_column(Text)
    truncated: Mapped[bool] = mapped_column(server_default=text("false"))
    attachment_count: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
