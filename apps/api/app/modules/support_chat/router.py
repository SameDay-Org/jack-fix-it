import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse
from app.middleware import NoStoreRoute
from app.modules.auth.permissions import AdminUser, ProUser
from app.modules.staff.permissions import SupportStaff
from app.modules.support_chat.actions import SupportChatActionService
from app.modules.support_chat.inbox import SupportChatInboxService
from app.modules.support_chat.models import (
    MESSAGE_MAX_LENGTH,
    SUBJECT_MAX_LENGTH,
    SupportChatStatus,
)
from app.modules.support_chat.notify import SupportChatNotifier, get_support_chat_notifier
from app.modules.support_chat.schemas import (
    SupportChatAcceptOut,
    SupportChatAssigneeIn,
    SupportChatIn,
    SupportChatInboxItem,
    SupportChatInboxPage,
    SupportChatInboxSummary,
    SupportChatMessageIn,
    SupportChatMessageOut,
    SupportChatOut,
    SupportChatPage,
    SupportChatReadIn,
    SupportChatReadOut,
    SupportChatStaffMessageOut,
    SupportChatStaffThread,
    SupportChatThread,
)
from app.modules.support_chat.service import SupportChatConfig, SupportChatService
from app.rate_limit import RateLimiter, enforce_limit, get_rate_limiter

# A pro's own conversations with the team (#733, #734). No HTTP cache keeps a subject, a body
# or a count.
router = APIRouter(prefix="/support/chats", tags=["support"], route_class=NoStoreRoute)
# The team's inbox and every conversation's thread, in the panel (#735), and what the team
# does with a conversation (#736). No-store as well.
staff_router = APIRouter(prefix="/admin/support/chats", tags=["support"], route_class=NoStoreRoute)


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


Notifier = Annotated[SupportChatNotifier, Depends(get_support_chat_notifier)]


def get_support_chat_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    notifier: Notifier,
) -> SupportChatService:
    return SupportChatService(session, SupportChatConfig.from_settings(settings), notifier)


Chats = Annotated[SupportChatService, Depends(get_support_chat_service)]


def get_support_chat_inbox_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> SupportChatInboxService:
    return SupportChatInboxService(session, SupportChatConfig.from_settings(settings))


Inbox = Annotated[SupportChatInboxService, Depends(get_support_chat_inbox_service)]


def get_support_chat_action_service(
    session: Annotated[AsyncSession, Depends(get_session)], notifier: Notifier
) -> SupportChatActionService:
    return SupportChatActionService(session, notifier)


Actions = Annotated[SupportChatActionService, Depends(get_support_chat_action_service)]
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


