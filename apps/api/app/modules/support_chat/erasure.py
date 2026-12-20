"""The support chat's part of an account deletion (#97, #732): the rows stay (staff's record of
the conversation: ids, statuses, timestamps, the assignee, the read markers), but the text of
the pro's chats goes, the team's side too. An answer repeats the pro's name, phone or payout
details, this chat is not redacted, and the privacy policy keeps no support conversation after
a deletion (privacy-v2 7.2 and 7.3; ops.erasure does the same to the BDC's notes on a deleted
customer's requests). So the subject of each of their chats and the body of every message in
them are replaced, whoever wrote it, and so is anything they sent as a pro elsewhere. A chat
still requested or open is closed with no closer: nobody is left to answer it, and the inbox
must not keep it waiting.

Idempotent: the worker's second pass runs it again, and so erases a chat or a message that
landed after the deletion's commit. Ids and counts only leave this module, never a text.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import and_, func, or_, select, update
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
    messages: int  # messages whose body was replaced: every one in the pro's chats
    closed: int  # chats still active, closed


async def erase_support_chats(session: AsyncSession, user_id: uuid.UUID) -> SupportChatErasure:
    """Replaces the subject of every chat of the user and the body of every message in those
    chats (the team's too) and of any message they sent as a pro, and closes their chats still
    active; how many of each."""
    # In this order. The first statement locks every chat of the user until the commit: a send
    # holding a chat's lock commits before it, so the second statement reads its message, and a
    # send that waits finds the chat closed.
    chats = await session.execute(
        update(SupportChat)
        .where(SupportChat.pro_user_id == user_id)
        .values(subject=ERASED_TEXT, updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    # Every body in the user's chats, whoever sent it and whatever from_staff says (nothing
    # ties that flag to the sender); and what the user sent as a pro anywhere. A message they
    # sent for the team in another pro's chat is that pro's conversation: it stays.
    own = select(SupportChat.id).where(SupportChat.pro_user_id == user_id)
    messages = await session.execute(
        update(SupportChatMessage)
        .where(
            or_(
                SupportChatMessage.chat_id.in_(own),
                and_(
                    SupportChatMessage.sender_id == user_id,
                    SupportChatMessage.from_staff.is_(False),
                ),
            )
        )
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
