import uuid
from datetime import datetime

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.support_chat.models import SupportChat, SupportChatMessage, SupportChatRead

# A position in a list: a row's (created_at, id). A page starts strictly before it (`cursor`)
# or strictly after it (`after`).
Before = tuple[datetime, uuid.UUID]


class SupportChatRepository:
    """Queries only: support_chats, support_chat_messages, support_chat_reads.

    `support_chats.pro_user_id` alone says whose a chat is. A message or a read-marker row never
    does (the tables accept any user as a sender or a reader). The chat lookups and the unread
    counts (get_of_pro, page_of_pro, unread_of_pro, unread_in) name the pro in their own
    statement. The thread's child helpers (messages_before, messages_after, message_in_chat,
    move_read) name only the chat id they are given: they rely on the caller having found that
    chat through get_of_pro first, which every service method does before calling them."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def now(self) -> datetime:
        """The database clock now (clock_timestamp), not the transaction's start: a message's
        created_at, taken under its chat's row lock."""
        now: datetime = (await self._session.execute(select(func.clock_timestamp()))).scalar_one()
        return now

    async def get_of_pro(
        self, chat_id: uuid.UUID, pro_user_id: uuid.UUID, *, lock: bool = False
    ) -> SupportChat | None:
        """The chat, only when it is the pro's: one statement, so another pro's chat and an
        unknown id are the same None. `lock`: FOR NO KEY UPDATE until the transaction ends,
        read as last committed (a send; a status change waits for it, and it for one)."""
        statement = select(SupportChat).where(
            SupportChat.id == chat_id, SupportChat.pro_user_id == pro_user_id
        )
        if lock:
            statement = statement.with_for_update(key_share=True).execution_options(
                populate_existing=True
            )
        return (await self._session.scalars(statement)).one_or_none()

    async def messages_before(
        self, chat_id: uuid.UUID, *, limit: int, before: Before | None
    ) -> list[SupportChatMessage]:
        """The chat's messages newest first by (created_at, id), strictly before the cursor.
        A cursor only positions the page: the chat is always part of the statement."""
        statement = select(SupportChatMessage).where(SupportChatMessage.chat_id == chat_id)
        if before is not None:
            statement = statement.where(
                tuple_(SupportChatMessage.created_at, SupportChatMessage.id) < tuple_(*before)
            )
        statement = statement.order_by(
            SupportChatMessage.created_at.desc(), SupportChatMessage.id.desc()
        )
        return list((await self._session.scalars(statement.limit(limit))).all())

    async def messages_after(
        self, chat_id: uuid.UUID, *, limit: int, after: Before
    ) -> list[SupportChatMessage]:
        """The `limit` messages of the chat right after the position (strictly), OLDEST
        first. A chat's messages commit in (created_at, id) order (the send's lock), so
        nothing that commits later lands at or before a position a read returned."""
        statement = (
            select(SupportChatMessage)
            .where(
                SupportChatMessage.chat_id == chat_id,
                tuple_(SupportChatMessage.created_at, SupportChatMessage.id) > tuple_(*after),
            )
            .order_by(SupportChatMessage.created_at, SupportChatMessage.id)
            .limit(limit)
        )
        return list((await self._session.scalars(statement)).all())

    async def add_message(self, message: SupportChatMessage) -> SupportChatMessage:
        """Inserts the message now (flush)."""
        self._session.add(message)
        await self._session.flush()
        return message

    async def message_in_chat(
        self, chat_id: uuid.UUID, message_id: uuid.UUID
    ) -> SupportChatMessage | None:
        """The message, only when it belongs to the chat."""
        statement = select(SupportChatMessage).where(
            SupportChatMessage.id == message_id, SupportChatMessage.chat_id == chat_id
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def move_read(
        self, chat_id: uuid.UUID, user_id: uuid.UUID, message: SupportChatMessage
    ) -> None:
        """Sets the user's read marker in the chat to `message`, only forward: one statement,
        so two at once cannot move it back (the later message wins)."""
        statement = insert(SupportChatRead).values(
            chat_id=chat_id,
            user_id=user_id,
            last_read_message_id=message.id,
            last_read_message_at=message.created_at,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[SupportChatRead.chat_id, SupportChatRead.user_id],
            set_={
                "last_read_message_id": statement.excluded.last_read_message_id,
                "last_read_message_at": statement.excluded.last_read_message_at,
                "updated_at": func.now(),
            },
            where=tuple_(SupportChatRead.last_read_message_at, SupportChatRead.last_read_message_id)
            < tuple_(
                statement.excluded.last_read_message_at, statement.excluded.last_read_message_id
            ),
        )
        await self._session.execute(statement)

    async def unread_in(self, chat_id: uuid.UUID, pro_user_id: uuid.UUID) -> int:
        """The team's messages in the pro's chat after the pro's own read marker (all of them
        without one). The chat's owner is part of the statement, so it counts nothing in a
        chat that is not theirs."""
        marker = SupportChatRead
        statement = (
            select(func.count())
            .select_from(SupportChatMessage)
            .join(SupportChat, SupportChat.id == SupportChatMessage.chat_id)
            .outerjoin(
                marker,
                and_(marker.chat_id == SupportChatMessage.chat_id, marker.user_id == pro_user_id),
            )
            .where(
                SupportChatMessage.chat_id == chat_id,
                SupportChat.pro_user_id == pro_user_id,
                SupportChatMessage.from_staff.is_(True),
                or_(
                    marker.id.is_(None),
                    tuple_(SupportChatMessage.created_at, SupportChatMessage.id)
                    > tuple_(marker.last_read_message_at, marker.last_read_message_id),
                ),
            )
        )
        return int(await self._session.scalar(statement) or 0)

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
