from app.errors import AppError, ConflictError, ForbiddenError


class SupportChatActiveError(ConflictError):
    """The pro already has a chat requested or open (one at a time). About the caller's own
    chats only, so it tells nothing about anyone else."""

    code = "support_chat_active"
    message = "You already have a conversation with the team in progress."


class SupportChatNotAcceptedError(ConflictError):
    """A message in the caller's chat while it is still requested: nobody writes before the
    team accepts it (#734). For the team (#736): a message, a close or a reassign before the
    accept, which takes the first message so the pro always gets an answer."""

    code = "support_chat_not_accepted"
    message = "The team has not accepted this conversation yet."


class SupportChatClosedError(ConflictError):
    """A message in the caller's chat once the team closed it: read-only for good (#734). For
    the team (#736): an accept, a message or a reassign of a closed conversation."""

    code = "support_chat_closed"
    message = "This conversation is closed."


class SupportChatAlreadyAcceptedError(ConflictError):
    """An accept of a conversation someone on the team already accepted (#736): the first
    accept wins, under the conversation's row lock. Nothing was written."""

    code = "support_chat_already_accepted"
    message = "Someone on the team already accepted this conversation."


class SupportChatNotAssigneeError(ForbiddenError):
    """A message, or a close by an agent, in a conversation assigned to someone else (#736):
    only its assignee writes in it, and an admin who is not the assignee reads it only (an
    admin may close it or hand it over)."""

    code = "support_chat_not_assignee"
    message = "This conversation is assigned to someone else on the team."


class InvalidSupportChatAssigneeError(AppError):
    """A reassign to someone who is not an active agent or admin as last committed (#736):
    unknown, another role, suspended or deleted."""

    status_code = 422
    code = "invalid_assignee"
    message = "The conversation can only go to an active agent or admin."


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
