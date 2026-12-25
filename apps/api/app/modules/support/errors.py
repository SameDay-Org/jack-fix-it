from app.errors import AppError, ConflictError, NotFoundError


class TicketNotFoundError(NotFoundError):
    """No support ticket with this id: for staff, none at all; for an app user, none of theirs
    (#783), in the same words, so the answer never tells whether another one exists."""

    code = "ticket_not_found"
    message = "Support ticket not found."


class InvalidTicketJobError(AppError):
    """A ticket about a job the writer takes no part in. An unknown job answers the same, so
    the answer never tells whether a job exists."""

    status_code = 422
    code = "invalid_job"
    message = "The job is not one of yours."


class SupportUnavailableError(AppError):
    """The public form's limits could not be checked (Redis down or too slow): nothing is
    stored or sent (#714). One body, whichever limit it was."""

    status_code = 503
    code = "support_unavailable"
    message = "The support form is unavailable right now. Try again later."


class InvalidTicketInputError(AppError):
    """What the schema cannot check alone: a bad cursor. The same body as any other validation
    error."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."


class IdempotencyKeyReusedError(ConflictError):
    """The writer's Idempotency-Key already made a ticket from another body (#380). Keys are
    per user: another user's key is never a conflict, so this reveals nothing about anyone
    else."""

    code = "idempotency_key_reused"
    message = "This Idempotency-Key was already used with a different ticket."


class NoRecipientError(ConflictError):
    """A reply to a ticket whose writer deleted their account (#97): no address is left, so
    nothing is stored or sent (#775)."""

    code = "no_recipient"
    message = "The writer of this ticket has no email address left to answer."


class ReplyNotFoundError(NotFoundError):
    """No reply with this id on this ticket (#775)."""

    code = "reply_not_found"
    message = "Reply not found."


class InvalidSupportReplyError(AppError):
    """A read position on a reply that is not on this ticket (#783)."""

    status_code = 422
    code = "invalid_reply"
    message = "The reply is not on this ticket."


class ReplyAlreadySentError(ConflictError):
    """Only a reply whose email was not delivered is sent again (#775)."""

    code = "reply_already_sent"
    message = "This reply was already delivered."


class ReplySendingError(ConflictError):
    """A try of this reply's email is in flight, or its outcome is not known yet (#775)."""

    code = "reply_sending"
    message = "This reply's email is being sent. Try again in a few minutes."


class ReplyUnconfirmedError(ConflictError):
    """The reply's email may have been delivered and nothing can confirm it (#775)."""

    code = "reply_unconfirmed"
    message = (
        "This reply's delivery could not be confirmed and it may have reached the writer. "
        "Send it again only after confirming that a second copy is acceptable."
    )


class ReplyAttemptLimitError(ConflictError):
    """The reply has had its most provider attempts (#829): SUPPORT_REPLY_MAX_ATTEMPTS, the first
    send included. Nothing is sent; a new reply is the way on."""

    code = "reply_attempt_limit"
    message = "This reply has been sent as many times as it is allowed. Write a new reply."


class ReplyIdempotencyKeyReusedError(ConflictError):
    """The staff member's Idempotency-Key already wrote a reply from another text or on another
    ticket (#775). Keys are per staff member."""

    code = "idempotency_key_reused"
    message = "This Idempotency-Key was already used with a different reply."


class TicketReplyLimitError(AppError):
    """A ticket takes at most SUPPORT_REPLY_MAX_PER_TICKET replies (#775)."""

    status_code = 429
    code = "ticket_reply_limit"
    message = "This ticket has reached its limit of replies."


class StaffReplyLimitError(AppError):
    """A staff member sends at most SUPPORT_REPLY_DAILY_LIMIT_PER_STAFF replies per rolling
    day (#775): every reply is a real email on a shared account."""

    status_code = 429
    code = "staff_reply_limit"
    message = "You have reached today's limit of replies."


class ReplyDailyCapError(AppError):
    """All staff together send at most SUPPORT_REPLY_DAILY_CAP replies per rolling day (#818):
    every reply is a real email on the account the password reset codes share."""

    status_code = 429
    code = "support_reply_daily_cap"
    message = "Support has reached today's limit of replies. Try again later."


class InboundSignatureError(AppError):
    """A received-email delivery whose signature is missing, malformed, too old, too far ahead
    or not this body's (#878). One body for every cause: the answer never tells which."""

    status_code = 401
    code = "invalid_signature"
    message = "The signature does not match the body."


class InboundPayloadError(AppError):
    """A signed delivery that is not an event (#878)."""

    status_code = 400
    code = "invalid_payload"
    message = "The body is not an event."


class InboundUnavailableError(AppError):
    """The mail could not be looked at NOW (#878): its content could not be read from the
    provider, or everyone's read budget is spent or could not be counted. Nothing is stored; the
    provider delivers the event again."""

    status_code = 503
    code = "inbound_unavailable"
    message = "Try again later."
