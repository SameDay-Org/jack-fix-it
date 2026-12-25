"""The live support chat, the team's side (#735): the panel's inbox in three groups, its counts,
any conversation's thread, and each staff member's own read position. The tables and their
rules are in support_chat.models; the pro's side is support_chat.service.

- Who: an admin, or an agent with support_chat (#724: the routes' SupportStaff, read from
  the database on every request, before any conversation is looked up); pros and customers get
  a 403. The team reads every conversation, in every status, by that permission, never
  through a read marker or a message row.
- The inbox: one group at a time. requested: oldest first by (created_at, id), the queue to
  accept; open: latest message first by (last_message_at, id); closed: latest closed first by
  (closed_at, id). Each order is its index's. The cursor names its group, so a cursor of another
  group is a 422. Each item names the pro, the assignee and the closer by first name alone, read
  in one statement for the page (UserService.first_names), and carries the caller's unread
  count. Three statements a page, whatever its size.
- Unread, per staff member: the pro's messages (`from_staff` false) after the caller's own read
  marker in that conversation, all of them when the caller never read it. Another staff
  member's reading changes nothing in the caller's counts.
- The summary: the conversations waiting to be accepted (all of them), and the caller's own
  open conversations (assigned to the caller) with an unread message of the pro: the panel's
  badge and tab title. An admin's count also takes the open conversations whose assignee
  cannot attend them (#736): no longer an active agent or admin, an agent without support_chat
  (#724: the routes refuse them), or an invited account that never accepted its invite
  (InviteAcceptanceService.never_accepted, the rule a hand-over's target meets in
  support_chat.actions). Such an agent keeps their conversations, and only an admin can hand
  them over, so the pro's next message reaches the admins' badges. One statement.
- The thread: any conversation, with its messages newest first and the same `cursor` and
  `after` paging as the pro's thread (support_chat.service), each message the pro's or the
  staff's, a staff message with its writer's first name. Four statements a page.
- The read position: the caller's own marker in the conversation, moved to one of its messages,
  only forward; a message of any other conversation is a 422. Allowed in every status.

Nothing here writes a conversation or a message (the accept, send, close and reassign are
support_chat.actions, #736), so nothing here takes a conversation's row lock. Reads are not
audited. Never logged: a
subject, a body or a cursor.
"""

import uuid
from collections.abc import Collection, Iterable

from sqlalchemy import except_
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ForbiddenError, NotFoundError
from app.modules.staff.service import AgentPermissions, InviteAcceptanceService
from app.modules.staff.types import Permission
from app.modules.support_chat.cursors import (
    decode_group_position,
    decode_position,
    encode_group_position,
    encode_position,
    encode_row,
)
from app.modules.support_chat.errors import (
    InvalidSupportChatInputError,
    InvalidSupportChatMessageError,
)
from app.modules.support_chat.models import SupportChat, SupportChatMessage, SupportChatStatus
from app.modules.support_chat.repository import Before, SupportChatRepository
from app.modules.support_chat.schemas import (
    SupportChatInboxItem,
    SupportChatInboxPage,
    SupportChatInboxSummary,
    SupportChatStaffMessageOut,
    SupportChatStaffSender,
    SupportChatStaffThread,
)
from app.modules.support_chat.service import SupportChatConfig
from app.modules.users.service import UserService
from app.modules.users.types import PartyNames, UserAccount, UserRole

_STAFF_ROLES = frozenset({UserRole.AGENT, UserRole.ADMIN})


