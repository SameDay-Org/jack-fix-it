from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse
from app.middleware import NoStoreRoute
from app.modules.auth.permissions import ProUser
from app.modules.support_chat.models import SUBJECT_MAX_LENGTH
from app.modules.support_chat.schemas import SupportChatIn, SupportChatOut, SupportChatPage
from app.modules.support_chat.service import SupportChatConfig, SupportChatService
from app.rate_limit import RateLimiter, enforce_limit, get_rate_limiter

# A pro's own conversations with the team (#733). No HTTP cache keeps a subject or a count.
router = APIRouter(prefix="/support/chats", tags=["support"], route_class=NoStoreRoute)


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


def get_support_chat_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> SupportChatService:
    return SupportChatService(session, SupportChatConfig.from_settings(settings))


Chats = Annotated[SupportChatService, Depends(get_support_chat_service)]
Limit = Annotated[int | None, Query(gt=0, description="Page size; capped.")]
Cursor = Annotated[str | None, Query(max_length=200)]


async def limit_chat_creates(
    user: ProUser,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """SUPPORT_CHAT_CREATE_LIMIT creates per pro per SUPPORT_CHAT_CREATE_WINDOW_SECONDS. It
    counts every create attempt whose body was parsed, a refused one too (a subject's 422,
    the 409): the limit bounds the attempts, not the chats. A body the JSON parser refuses
    (a 422 before the route runs) spends no slot, and another role is refused before
    anything is counted."""
    await enforce_limit(
        limiter,
        "support_chat_create",
        str(user.id),
        limit=settings.support_chat_create_limit,
        window_seconds=settings.support_chat_create_window_seconds,
        timeout_seconds=settings.rate_limit_timeout_seconds,
    )


_ACCESS: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
    status.HTTP_403_FORBIDDEN: _error("forbidden: only pros talk to the team here."),
}


@router.get(
    "",
    response_model=SupportChatPage,
    summary="List my conversations with the team (live chat)",
    responses={
        **_ACCESS,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error("validation_error: a bad cursor or limit."),
    },
)
async def list_my_chats(
    user: ProUser, chats: Chats, limit: Limit = None, cursor: Cursor = None
) -> SupportChatPage:
    """The caller's own conversations, open and closed, newest first, each with its unread
    count; `unread_total` counts every conversation of theirs, whatever the page. Never
    anyone else's."""
    return await chats.mine(user, limit=limit, cursor=cursor)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=SupportChatOut,
    summary="Start a conversation with the team (live chat)",
    dependencies=[Depends(limit_chat_creates)],
    responses={
        **_ACCESS,
        status.HTTP_409_CONFLICT: _error(
            "support_chat_active: the caller already has a conversation requested or open; "
            "nothing was written."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            f"validation_error: a subject empty, blank or longer than {SUBJECT_MAX_LENGTH} "
            "characters, or a field other than subject."
        ),
        status.HTTP_429_TOO_MANY_REQUESTS: {
            **_error("rate_limited: too many attempts; retry later."),
            "headers": {
                "Retry-After": {
                    "description": "Seconds until the current limit window ends.",
                    "schema": {"type": "integer"},
                }
            },
        },
    },
)
async def start_chat(data: SupportChatIn, user: ProUser, chats: Chats) -> SupportChatOut:
    """Opens a conversation named by `subject`. It starts `requested`: the pro waits until
    someone on the team accepts it, and writes only then. One conversation at a time: a new
    one can start once the team has closed the last."""
    return await chats.create(user, data)
