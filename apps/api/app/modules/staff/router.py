import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse
from app.integrations.email import EmailSender, get_email_sender
from app.middleware import NoStoreRoute
from app.modules.auth.errors import PasswordLengthErrorResponse
from app.modules.auth.permissions import AdminUser, PanelUser
from app.modules.staff.schemas import (
    AgentCreatedOut,
    AgentIn,
    AgentReactivateIn,
    AgentStatusChangeIn,
    InviteAcceptIn,
    InviteResentOut,
    PermissionSetIn,
    StaffMeOut,
    TeamListOut,
    TeamMemberOut,
    TemporaryAgentIn,
    TemporaryPasswordIn,
)
from app.modules.staff.service import StaffConfig, StaffInviteService
from app.modules.staff.types import Permission
from app.web_service import limit_per_caller_ip

# The admin manages the team's accounts in the panel (#721).
router = APIRouter(prefix="/admin/agents", tags=["staff"], route_class=NoStoreRoute)
# Who is asking and what they may do (#723): any active staff member.
me_router = APIRouter(prefix="/admin/me", tags=["staff"], route_class=NoStoreRoute)
# The invited agent has no password yet: the emailed token is the credential.
public_router = APIRouter(prefix="/staff-invites", tags=["staff"], route_class=NoStoreRoute)


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


def get_staff_invite_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> StaffInviteService:
    return StaffInviteService(session, StaffConfig.from_settings(settings))


Invites = Annotated[StaffInviteService, Depends(get_staff_invite_service)]
Sender = Annotated[EmailSender, Depends(get_email_sender)]

_ADMIN_ACCESS: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
    status.HTTP_403_FORBIDDEN: _error(
        "forbidden: only admins. password_change_required: the caller's own password is a "
        "temporary one (#856)."
    ),
}


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=AgentCreatedOut,
    summary="Invite a BDC agent",
    responses={
        **_ADMIN_ACCESS,
        status.HTTP_409_CONFLICT: _error("email_already_registered: the email has an account."),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: a name or email that is invalid, an unknown locale, or any "
            "other field (the role cannot be chosen)."
        ),
        status.HTTP_503_SERVICE_UNAVAILABLE: _error(
            "invites_unavailable: PANEL_INVITE_URL is not set; nothing was created."
        ),
    },
)
async def invite_agent(
    data: AgentIn, admin: AdminUser, invites: Invites, sender: Sender
) -> AgentCreatedOut:
    """Creates the agent's account with no usable password and emails a one-time link to
    choose it, valid STAFF_INVITE_TTL_SECONDS. `invite_email_sent` is false when the email
    provider failed: the account stands, and the invite can be sent again."""
    return await invites.create(admin, data, sender)


@router.post(
    "/temporary",
    status_code=status.HTTP_201_CREATED,
    response_model=AgentCreatedOut,
    summary="Create a BDC agent with a temporary password",
    responses={
        **_ADMIN_ACCESS,
        status.HTTP_409_CONFLICT: _error("email_already_registered: the email has an account."),
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "model": PasswordLengthErrorResponse,
            "description": (
                "validation_error: a name or email that is invalid, an unknown locale, a "
                "password shorter than PASSWORD_MIN_LENGTH or longer than 128 characters, or "
                "any other field (the role cannot be chosen). For the password's length alone "
                "the error also says the limit: `min_length` or `max_length`."
            ),
        },
    },
)
async def create_agent_with_temporary_password(
    data: TemporaryAgentIn, admin: AdminUser, invites: Invites
) -> AgentCreatedOut:
    """Creates the agent's account with the password the admin typed (#856). Nothing is
    emailed and PANEL_INVITE_URL is not needed: the admin hands the password over. It signs
    the agent in for 7 days, and at that first sign-in `password_change_required` is true:
    the agent can only choose their own password (POST /v1/auth/password/change). The answer
    is the invite's, with `invite` null and `invite_email_sent` false; it never carries the
    password. Audited (`staff.create_with_temporary_password`)."""
    return await invites.create_with_temporary_password(admin, data)


