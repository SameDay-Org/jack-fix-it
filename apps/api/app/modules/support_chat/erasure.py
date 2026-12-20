"""The support chat's part of an account deletion (#97, #732): the rows stay (staff's record of
the conversation: ids, statuses, timestamps, the assignee, the read markers), but what the pro
typed goes. The subject of each of their chats and the body of each message they sent are
replaced; the team's messages stay as written. A chat still requested or open is closed with
no closer: nobody is left to answer it, and the inbox must not keep it waiting.

Idempotent: the worker's second pass runs it again, and so erases a chat or a message that
landed after the deletion's commit. Ids and counts only leave this module, never a text.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.support_chat.models import (
    ACTIVE_STATUSES,
    SupportChat,
    SupportChatMessage,
    SupportChatStatus,
)
from app.modules.users.types import ERASED_TEXT


@dataclass(frozen=True)
class SupportChatErasure:
    chats: int  # chats whose subject was replaced
    messages: int  # messages of the pro whose body was replaced
    closed: int  # chats still active, closed


async def erase_support_chats(session: AsyncSession, user_id: uuid.UUID) -> SupportChatErasure:
    """Replaces the subject of every chat of the user and the body of every message they sent
    as a pro, and closes their chats still active; how many of each."""
    # In this order. The first statement locks every chat of the user until the commit: a send
    # holding a chat's lock commits before it, so the second statement reads its message, and a
    # send that waits finds the chat closed.
    chats = await session.execute(
        update(SupportChat)
        .where(SupportChat.pro_user_id == user_id)
        .values(subject=ERASED_TEXT, updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    # The team's messages (from_staff) stay, whoever's account sent them.
    messages = await session.execute(
        update(SupportChatMessage)
        .where(SupportChatMessage.sender_id == user_id, SupportChatMessage.from_staff.is_(False))
        .values(body=ERASED_TEXT, updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    # Only a chat still active: a closed one keeps when it closed and who closed it.
    closed = await session.execute(
        update(SupportChat)
        .where(SupportChat.pro_user_id == user_id, SupportChat.status.in_(ACTIVE_STATUSES))
        .values(
            status=SupportChatStatus.CLOSED,
            closed_at=func.now(),
            closed_by_id=None,
            updated_at=func.now(),
        )
        .execution_options(synchronize_session=False)
    )
    return SupportChatErasure(
        chats=int(chats.rowcount),  # type: ignore[attr-defined]  # CursorResult of a write
        messages=int(messages.rowcount),  # type: ignore[attr-defined]  # CursorResult of a write
        closed=int(closed.rowcount),  # type: ignore[attr-defined]  # CursorResult of a write
    )
