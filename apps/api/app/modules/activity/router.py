import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse
from app.middleware import NoStoreRoute
from app.modules.activity.kinds import ActivityKind
from app.modules.activity.schemas import ActivityPage, ActivitySummaryOut, AuditSearchPage
from app.modules.activity.service import ActivityConfig, ActivityService, Days, Paging
from app.modules.audit.types import AuditAction, AuditEntityType
from app.modules.auth.permissions import AdminUser

# What one member of the team did, for the admins (#727): under the team's own routes.
staff_router = APIRouter(prefix="/admin/agents", tags=["staff"], route_class=NoStoreRoute)
# The search of the whole audit log, for the admins (#727).
audit_router = APIRouter(prefix="/admin/audit", tags=["audit"], route_class=NoStoreRoute)


type _Responses = dict[int | str, dict[str, Any]]


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


def get_activity_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ActivityService:
    return ActivityService(session, ActivityConfig.from_settings(settings))


def get_days(
    first: Annotated[
        date | None,
        Query(
            alias="from",
            description="The first day, YYYY-MM-DD, in BUSINESS_TIME_ZONE (default: no limit).",
        ),
    ] = None,
    last: Annotated[
        date | None,
        Query(
            alias="to",
            description="The last day, YYYY-MM-DD, inclusive, in BUSINESS_TIME_ZONE (default: no "
            "limit).",
        ),
    ] = None,
) -> Days:
    return Days(first, last)


def get_paging(
    limit: Annotated[int | None, Query(gt=0, description="Page size; capped.")] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> Paging:
    return Paging(limit, cursor)


Service = Annotated[ActivityService, Depends(get_activity_service)]
InDays = Annotated[Days, Depends(get_days)]
InPages = Annotated[Paging, Depends(get_paging)]
ChatMessages = Annotated[
    bool,
    Query(
        description="Also the live support chat's messages (`support_chat.message_sent`), one row "
        "each: left out by default."
    ),
]

_ADMIN_ACCESS: _Responses = {
    status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
    status.HTTP_403_FORBIDDEN: _error(
        "forbidden: only admins. password_change_required: the caller's own password is a "
        "temporary one (#856)."
    ),
}
_NOT_STAFF: _Responses = {
    status.HTTP_404_NOT_FOUND: _error("not_found: no agent or admin has this id."),
}
_INVALID_RANGE = "invalid_range: `from` after `to`."
_INVALID_LIST: _Responses = {
    status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
        f"validation_error: a filter, limit or cursor that is not valid. {_INVALID_RANGE}"
    ),
}


@staff_router.get(
    "/{user_id}/activity",
    response_model=ActivityPage,
    summary="What one staff member did",
    responses={**_ADMIN_ACCESS, **_NOT_STAFF, **_INVALID_LIST},
)
async def staff_activity(
    admin: AdminUser,
    user_id: uuid.UUID,
    activity: Service,
    days: InDays,
    paging: InPages,
    kind: Annotated[ActivityKind | None, Query(description="Default: every row.")] = None,
    include_chat_messages: ChatMessages = False,
) -> ActivityPage:
    """The audit log's rows this agent or admin wrote, newest first, whatever their status now: a
    deactivated agent's stay. `kind` keeps one kind of work; a row in none of the six is listed
    only without it. What was done TO a staff member (an invite, a deactivation) is the acting
    admin's row: find it in GET /v1/admin/audit with `entity_type=user` and their id. This read
    is not audited."""
    return await activity.of_staff(
        admin,
        user_id,
        kind=kind,
        days=days,
        include_chat_messages=include_chat_messages,
        paging=paging,
    )


@staff_router.get(
    "/{user_id}/summary",
    response_model=ActivitySummaryOut,
    summary="What one staff member did, in numbers",
    responses={
        **_ADMIN_ACCESS,
        **_NOT_STAFF,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            f"validation_error: a date that is not YYYY-MM-DD. {_INVALID_RANGE}"
        ),
    },
)
async def staff_summary(
    admin: AdminUser, user_id: uuid.UUID, activity: Service, days: InDays
) -> ActivitySummaryOut:
    """How many rows of each kind they wrote on those days (all of them by default), each count
    being what GET /v1/admin/agents/{user_id}/activity lists for that kind, and the money of the
    disputes they resolved on those days. This read is not audited."""
    return await activity.summary(admin, user_id, days)


@audit_router.get(
    "",
    response_model=AuditSearchPage,
    summary="Search the audit log",
    responses={**_ADMIN_ACCESS, **_INVALID_LIST},
)
async def search_audit_log(
    admin: AdminUser,
    activity: Service,
    days: InDays,
    paging: InPages,
    action: Annotated[
        AuditAction | None,
        Query(description="One action; `support_chat.message_sent` lists the chat's messages."),
    ] = None,
    actor_id: Annotated[uuid.UUID | None, Query(description="Who did it.")] = None,
    entity_type: Annotated[AuditEntityType | None, Query(description="What it was about.")] = None,
    entity_id: Annotated[uuid.UUID | None, Query(description="Which one it was about.")] = None,
    include_chat_messages: ChatMessages = False,
) -> AuditSearchPage:
    """Everyone's rows, newest first: the staff's, and those a customer or a pro wrote (a job
    cancelled, an account deleted, a password changed). The filters add up. This read is not
    audited."""
    return await activity.search(
        admin,
        action=action,
        actor_id=actor_id,
        entity_type=entity_type,
        entity_id=entity_id,
        days=days,
        include_chat_messages=include_chat_messages,
        paging=paging,
    )