@router.put(
    "/{user_id}/temporary-password",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Set a new temporary password for an agent",
    responses={
        status.HTTP_204_NO_CONTENT: {
            "description": "The temporary password is set; every session of the agent ended."
        },
        **_ADMIN_ACCESS,
        status.HTTP_404_NOT_FOUND: _error(
            "not_found: no agent with this id (an admin, the caller included, is not one)."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "model": PasswordLengthErrorResponse,
            "description": (
                "validation_error: a password shorter than PASSWORD_MIN_LENGTH or longer than "
                "128 characters, or any other field. For the password's length alone the error "
                "also says the limit: `min_length` or `max_length`."
            ),
        },
    },
)
async def set_agent_temporary_password(
    user_id: uuid.UUID, data: TemporaryPasswordIn, admin: AdminUser, invites: Invites
) -> None:
    """Replaces the agent's password with the one the admin typed (#856), valid 7 days. Every
    session of the agent ends at once (access and refresh tokens), and at their next sign-in
    they can only choose their own password. An invite the agent never accepted is removed:
    its link stops working and it cannot be sent again (409 invite_not_pending). A suspended
    agent gets the password and stays suspended, and the reactivation then takes another one.
    Audited (`staff.set_temporary_password`)."""
    await invites.set_temporary_password(admin, user_id, data.temporary_password)


@router.post(
    "/{user_id}/invite",
    response_model=InviteResentOut,
    summary="Send an agent's invite again",
    responses={
        **_ADMIN_ACCESS,
        status.HTTP_404_NOT_FOUND: _error("not_found: no agent with this id."),
        status.HTTP_409_CONFLICT: _error(
            "agent_inactive: the account is suspended. invite_not_pending: the invite was "
            "accepted, or the agent has none."
        ),
        status.HTTP_429_TOO_MANY_REQUESTS: _error(
            "rate_limited: STAFF_INVITE_DAILY_LIMIT invites in 24 hours for this agent."
        ),
        status.HTTP_503_SERVICE_UNAVAILABLE: _error("invites_unavailable: PANEL_INVITE_URL unset."),
    },
)
async def resend_invite(
    user_id: uuid.UUID, admin: AdminUser, invites: Invites, sender: Sender
) -> InviteResentOut:
    """Replaces the agent's pending or expired invite with a new one: the old link stops
    working, and the new one is emailed."""
    return await invites.resend(admin, user_id, sender)


_STATUS_RESPONSES: dict[int | str, dict[str, Any]] = {
    **_ADMIN_ACCESS,
    status.HTTP_404_NOT_FOUND: _error("not_found: no agent with this id (an admin is not one)."),
    status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
        "validation_error: a reason that is empty or longer than 500 characters, or any other "
        "field."
    ),
}


@router.post(
    "/{user_id}/deactivate",
    response_model=TeamMemberOut,
    summary="Deactivate an agent",
    responses={
        **_STATUS_RESPONSES,
        status.HTTP_409_CONFLICT: _error("agent_already_inactive: the account is suspended."),
    },
)
async def deactivate_agent(
    user_id: uuid.UUID, admin: AdminUser, invites: Invites, data: AgentStatusChangeIn | None = None
) -> TeamMemberOut:
    """Suspends the agent: every session of theirs ends at once (access and refresh tokens),
    they cannot sign in, and an open invite link stops working. Audited with the optional
    reason. The agent can be activated again, with a new temporary password."""
    return await invites.deactivate(admin, user_id, data.reason if data else None)