async def limit_chat_messages(
    chat_id: uuid.UUID,
    user: ProUser,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """SUPPORT_CHAT_MESSAGE_RATE_LIMIT messages per user per chat per
    SUPPORT_CHAT_MESSAGE_RATE_WINDOW_SECONDS. It counts every attempt whose body was parsed, a
    refused one too (a body's 422, a 404, a 409): the limit bounds the attempts, not the
    messages. A body the JSON parser refuses (a 422 before the route runs) spends no slot, and
    another role is refused before anything is counted."""
    await enforce_limit(
        limiter,
        "support_chat_message",
        f"{user.id}:{chat_id}",
        limit=settings.support_chat_message_rate_limit,
        window_seconds=settings.support_chat_message_rate_window_seconds,
        timeout_seconds=settings.rate_limit_timeout_seconds,
    )


async def limit_staff_chat_messages(
    chat_id: uuid.UUID,
    user: SupportStaff,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """SUPPORT_CHAT_STAFF_MESSAGE_RATE_LIMIT messages per staff member per chat per
    SUPPORT_CHAT_STAFF_MESSAGE_RATE_WINDOW_SECONDS (#736). It counts every attempt whose body
    was parsed, a refused one too (a body's 422, a 403, a 404, a 409), as the pro's limit does.
    A body the JSON parser refuses spends no slot, and another role, or an agent without the
    permission (#724), is refused before anything is counted."""
    await enforce_limit(
        limiter,
        "support_chat_staff_message",
        f"{user.id}:{chat_id}",
        limit=settings.support_chat_staff_message_rate_limit,
        window_seconds=settings.support_chat_staff_message_rate_window_seconds,
        timeout_seconds=settings.rate_limit_timeout_seconds,
    )


_ACCESS: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
    status.HTTP_403_FORBIDDEN: _error("forbidden: only pros talk to the team here."),
}
# The answer of a message refused by its limit (the pro's, #734; the team's, #736).
_MESSAGE_LIMITED: dict[str, Any] = {
    **_error("rate_limited: too many messages in this conversation; retry later."),
    "headers": {
        "Retry-After": {
            "description": "Seconds until the current limit window ends.",
            "schema": {"type": "integer"},
        }
    },
}
# One chat: the same 404 for another pro's chat as for an unknown id.
_ONE_CHAT: dict[int | str, dict[str, Any]] = {
    **_ACCESS,
    status.HTTP_404_NOT_FOUND: _error("not_found: no conversation of the caller's with this id."),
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
    one can start once the team has closed the last. Once stored, the team's mailbox
    (BDC_ALERT_EMAIL) gets one email saying a pro waits: fixed words, never the subject."""
    return await chats.create(user, data)


@router.get(
    "/{chat_id}/messages",
    response_model=SupportChatThread,
    summary="Read one of my conversations with the team (live chat)",
    responses={
        **_ONE_CHAT,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: a bad cursor, after or limit, or cursor and after together."
        ),
    },
)
async def read_my_chat(
    chat_id: uuid.UUID,
    user: ProUser,
    chats: Chats,
    limit: Limit = None,
    cursor: Cursor = None,
    after: Cursor = None,
) -> SupportChatThread:
    """The conversation and its messages, newest first, each named `me` or `team`, with the
    caller's unread count. Readable in every status: a requested conversation has no messages
    yet. It never moves the read position (POST .../read does) and writes nothing. A read (a
    poll too) counts as having the conversation open: the team's new messages send the pro no push
    meanwhile (CHAT_PRESENCE_SECONDS).

    The poll: pass the last page's `newest_cursor` as `after` to get only the messages stored
    since, newest first; nothing new answers an empty `items`. A page holds at most `limit` of
    them, the oldest: with `more_after` true, ask again at once with its `newest_cursor`.
    `cursor` pages back (older messages) and `after` forward: both together are a 422."""
    return await chats.thread(user, chat_id, limit=limit, cursor=cursor, after=after)


@router.post(
    "/{chat_id}/messages",
    status_code=status.HTTP_201_CREATED,
    response_model=SupportChatMessageOut,
    summary="Write in one of my conversations with the team (live chat)",
    dependencies=[Depends(limit_chat_messages)],
    responses={
        **_ONE_CHAT,
        status.HTTP_409_CONFLICT: _error(
            "support_chat_not_accepted: the team has not accepted the conversation yet; "
            "support_chat_closed: the team closed it. Nothing was written."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            f"validation_error: a body empty, blank or longer than {MESSAGE_MAX_LENGTH} "
            "characters, or a field other than body."
        ),
        status.HTTP_429_TOO_MANY_REQUESTS: _MESSAGE_LIMITED,
    },
)
async def write_in_my_chat(
    chat_id: uuid.UUID, data: SupportChatMessageIn, user: ProUser, chats: Chats
) -> SupportChatMessageOut:
    """Stores the message, trimmed, while the conversation is open, and answers it as stored.
    Only the team reads it."""
    return await chats.send(user, chat_id, data)


@router.post(
    "/{chat_id}/read",
    response_model=SupportChatReadOut,
    summary="Mark one of my conversations read up to a message (live chat)",
    responses={
        **_ONE_CHAT,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "invalid_message: up_to is not a message of this conversation; validation_error: "
            "a bad body."
        ),
    },
)
async def mark_my_chat_read(
    chat_id: uuid.UUID, data: SupportChatReadIn, user: ProUser, chats: Chats
) -> SupportChatReadOut:
    """Moves the caller's read position to the message, only forward: an older one, or the
    same again, changes nothing. Allowed in every status. Counts as having the conversation open,
    as a read does: no push meanwhile."""
    return SupportChatReadOut(unread_count=await chats.mark_read(user, chat_id, data.up_to))


# --- The team's side (#735) -------------------------------------------------------------

_NEEDS = "permission_required: an agent without support_chat."
_STAFF_ACCESS: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
    status.HTTP_403_FORBIDDEN: _error(
        f"forbidden: only the team (agents and admins) works here. {_NEEDS}"
    ),
}
_ANY_CHAT: dict[int | str, dict[str, Any]] = {
    **_STAFF_ACCESS,
    status.HTTP_404_NOT_FOUND: _error("not_found: no conversation with this id."),
}


@staff_router.get(
    "",
    response_model=SupportChatInboxPage,
    summary="List one group of the live chat inbox (staff)",
    responses={
        **_STAFF_ACCESS,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: a missing or unknown group, a bad limit, or a bad cursor (one of "
            "another group included)."
        ),
    },
)
async def staff_list_chats(
    user: SupportStaff,
    inbox: Inbox,
    group: Annotated[
        SupportChatStatus,
        Query(description="requested: waiting to be accepted; open: being answered; closed."),
    ],
    limit: Limit = None,
    cursor: Cursor = None,
) -> SupportChatInboxPage:
    """One group of the conversations: requested oldest first (the queue to accept), open with
    the latest message first, closed with the latest closed first. Each names the pro, the
    assignee and the closer by first name alone, with the caller's own unread count (the pro's
    messages after the caller's read position). Everyone who works the chat sees every
    conversation."""
    return await inbox.inbox(user, group, limit=limit, cursor=cursor)


@staff_router.get(
    "/summary",
    response_model=SupportChatInboxSummary,
    summary="Count the live chat inbox (staff)",
    responses=_STAFF_ACCESS,
)
async def staff_chat_summary(user: SupportStaff, inbox: Inbox) -> SupportChatInboxSummary:
    """The conversations waiting to be accepted, and the caller's own open conversations with
    an unread message of the pro: the panel's badge and tab title."""
    return await inbox.summary(user)


@staff_router.get(
    "/{chat_id}/messages",
    response_model=SupportChatStaffThread,
    summary="Read a live chat conversation (staff)",
    responses={
        **_ANY_CHAT,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: a bad cursor, after or limit, or cursor and after together."
        ),
    },
)
async def staff_read_chat(
    chat_id: uuid.UUID,
    user: SupportStaff,
    inbox: Inbox,
    limit: Limit = None,
    cursor: Cursor = None,
    after: Cursor = None,
) -> SupportChatStaffThread:
    """The conversation, in any status, and its messages newest first: the pro's, or the
    staff's with the writer's first name. Paged and polled as the pro's thread (`cursor` back,
    `after` forward with `newest_cursor` and `more_after`). It never moves the read position
    (POST .../read does) and writes nothing."""
    return await inbox.thread(user, chat_id, limit=limit, cursor=cursor, after=after)


@staff_router.post(
    "/{chat_id}/read",
    response_model=SupportChatReadOut,
    summary="Mark a live chat conversation read up to a message (staff)",
    responses={
        **_ANY_CHAT,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "invalid_message: up_to is not a message of this conversation; validation_error: "
            "a bad body."
        ),
    },
)
async def staff_mark_chat_read(
    chat_id: uuid.UUID, data: SupportChatReadIn, user: SupportStaff, inbox: Inbox
) -> SupportChatReadOut:
    """Moves the caller's own read position to the message, only forward: an older one, or the
    same again, changes nothing, and another staff member's position never moves. Allowed in
    every status."""
    return SupportChatReadOut(unread_count=await inbox.mark_read(user, chat_id, data.up_to))


