from app.errors import AppError, ConflictError


class SupportChatActiveError(ConflictError):
    """The pro already has a chat requested or open (one at a time). About the caller's own
    chats only, so it tells nothing about anyone else."""

    code = "support_chat_active"
    message = "You already have a conversation with the team in progress."


class InvalidSupportChatInputError(AppError):
    """What the schema cannot check alone: a bad cursor, or a subject the database counts as
    blank. The same body as any other validation error."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."
