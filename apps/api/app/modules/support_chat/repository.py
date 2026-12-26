import uuid
from collections.abc import Collection
from datetime import datetime
from typing import Any, Final

from sqlalchemy import CompoundSelect, and_, false, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.support_chat.models import (
    SupportChat,
    SupportChatMessage,
    SupportChatRead,
    SupportChatStatus,
)

# A position in a list: a row's (created_at, id). A page starts strictly before it (`cursor`)
# or strictly after it (`after`).
Before = tuple[datetime, uuid.UUID]

# The team's inbox (#735): each group's sort key and whether it is newest first. Each order is
# its index's (`ix_support_chats_status_created_at`, `_last_message_at`, `_closed_at`, all
# `(status, key, id)`): requested oldest first, open by the latest message, closed by the
# latest close. The status CHECKs keep the key set in its group (an open chat has a message, a
# closed one its closed_at).
INBOX_ORDER: Final[dict[SupportChatStatus, tuple[Any, bool]]] = {
    SupportChatStatus.REQUESTED: (SupportChat.created_at, False),
    SupportChatStatus.OPEN: (SupportChat.last_message_at, True),
    SupportChatStatus.CLOSED: (SupportChat.closed_at, True),
}


class SupportChatRepository:
    """Queries only: support_chats, support_chat_messages, support_chat_reads.

    `support_chats.pro_user_id` alone says whose a chat is. A message or a read-marker row never
    does (the tables accept any user as a sender or a reader). The chat lookups and the unread
    counts (get_of_pro, page_of_pro, unread_of_pro, unread_in) name the pro in their own
    statement. The thread's child helpers (messages_before, messages_after, message_in_chat,
    move_read) name only the chat id they are given: they rely on the caller having found that
    chat through get_of_pro first, which every service method does before calling them.

    The team's routes (#735) reach every chat by the support_chat permission (#724): `get`,
    `page_of_status`, `unread_from_pro` and `summary_counts` name no owner, and the inbox
    service checks the caller's role too before it asks. Their child helpers are the
    thread's above, after `get`. The team's actions (#736) lock a chat through
    `get(lock=True)`, after the users rows (see support_chat.actions)."""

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

    async def accept(self, chat_id: uuid.UUID, agent_id: uuid.UUID, at: datetime) -> SupportChat:
        """Opens a requested chat for `agent_id` (#736) in one statement, so the status and the
        columns its CHECKs tie to it reach the database together: accepted at `at`, the time of
        its first message. The caller holds the chat's lock (`get(lock=True)`). Returns the chat
        as written."""
        statement = (
            update(SupportChat)
            .where(SupportChat.id == chat_id)
            .values(
                status=SupportChatStatus.OPEN,
                assigned_agent_id=agent_id,
                accepted_at=at,
                last_message_at=at,
            )
            .returning(SupportChat)
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one()

    async def close(self, chat_id: uuid.UUID, closer_id: uuid.UUID, at: datetime) -> SupportChat:
        """Closes an open chat (#736) in one statement: the status, `closed_at` (`at`) and
        `closed_by_id` together. The caller holds the chat's lock. Returns the chat as
        written."""
        statement = (
            update(SupportChat)
            .where(SupportChat.id == chat_id)
            .values(status=SupportChatStatus.CLOSED, closed_at=at, closed_by_id=closer_id)
            .returning(SupportChat)
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(statement)).one()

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

    async def get(self, chat_id: uuid.UUID, *, lock: bool = False) -> SupportChat | None:
        """The chat by its id alone, for the team's routes (#735). `lock` (#736): FOR NO KEY
        UPDATE until the transaction ends, read as last committed: the team's actions decide
        on this read, and a send of the pro's (the same lock) runs before or after, never
        between."""
        statement = select(SupportChat).where(SupportChat.id == chat_id)
        if lock:
            statement = statement.with_for_update(key_share=True).execution_options(
                populate_existing=True
            )
        return (await self._session.scalars(statement)).one_or_none()

    async def pros_of(self, chat_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
        """The pro (a user id) of each chat among `chat_ids`, in one statement."""
        if not chat_ids:
            return {}
        statement = select(SupportChat.id, SupportChat.pro_user_id).where(
            SupportChat.id.in_(chat_ids)
        )
        return {
            chat_id: pro_user_id for chat_id, pro_user_id in await self._session.execute(statement)
        }

    async def page_of_status(
        self, status: SupportChatStatus, *, limit: int, after: Before | None
    ) -> list[SupportChat]:
        """One group of the team's inbox in its order (INBOX_ORDER), strictly past the cursor's
        position. The status is always part of the statement: a cursor only positions the
        page inside its group."""
        key, newest_first = INBOX_ORDER[status]
        statement = select(SupportChat).where(SupportChat.status == status)
        if after is not None:
            position = tuple_(key, SupportChat.id)
            statement = statement.where(
                position < tuple_(*after) if newest_first else position > tuple_(*after)
            )
        order = (key.desc(), SupportChat.id.desc()) if newest_first else (key, SupportChat.id)
        return list((await self._session.scalars(statement.order_by(*order).limit(limit))).all())

    async def unread_from_pro(
        self, chat_ids: Collection[uuid.UUID], reader_id: uuid.UUID
    ) -> dict[uuid.UUID, int]:
        """Per chat of `chat_ids`: the pro's messages (`from_staff` false) after the reader's
        own marker, all of them without one. Chats with none are absent. One statement, and
        none for no chat. Only the reader's own marker counts: another staff member's reading
        changes nothing here."""
        if not chat_ids:
            return {}
        marker = SupportChatRead
        statement = (
            select(SupportChatMessage.chat_id, func.count())
            .select_from(SupportChatMessage)
            .outerjoin(
                marker,
                and_(marker.chat_id == SupportChatMessage.chat_id, marker.user_id == reader_id),
            )
            .where(
                SupportChatMessage.chat_id.in_(chat_ids),
                SupportChatMessage.from_staff.is_(False),
                or_(
                    marker.id.is_(None),
                    tuple_(SupportChatMessage.created_at, SupportChatMessage.id)
                    > tuple_(marker.last_read_message_at, marker.last_read_message_id),
                ),
            )
            .group_by(SupportChatMessage.chat_id)
        )
        return {chat_id: count for chat_id, count in await self._session.execute(statement)}

    async def summary_counts(
        self,
        staff_id: uuid.UUID,
        *,
        attending: CompoundSelect[uuid.UUID] | None = None,
    ) -> tuple[int, int]:
        """The inbox's counts, in one statement: the chats waiting to be accepted, and the
        staff member's own open chats (assigned to them) with a message of the pro after their
        own marker. With `attending` (the ids of the staff who can attend a chat, as a
        statement), also the open chats whose assignee is not among them, with a message of
        the pro after the staff member's own marker: the chats of a deactivated agent, of one
        without support_chat (#724), or of an invitee who never accepted (#736)."""
        marker = SupportChatRead
        waiting = (
            select(func.count())
            .select_from(SupportChat)
            .where(SupportChat.status == SupportChatStatus.REQUESTED)
            .scalar_subquery()
        )
        has_unread = (
            select(SupportChatMessage.id)
            .outerjoin(
                marker,
                and_(marker.chat_id == SupportChatMessage.chat_id, marker.user_id == staff_id),
            )
            .where(
                SupportChatMessage.chat_id == SupportChat.id,
                SupportChatMessage.from_staff.is_(False),
                or_(
                    marker.id.is_(None),
                    tuple_(SupportChatMessage.created_at, SupportChatMessage.id)
                    > tuple_(marker.last_read_message_at, marker.last_read_message_id),
                ),
            )
            .exists()
        )
        unattended = (
            false() if attending is None else SupportChat.assigned_agent_id.not_in(attending)
        )
        unread = (
            select(func.count())
            .select_from(SupportChat)
            .where(
                SupportChat.status == SupportChatStatus.OPEN,
                or_(SupportChat.assigned_agent_id == staff_id, unattended),
                has_unread,
            )
            .scalar_subquery()
        )
        row = (await self._session.execute(select(waiting, unread))).one()
        return int(row[0]), int(row[1])