async def chat_pros(
    session: AsyncSession, chat_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """The pro (a user id) of each conversation among `chat_ids`, for the admins' reads of the
    audit log (#727), in one statement; an unknown id is left out. Never the subject the pro
    typed."""
    return await SupportChatRepository(session).pros_of(chat_ids)


class SupportChatInboxService:
    def __init__(self, session: AsyncSession, config: SupportChatConfig) -> None:
        self._session = session
        self._config = config
        self._chats = SupportChatRepository(session)
        self._users = UserService(session)

    async def inbox(
        self,
        staff: UserAccount,
        group: SupportChatStatus,
        *,
        limit: int | None,
        cursor: str | None,
    ) -> SupportChatInboxPage:
        """One group of the inbox in its order, each conversation with the caller's unread
        count."""
        _ensure_staff(staff)
        after = decode_group_position(cursor, group) if cursor else None
        size = self._size(limit)
        rows = await self._chats.page_of_status(group, limit=size + 1, after=after)
        page, more = rows[:size], len(rows) > size
        names = await self._names(page)
        unread = await self._chats.unread_from_pro([chat.id for chat in page], staff.id)
        return SupportChatInboxPage(
            items=[inbox_item(chat, names, unread.get(chat.id, 0)) for chat in page],
            next_cursor=(
                encode_group_position(group, *_inbox_position(page[-1], group))
                if more and page
                else None
            ),
        )

    async def summary(self, staff: UserAccount) -> SupportChatInboxSummary:
        """The waiting conversations, and the caller's own open ones with an unread message of
        the pro (an admin's: also those whose assignee cannot attend them)."""
        _ensure_staff(staff)
        # Who can attend a chat: the admins and the active agents with support_chat, less the
        # invitees who never accepted.
        attending = (
            except_(
                AgentPermissions.holder_ids(Permission.SUPPORT_CHAT),
                InviteAcceptanceService.never_accepted_ids(),
            )
            if staff.role is UserRole.ADMIN
            else None
        )
        requested, unread_chats = await self._chats.summary_counts(staff.id, attending=attending)
        return SupportChatInboxSummary(requested=requested, unread_chats=unread_chats)

    async def thread(
        self,
        staff: UserAccount,
        chat_id: uuid.UUID,
        *,
        limit: int | None,
        cursor: str | None,
        after: str | None,
    ) -> SupportChatStaffThread:
        """Any conversation with a page of its messages; 404 for an unknown id. Writes
        nothing."""
        _ensure_staff(staff)
        # As the pro's thread: `after` beside any `cursor`, an empty one too, is a 422, and an
        # empty `after` is no position (a 422). An empty `cursor` alone asks for the first page.
        if cursor is not None and after is not None:
            raise InvalidSupportChatInputError
        before = decode_position(cursor) if cursor else None
        since = decode_position(after) if after is not None else None
        chat = await self._chats.get(chat_id)
        if chat is None:
            raise NotFoundError
        size = self._size(limit)
        more_after = False
        next_cursor: str | None = None
        newest_cursor: str | None = None
        if since is not None:
            rows = await self._chats.messages_after(chat.id, limit=size + 1, after=since)
            page, more_after = rows[:size][::-1], len(rows) > size
            newest_cursor = encode_row(page[0]) if page else encode_position(*since)
        else:
            rows = await self._chats.messages_before(chat.id, limit=size + 1, before=before)
            page = rows[:size]
            next_cursor = encode_row(page[-1]) if len(rows) > size and page else None
            if page and before is None:
                newest_cursor = encode_row(page[0])
        writers = {message.sender_id for message in page if message.from_staff}
        names = await self._names([chat], also=writers)
        unread = (await self._chats.unread_from_pro([chat.id], staff.id)).get(chat.id, 0)
        return SupportChatStaffThread(
            chat=inbox_item(chat, names, unread),
            items=[staff_message_out(message, names) for message in page],
            next_cursor=next_cursor,
            newest_cursor=newest_cursor,
            more_after=more_after,
            unread_count=unread,
        )

    async def mark_read(self, staff: UserAccount, chat_id: uuid.UUID, up_to: uuid.UUID) -> int:
        """Moves the caller's own read position in the conversation to `up_to` when it is
        newer; the caller's unread count after. 404 for an unknown conversation, 422 for a
        message of another one."""
        _ensure_staff(staff)
        chat = await self._chats.get(chat_id)
        if chat is None:
            raise NotFoundError
        message = await self._chats.message_in_chat(chat.id, up_to)
        if message is None:
            raise InvalidSupportChatMessageError
        await self._chats.move_read(chat.id, staff.id, message)
        await self._session.commit()
        return (await self._chats.unread_from_pro([chat.id], staff.id)).get(chat.id, 0)

    async def _names(
        self, chats: Iterable[SupportChat], *, also: Iterable[uuid.UUID] = ()
    ) -> PartyNames:
        """The first names of the chats' pros, assignees and closers, and of `also`, in one
        statement."""
        ids: set[uuid.UUID] = set(also)
        for chat in chats:
            ids.add(chat.pro_user_id)
            if chat.assigned_agent_id is not None:
                ids.add(chat.assigned_agent_id)
            if chat.closed_by_id is not None:
                ids.add(chat.closed_by_id)
        return await self._users.first_names(ids)

    def _size(self, limit: int | None) -> int:
        """`limit` above the maximum is capped, not refused."""
        return min(limit or self._config.list_default_limit, self._config.list_max_limit)


def _ensure_staff(user: UserAccount) -> None:
    """The routes take staff with support_chat (SupportStaff); the service refuses another
    role too, so no other caller of it can read the inbox for a pro or a customer."""
    if user.role not in _STAFF_ROLES:
        raise ForbiddenError


def _inbox_position(chat: SupportChat, group: SupportChatStatus) -> Before:
    """The chat's position in its group: its sort key (repository.INBOX_ORDER) and id."""
    if group is SupportChatStatus.REQUESTED:
        return chat.created_at, chat.id
    key = chat.last_message_at if group is SupportChatStatus.OPEN else chat.closed_at
    if key is None:
        # The status CHECKs keep it set in its group (an open chat has a message, a closed one
        # its closed_at): a row without it is not in this group.
        raise RuntimeError(f"support chat {chat.id} has no sort key in the {group} group")
    return key, chat.id


def inbox_item(chat: SupportChat, names: PartyNames, unread_count: int) -> SupportChatInboxItem:
    return SupportChatInboxItem(
        id=chat.id,
        subject=chat.subject,
        status=chat.status,
        pro_first_name=names.get(chat.pro_user_id),
        pro_deleted=names.is_deleted(chat.pro_user_id),
        assignee_id=chat.assigned_agent_id,
        assignee_first_name=(
            names.get(chat.assigned_agent_id) if chat.assigned_agent_id is not None else None
        ),
        closed_by_id=chat.closed_by_id,
        closed_by_first_name=(
            names.get(chat.closed_by_id) if chat.closed_by_id is not None else None
        ),
        created_at=chat.created_at,
        accepted_at=chat.accepted_at,
        last_message_at=chat.last_message_at,
        closed_at=chat.closed_at,
        unread_count=unread_count,
    )


def staff_message_out(message: SupportChatMessage, names: PartyNames) -> SupportChatStaffMessageOut:
    """The pro's message, or the staff's with its writer's first name."""
    if message.from_staff:
        return SupportChatStaffMessageOut(
            id=message.id,
            sender=SupportChatStaffSender.STAFF,
            staff_first_name=names.get(message.sender_id),
            body=message.body,
            created_at=message.created_at,
        )
    return SupportChatStaffMessageOut(
        id=message.id,
        sender=SupportChatStaffSender.PRO,
        staff_first_name=None,
        body=message.body,
        created_at=message.created_at,
    )
