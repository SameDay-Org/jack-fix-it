import uuid
from datetime import datetime

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.support_chat.models import SupportChat, SupportChatMessage, SupportChatRead

# Where a page starts: strictly before this (created_at, id).
Before = tuple[datetime, uuid.UUID]


class SupportChatRepository:
    """Queries only: support_chats, support_chat_messages, support_chat_reads.

    Every read here names the pro in its own statement, on `support_chats.pro_user_id`: that
    column alone says whose a chat is. A message or a read-marker row never does (the tables
    accept any user as a sender or a reader)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, chat: SupportChat) -> SupportChat:
        """Inserts the chat and reads back what Postgres set (id, status, timestamps)."""
        self._session.add(chat)
        await self._session.flush()
        await self._session.refresh(chat)
        return chat

    async def page_of_pro(
        self, pro_user_id: uuid.UUID, *, limit: int, before: Before | None
    ) -> list[SupportChat]:
        """One pro's chats, newest first by (created_at, id), after the cursor. The pro is
        always part of the statement: a cursor only positions the page inside their own."""
        statement = select(SupportChat).where(SupportChat.pro_user_id == pro_user_id)
        if before is not None:
            statement = statement.where(
                tuple_(SupportChat.created_at, SupportChat.id) < tuple_(*before)
            )
        statement = statement.order_by(SupportChat.created_at.desc(), SupportChat.id.desc())
        return list((await self._session.scalars(statement.limit(limit))).all())

    async def unread_of_pro(self, pro_user_id: uuid.UUID) -> dict[uuid.UUID, int]:
        """Per chat of the pro: the team's messages after the pro's own read marker (all of
        them without one). Chats with none are absent. One statement, whatever the number of
        chats: the page's counts and the total both come from it.

        Only chats the pro owns are counted, and only the pro's own marker in each: a marker
        or a message of theirs in someone else's chat counts nothing."""
        marker = SupportChatRead
        statement = (
            select(SupportChatMessage.chat_id, func.count())
            .select_from(SupportChatMessage)
            .join(SupportChat, SupportChat.id == SupportChatMessage.chat_id)
            .outerjoin(
                marker,
                and_(marker.chat_id == SupportChatMessage.chat_id, marker.user_id == pro_user_id),
            )
            .where(
                SupportChat.pro_user_id == pro_user_id,
                SupportChatMessage.from_staff.is_(True),
                or_(
                    marker.id.is_(None),
                    tuple_(SupportChatMessage.created_at, SupportChatMessage.id)
                    > tuple_(marker.last_read_message_at, marker.last_read_message_id),
                ),
            )
            .group_by(SupportChatMessage.chat_id)
        )
        return {chat_id: count for chat_id, count in await self._session.execute(statement)}
