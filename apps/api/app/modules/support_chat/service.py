"""The live support chat, the pro's side: a pro lists their conversations with the team and
starts one with a subject (#733), reads a conversation and polls it, writes in it while it is
open and moves their read position (#734). The tables and their rules are in
support_chat.models.

- Who: pros only. The role is the account's own (auth reads it on every request), and a
  create reads the account once more under a lock (below). Customers, agents and admins get
  a 403; the team works the conversations through the panel's routes.
- Whose: a chat belongs to `support_chats.pro_user_id` and to nobody else. Every statement
  names the caller there. A read marker or a message never proves access: the tables accept
  any user as a reader or a sender.
- The list: the caller's chats, newest first by (created_at, id), with a cursor, each with
  its unread count (the team's messages after the caller's own read marker), and the total
  across all of their chats. Two statements, whatever the number of chats.
- A create: the subject trimmed, 1 to SUBJECT_MAX_LENGTH characters; the chat starts
  `requested`. One active chat per pro: the insert runs in a savepoint and the partial unique
  index (ACTIVE_CHAT_INDEX) decides, so of two creates racing one gets the chat and the other
  a 409. Rate-limited per user (the router); a refused create counts.
- A create and an account deletion: the create reads the pro's account as last committed,
  share-locked until its commit, and refuses one no longer an active pro. The deletion locks
  that row first too (FOR UPDATE), so either the chat commits before the deletion's erasure
  runs and is erased and closed by it, or the create waits and is refused. No chat is left
  waiting for a deleted pro.
- The thread (#734): one chat of the caller's, found in one statement that names the caller
  (another pro's chat is the same 404 as an unknown id), with its messages newest first by
  (created_at, id), each named by its side only (me or team), and the caller's unread count.
  `cursor` pages back; `after` (a position, the `newest_cursor` of the last page) returns only
  what was stored strictly after it, the oldest page-size of them, newest first, with
  `more_after` when more wait. A chat's messages commit in (created_at, id) order (the send's
  lock), so a poll never skips one. Readable in every status: a requested chat answers its
  status and no messages. A read never writes: a poll with nothing new costs three statements,
  whatever the thread's length.
- A send (#734): only while the chat is open (409 support_chat_not_accepted while requested,
  409 support_chat_closed once closed). The pro's users row is read first, FOR KEY SHARE, then
  the chat's row FOR NO KEY UPDATE: the account deletion's order (the user FOR UPDATE, then
  their chats in its erasure), so the two never deadlock; a send that waited for a deletion
  reads a deleted account and writes nothing (403), and a deletion that waited for a send
  erases its message. Under the chat's lock the message takes its created_at from the database
  clock and the chat's last_message_at takes the same value, in one transaction: a close (the
  team's, piece 5) and a send run one after the other, and a send that waited reads the chat
  closed. Rate-limited per user per chat (the router).
- The read position (#734): the caller's own marker in their chat, moved to a message of that
  chat, only forward; a message of any other chat is a 422. Allowed in every status.

Never logged: the subject, a body or a cursor. Logs carry the chat's, the message's and the
user's ids, and a body's length.
"""

import base64
import binascii
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import violated_constraint
from app.errors import ForbiddenError, NotFoundError
from app.modules.support_chat.errors import (
    InvalidSupportChatInputError,
    InvalidSupportChatMessageError,
    SupportChatActiveError,
    SupportChatClosedError,
    SupportChatNotAcceptedError,
)
from app.modules.support_chat.models import (
    ACTIVE_CHAT_INDEX,
    SupportChat,
    SupportChatMessage,
    SupportChatStatus,
)
from app.modules.support_chat.repository import Before, SupportChatRepository
from app.modules.support_chat.schemas import (
    SupportChatIn,
    SupportChatMessageIn,
    SupportChatMessageOut,
    SupportChatOut,
    SupportChatPage,
    SupportChatSender,
    SupportChatThread,
)
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole, UserStatus

logger = logging.getLogger(__name__)

# The subject's CHECKs, as Postgres names them. The schema trims and bounds a subject first;
# what is left for the database is text it counts as blank and the schema does not (its
# whitespace classes are the locale's): a 422 like any other blank subject, never a 500.
_SUBJECT_CHECKS: Final = frozenset(
    {"ck_support_chats_subject_not_blank", "ck_support_chats_subject_length"}
)
# The same for a message's body (#734).
_BODY_CHECKS: Final = frozenset(
    {"ck_support_chat_messages_body_not_blank", "ck_support_chat_messages_body_length"}
)


