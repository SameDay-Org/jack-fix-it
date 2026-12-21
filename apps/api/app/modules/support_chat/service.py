"""The live support chat, the pro's side (#733): a pro lists their conversations with the team
and starts one with a subject. The tables and their rules are in support_chat.models.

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

Never logged: the subject. Logs carry the chat's and the user's ids.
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
from app.errors import ForbiddenError
from app.modules.support_chat.errors import InvalidSupportChatInputError, SupportChatActiveError
from app.modules.support_chat.models import ACTIVE_CHAT_INDEX, SupportChat
from app.modules.support_chat.repository import Before, SupportChatRepository
from app.modules.support_chat.schemas import SupportChatIn, SupportChatOut, SupportChatPage
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole, UserStatus

logger = logging.getLogger(__name__)

# The subject's CHECKs, as Postgres names them. The schema trims and bounds a subject first;
# what is left for the database is text it counts as blank and the schema does not (its
# whitespace classes are the locale's): a 422 like any other blank subject, never a 500.
_SUBJECT_CHECKS: Final = frozenset(
    {"ck_support_chats_subject_not_blank", "ck_support_chats_subject_length"}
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
        size = min(limit or self._config.list_default_limit, self._config.list_max_limit)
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


def _encode_cursor(chat: SupportChat) -> str:
    raw = f"{chat.created_at.isoformat()}|{chat.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> Before:
    """A cursor only positions the page: whatever it holds, the list never leaves the
    caller's own chats."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        created_at, chat_id = raw.split("|")
        decoded = datetime.fromisoformat(created_at)
        if decoded.tzinfo is None:
            raise ValueError("naive timestamp")
        return decoded.astimezone(UTC), uuid.UUID(chat_id)
    except (binascii.Error, UnicodeDecodeError, ValueError, OverflowError):
        raise InvalidSupportChatInputError from None
