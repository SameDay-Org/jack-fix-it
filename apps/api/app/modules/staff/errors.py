from app.errors import AppError, BadRequestError, ConflictError, ForbiddenError


class PermissionRequiredError(ForbiddenError):
    """An agent who does not hold a permission the panel route asks for (#724). The body
    does not say which one."""

    code = "permission_required"
    message = "You do not have the permission this needs."


class AssigneeLacksPermissionError(AppError):
    """Work given to an agent who does not hold the permission it takes (#909): the routes would
    refuse them, so nobody would do it. A support chat (support_chat) and a follow-up
    (manage_requests) answer the same."""

    status_code = 422
    code = "assignee_lacks_permission"
    message = "That agent does not have the permission this needs."


class InvalidInviteError(BadRequestError):
    """One body for every problem with an invite link: unknown, expired, already used, replaced
    by a re-send, or the account is no longer an active agent. It never tells which."""

    code = "invalid_invite"
    message = "This invite link is invalid or has expired."


class InvitesUnavailableError(AppError):
    """PANEL_INVITE_URL is not set: no link can be made, so nothing is written."""

    status_code = 503
    code = "invites_unavailable"
    message = "Invites are unavailable right now."


class InviteNotPendingError(ConflictError):
    """The agent's latest invite was accepted, or they have none: the CLI made the account, or
    an admin gave it a temporary password (#856, #885)."""

    code = "invite_not_pending"
    message = "This agent has no pending invite to send again."


class AgentInactiveError(ConflictError):
    """A re-send for an agent whose account is suspended."""

    code = "agent_inactive"
    message = "This agent's account is not active."


class AgentAlreadyInactiveError(ConflictError):
    """A deactivation of an agent whose account is already suspended."""

    code = "agent_already_inactive"
    message = "This agent's account is already deactivated."


class AgentAlreadyActiveError(ConflictError):
    """A reactivation of an agent whose account is active."""

    code = "agent_already_active"
    message = "This agent's account is already active."