@dataclass(frozen=True)
class SupportChatConfig:
    list_default_limit: int
    list_max_limit: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "SupportChatConfig":
        return cls(
            list_default_limit=settings.request_list_default_limit,
            list_max_limit=settings.request_list_max_limit,
        )


class SupportChatService:
    def __init__(self, session: AsyncSession, config: SupportChatConfig) -> None:
        self._session = session
        self._config = config
        self._chats = SupportChatRepository(session)
        self._users = UserService(session)

    async def mine(
        self, pro: UserAccount, *, limit: int | None, cursor: str | None
    ) -> SupportChatPage:
        """The caller's own chats, newest first, with their unread counts and the total
        across all of them. Never anyone else's."""
        _ensure_pro(pro)
        before = _decode_cursor(cursor) if cursor else None
        size = self._size(limit)
        rows = await self._chats.page_of_pro(pro.id, limit=size + 1, before=before)
        page, more = rows[:size], len(rows) > size
        unread = await self._chats.unread_of_pro(pro.id)
        return SupportChatPage(
            items=[_out(chat, unread.get(chat.id, 0)) for chat in page],
            next_cursor=_encode_cursor(page[-1]) if more and page else None,
            unread_total=sum(unread.values()),
        )

    async def create(self, pro: UserAccount, data: SupportChatIn) -> SupportChatOut:
        """Stores the chat, `requested`, and commits. 409 when the pro already has one
        requested or open: the unique index decides, so two creates racing write one chat."""
        _ensure_pro(pro)
        # The account as last committed, share-locked until this transaction ends: an account
        # deletion (FOR UPDATE on the same row, taken before its erasure) either waits for
        # this commit and then erases and closes the chat, or went first and is seen here.
        _ensure_active_pro(await self._users.get_current_shared(pro.id))
        savepoint = await self._session.begin_nested()
        try:
            chat = await self._chats.add(SupportChat(pro_user_id=pro.id, subject=data.subject))
        except IntegrityError as error:
            await savepoint.rollback()
            constraint = violated_constraint(error)
            if constraint == ACTIVE_CHAT_INDEX:
                # Another chat of this pro is requested or open, or a create racing this one
                # committed first: the index held this insert until then.
                logger.info("support_chat_create_refused", extra={"user_id": str(pro.id)})
                raise SupportChatActiveError from None
            if constraint in _SUBJECT_CHECKS:
                raise InvalidSupportChatInputError from None
            raise
        await savepoint.commit()
        await self._session.commit()
        logger.info("support_chat_created", extra={"chat_id": str(chat.id), "user_id": str(pro.id)})
        return _out(chat, 0)

    async def thread(
        self,
        pro: UserAccount,
        chat_id: uuid.UUID,
        *,
        limit: int | None,
        cursor: str | None,
        after: str | None,
    ) -> SupportChatThread:
        """One of the caller's chats with a page of its messages; 404 for any other. Writes
        nothing."""
        _ensure_pro(pro)
        # Supplied, not truthy (as the job chat's poll, #747 B1): `after` beside any `cursor`,
        # an empty one too, is a 422, and an empty `after` is no position (a 422). An empty
        # `cursor` alone still asks for the first page.
        if cursor is not None and after is not None:
            raise InvalidSupportChatInputError
        before = _decode_cursor(cursor) if cursor else None
        since = _decode_cursor(after) if after is not None else None
        chat = await self._chats.get_of_pro(chat_id, pro.id)
        if chat is None:
            raise NotFoundError
        size = self._size(limit)
        more_after = False
        next_cursor: str | None = None
        newest_cursor: str | None = None
        if since is not None:
            rows = await self._chats.messages_after(chat.id, limit=size + 1, after=since)
            page, more_after = rows[:size][::-1], len(rows) > size
            newest_cursor = _encode_cursor(page[0]) if page else _encode_position(*since)
        else:
            rows = await self._chats.messages_before(chat.id, limit=size + 1, before=before)
            page = rows[:size]
            next_cursor = _encode_cursor(page[-1]) if len(rows) > size and page else None
            if page and before is None:
                newest_cursor = _encode_cursor(page[0])
        unread = await self._chats.unread_in(chat.id, pro.id)
        return SupportChatThread(
            chat=_out(chat, unread),
            items=[_message_out(message, viewer=pro.id) for message in page],
            next_cursor=next_cursor,
            newest_cursor=newest_cursor,
            more_after=more_after,
            unread_count=unread,
        )

    async def send(
        self, pro: UserAccount, chat_id: uuid.UUID, data: SupportChatMessageIn
    ) -> SupportChatMessageOut:
        """Stores the pro's message in their open chat and commits; 404 for a chat that is
        not theirs, 409 while it is requested or once it is closed."""
        _ensure_pro(pro)
        # In this order (the module doc): the account first, FOR KEY SHARE, as the deletion
        # locks it first; then the chat.
        _ensure_active_pro(await self._users.get_current_key_shared(pro.id))
        chat = await self._chats.get_of_pro(chat_id, pro.id, lock=True)
        if chat is None:
            raise NotFoundError
        if chat.status is SupportChatStatus.REQUESTED:
            raise SupportChatNotAcceptedError
        if chat.status is SupportChatStatus.CLOSED:
            raise SupportChatClosedError
        now = await self._chats.now()
        savepoint = await self._session.begin_nested()
        try:
            message = await self._chats.add_message(
                SupportChatMessage(
                    chat_id=chat.id,
                    sender_id=pro.id,
                    from_staff=False,
                    body=data.body,
                    created_at=now,
                )
            )
        except IntegrityError as error:
            await savepoint.rollback()
            if violated_constraint(error) in _BODY_CHECKS:
                raise InvalidSupportChatInputError from None
            raise
        await savepoint.commit()
        chat.last_message_at = now
        await self._session.flush()
        answer = _message_out(message, viewer=pro.id)
        await self._session.commit()
        logger.info(
            "support_chat_message_sent",
            extra={
                "chat_id": str(chat.id),
                "message_id": str(message.id),
                "user_id": str(pro.id),
                "length": len(data.body),
            },
        )
        return answer

    async def mark_read(self, pro: UserAccount, chat_id: uuid.UUID, up_to: uuid.UUID) -> int:
        """Moves the caller's read position in their chat to `up_to` when it is newer; the
        unread count after. 404 for a chat that is not theirs, 422 for a message of another
        chat."""
        _ensure_pro(pro)
        chat = await self._chats.get_of_pro(chat_id, pro.id)
        if chat is None:
            raise NotFoundError
        message = await self._chats.message_in_chat(chat.id, up_to)
        if message is None:
            raise InvalidSupportChatMessageError
        await self._chats.move_read(chat.id, pro.id, message)
        await self._session.commit()
        return await self._chats.unread_in(chat.id, pro.id)

    def _size(self, limit: int | None) -> int:
        """`limit` above the maximum is capped, not refused."""
        return min(limit or self._config.list_default_limit, self._config.list_max_limit)