# --- The team's actions (#736) ------------------------------------------------------------

_ADMIN_ACCESS: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
    status.HTTP_403_FORBIDDEN: _error("forbidden: only an admin hands a conversation over."),
    status.HTTP_404_NOT_FOUND: _error("not_found: no conversation with this id."),
}
_BODY_422 = _error(
    f"validation_error: a body empty, blank or longer than {MESSAGE_MAX_LENGTH} characters, "
    "or a field other than body."
)


@staff_router.post(
    "/{chat_id}/accept",
    response_model=SupportChatAcceptOut,
    summary="Accept a live chat conversation with the first message (staff)",
    responses={
        **_ANY_CHAT,
        status.HTTP_409_CONFLICT: _error(
            "support_chat_already_accepted: someone on the team accepted it first; "
            "support_chat_closed: it is closed. Nothing was written."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _BODY_422,
    },
)
async def staff_accept_chat(
    chat_id: uuid.UUID, data: SupportChatMessageIn, user: SupportStaff, actions: Actions
) -> SupportChatAcceptOut:
    """Takes a waiting conversation: it becomes open and assigned to the caller, with the
    caller's first message (required). The first accept wins. Audited. The pro gets a push
    unless they have the conversation open."""
    return await actions.accept(user, chat_id, data)


@staff_router.post(
    "/{chat_id}/messages",
    status_code=status.HTTP_201_CREATED,
    response_model=SupportChatStaffMessageOut,
    summary="Write in a live chat conversation assigned to me (staff)",
    dependencies=[Depends(limit_staff_chat_messages)],
    responses={
        **_ANY_CHAT,
        status.HTTP_403_FORBIDDEN: _error(
            "forbidden: only the team works here; support_chat_not_assignee: the conversation "
            "is assigned to someone else (an admin who is not the assignee reads only). "
            f"{_NEEDS}"
        ),
        status.HTTP_409_CONFLICT: _error(
            "support_chat_not_accepted: nobody accepted it yet; support_chat_closed: it is "
            "closed. Nothing was written."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _BODY_422,
        status.HTTP_429_TOO_MANY_REQUESTS: _MESSAGE_LIMITED,
    },
)
async def staff_write_in_chat(
    chat_id: uuid.UUID, data: SupportChatMessageIn, user: SupportStaff, actions: Actions
) -> SupportChatStaffMessageOut:
    """Stores the assignee's message, trimmed, while the conversation is open, and answers it
    as stored. Audited (the message's id only). The pro gets a push unless they have the
    conversation open or got one for it within CHAT_PUSH_COOLDOWN_SECONDS."""
    return await actions.send(user, chat_id, data)


@staff_router.post(
    "/{chat_id}/close",
    response_model=SupportChatInboxItem,
    summary="Close a live chat conversation (staff)",
    responses={
        **_ANY_CHAT,
        status.HTTP_403_FORBIDDEN: _error(
            "forbidden: only the team works here; support_chat_not_assignee: an agent who is "
            f"not the assignee. {_NEEDS}"
        ),
        status.HTTP_409_CONFLICT: _error(
            "support_chat_not_accepted: accept it first, so the pro always gets an answer. "
            "Nothing was written."
        ),
    },
)
async def staff_close_chat(
    chat_id: uuid.UUID, user: SupportStaff, actions: Actions
) -> SupportChatInboxItem:
    """Closes an open conversation, by its assignee or an admin, recording who and when:
    read-only for good. Closing a closed one answers it as it is and writes nothing. Audited."""
    return await actions.close(user, chat_id)


@staff_router.patch(
    "/{chat_id}/assignee",
    response_model=SupportChatInboxItem,
    summary="Hand a live chat conversation to another staff member (admin)",
    responses={
        **_ADMIN_ACCESS,
        status.HTTP_409_CONFLICT: _error(
            "support_chat_not_accepted: nobody accepted it yet; support_chat_closed: it is "
            "closed. Nothing was written."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "invalid_assignee: not an active agent or admin; assignee_lacks_permission: an "
            "agent without support_chat; validation_error: a bad body."
        ),
    },
)
async def staff_reassign_chat(
    chat_id: uuid.UUID, data: SupportChatAssigneeIn, user: AdminUser, actions: Actions
) -> SupportChatInboxItem:
    """Gives an open conversation to another active agent or admin: only they write in it
    from now on. To the current assignee it answers as it is and writes nothing. Audited
    (the assignee before and after)."""
    return await actions.reassign(user, chat_id, data.agent_id)