@router.post(
    "/{user_id}/reactivate",
    response_model=TeamMemberOut,
    summary="Reactivate an agent with a new temporary password",
    responses={
        **_STATUS_RESPONSES,
        status.HTTP_409_CONFLICT: _error("agent_already_active: the account is active."),
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "model": PasswordLengthErrorResponse,
            "description": (
                "validation_error: no body or no temporary password, a password shorter than "
                "PASSWORD_MIN_LENGTH or longer than 128 characters, a reason that is empty or "
                "longer than 500 characters, or any other field. For the password's length alone "
                "the error also says the limit: `min_length` or `max_length`. same_password: it "
                "is the password the account already has."
            ),
        },
    },
)
async def reactivate_agent(
    user_id: uuid.UUID, data: AgentReactivateIn, admin: AdminUser, invites: Invites
) -> TeamMemberOut:
    """Makes a suspended agent active again with the temporary password the admin typed (#885),
    valid 7 days: the agent signs in with it and can only choose their own. The password the
    account had stops working, and typed here again it is refused. No session is restored, and
    an invite the agent never accepted is removed, as when a new temporary password is set (PUT
    /v1/admin/agents/{id}/temporary-password). An active agent is a 409 and keeps the password
    they have. Audited (`staff.reactivate`) with the optional reason."""
    return await invites.reactivate(admin, user_id, data)


@router.put(
    "/{user_id}/permissions/{permission}",
    response_model=TeamMemberOut,
    summary="Turn one of an agent's permissions on or off",
    responses={
        **_ADMIN_ACCESS,
        status.HTTP_404_NOT_FOUND: _error(
            "not_found: no agent with this id (an admin is not one)."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: a permission that does not exist, a body without `granted`, or "
            "any other field."
        ),
    },
)
async def set_agent_permission(
    user_id: uuid.UUID,
    permission: Permission,
    data: PermissionSetIn,
    admin: AdminUser,
    invites: Invites,
) -> TeamMemberOut:
    """Sets the permission to `granted` for this agent, audited (`staff.set_permission`, with
    the agent's sorted permission set before and after). Asking for the state the agent is
    already in changes nothing and writes nothing. The new state is in force on the agent's
    next request: permissions are read from the database every time."""
    return await invites.set_permission(admin, user_id, permission, data.granted)


@router.get(
    "",
    response_model=TeamListOut,
    summary="The team: agents and admins, with each invite's and password's state",
    responses=_ADMIN_ACCESS,
)
async def list_staff(admin: AdminUser, invites: Invites) -> TeamListOut:
    """Every agent and admin, any status, oldest first (at most 500). `password_state` says
    whether the account's password is a temporary one an admin typed, and whether that one
    has expired (#856)."""
    return await invites.team()


@me_router.get(
    "",
    response_model=StaffMeOut,
    summary="My role and permissions",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
        status.HTTP_403_FORBIDDEN: _error(
            "forbidden: only staff. password_change_required: the caller's password is a "
            "temporary one (#856): GET /v1/auth/me says so, this route does not answer."
        ),
    },
)
async def staff_me(user: PanelUser, invites: Invites) -> StaffMeOut:
    """The caller's id, role (`agent` or `admin`) and permissions, sorted by name: every
    permission for an admin, the stored ones for an agent. The panel shows its menus by it;
    the server checks the permission again on every route."""
    return await invites.me(user)


@public_router.post(
    "/accept",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Choose a password with an invite link",
    dependencies=[Depends(limit_per_caller_ip("staff_invite_accept"))],
    responses={
        status.HTTP_204_NO_CONTENT: {"description": "The password is set; all sessions ended."},
        status.HTTP_400_BAD_REQUEST: _error(
            "invalid_invite: unknown, expired, already used or replaced link, or the account is "
            "no longer an active agent."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: a token that is not 43 URL-safe characters, or the password length."
        ),
        status.HTTP_429_TOO_MANY_REQUESTS: _error("rate_limited: too many attempts."),
    },
)
async def accept_invite(data: InviteAcceptIn, invites: Invites) -> None:
    """Sets the password with the emailed token. No bearer token is needed. The agent then
    signs in to the panel as any staff member."""
    await invites.accept(data.token, data.new_password)