def _ensure_pro(user: UserAccount) -> None:
    """The routes take pros only (ProUser); the service says so too, so no other caller of it
    can list or start a chat for another role."""
    if user.role is not UserRole.PRO:
        raise ForbiddenError


def _ensure_active_pro(account: UserAccount | None) -> None:
    """The account as read under the lock: deleted, suspended or no longer a pro since the
    request was authenticated is refused, and nothing is written."""
    if account is None or account.status is not UserStatus.ACTIVE:
        raise ForbiddenError
    _ensure_pro(account)


def _out(chat: SupportChat, unread_count: int) -> SupportChatOut:
    return SupportChatOut(
        id=chat.id,
        subject=chat.subject,
        status=chat.status,
        created_at=chat.created_at,
        accepted_at=chat.accepted_at,
        closed_at=chat.closed_at,
        last_message_at=chat.last_message_at,
        unread_count=unread_count,
    )


def _message_out(message: SupportChatMessage, *, viewer: uuid.UUID) -> SupportChatMessageOut:
    """What the caller sent is `me`; every other message in their chat is the team's, named by
    its side only, never by who on the team wrote it."""
    return SupportChatMessageOut(
        id=message.id,
        sender=SupportChatSender.ME if message.sender_id == viewer else SupportChatSender.TEAM,
        body=message.body,
        created_at=message.created_at,
    )


def _encode_cursor(row: SupportChat | SupportChatMessage) -> str:
    return _encode_position(row.created_at, row.id)


def _encode_position(created_at: datetime, row_id: uuid.UUID) -> str:
    """A position as a cursor (`_decode_cursor` reads it back): never logged, it holds a
    timestamp and an id."""
    raw = f"{created_at.isoformat()}|{row_id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> Before:
    """A cursor only positions the page: whatever it holds, the list never leaves the
    caller's own chats, and a thread never leaves its chat."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        created_at, chat_id = raw.split("|")
        decoded = datetime.fromisoformat(created_at)
        if decoded.tzinfo is None:
            raise ValueError("naive timestamp")
        return decoded.astimezone(UTC), uuid.UUID(chat_id)
    except (binascii.Error, UnicodeDecodeError, ValueError, OverflowError):
        raise InvalidSupportChatInputError from None
