import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse
from app.integrations.email import EmailSender, get_email_sender
from app.middleware import NoStoreRoute
from app.modules.auth.permissions import AdminUser, PanelUser
from app.modules.staff.schemas import (
    AgentCreatedOut,
    AgentIn,
    AgentStatusChangeIn,
    InviteAcceptIn,
    InviteResentOut,
    PermissionSetIn,
    StaffMeOut,
    TeamListOut,
    TeamMemberOut,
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
    status.HTTP_403_FORBIDDEN: _error("forbidden: only admins."),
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
    reason. The agent can be activated again."""
    return await invites.deactivate(admin, user_id, data.reason if data else None)


@router.post(
    "/{user_id}/reactivate",
    response_model=TeamMemberOut,
    summary="Reactivate an agent",
    responses={
        **_STATUS_RESPONSES,
        status.HTTP_409_CONFLICT: _error("agent_already_active: the account is active."),
    },
)
async def reactivate_agent(
    user_id: uuid.UUID, admin: AdminUser, invites: Invites, data: AgentStatusChangeIn | None = None
) -> TeamMemberOut:
    """Makes a suspended agent active again, audited with the optional reason. No session is
    restored: the agent signs in again. An agent who never accepted an invite needs a new one
    (POST /v1/admin/agents/{id}/invite)."""
    return await invites.reactivate(admin, user_id, data.reason if data else None)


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
    summary="The team: agents and admins, with each invite's state",
    responses=_ADMIN_ACCESS,
)
async def list_staff(admin: AdminUser, invites: Invites) -> TeamListOut:
    """Every agent and admin, any status, oldest first (at most 500)."""
    return await invites.team()


@me_router.get(
    "",
    response_model=StaffMeOut,
    summary="My role and permissions",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
        status.HTTP_403_FORBIDDEN: _error("forbidden: only staff."),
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
