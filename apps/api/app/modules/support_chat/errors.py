from app.errors import AppError, ConflictError


class SupportChatActiveError(ConflictError):
    """The pro already has a chat requested or open (one at a time). About the caller's own
    chats only, so it tells nothing about anyone else."""

    code = "support_chat_active"
    message = "You already have a conversation with the team in progress."


class SupportChatNotAcceptedError(ConflictError):
    """A message in the caller's chat while it is still requested: nobody writes before the
    team accepts it (#734)."""

    code = "support_chat_not_accepted"
    message = "The team has not accepted this conversation yet."


class SupportChatClosedError(ConflictError):
    """A message in the caller's chat once the team closed it: read-only for good (#734)."""

    code = "support_chat_closed"
    message = "This conversation is closed."


class InvalidSupportChatMessageError(AppError):
    """A read position on a message that is not in this chat (#734)."""

    status_code = 422
    code = "invalid_message"
    message = "The message is not in this conversation."


class InvalidSupportChatInputError(AppError):
    """What the schema cannot check alone: a bad cursor or position, a cursor and a position
    together, or text the database counts as blank. The same body as any other validation
    error."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."
