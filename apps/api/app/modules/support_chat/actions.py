"""The live support chat, what the team does with a conversation (#736): accept it with the first
message, write in it, close it, and (admins) hand it to another staff member. The inbox and the
reads are support_chat.inbox (#735); the pro's side is support_chat.service.

- Who: an admin, or an agent with support_chat (#724, the routes' SupportStaff). Then the
  caller's account and permission as last committed, read share-locked first
  (AgentPermissions.current_holder): a staff member suspended, demoted or left without the
  permission since the route let them in is refused (403), and cannot be until this commits.
  Each action is audited in its own transaction (AuditService.record_staff_action): an audit
  write that fails rolls the action back. One commit per action.
- Who may be an assignee: an active agent or admin as last committed who is a team member,
  so not an invited account that never accepted its invite (#722,
  InviteAcceptanceService.never_accepted): 422 invalid_assignee for the hand-over's target and
  for an accept by such an account. And one who can attend it: an agent without support_chat
  is 422 assignee_lacks_permission (#909). One who loses it later keeps the chats they have,
  which are on the admins' badge (support_chat.inbox, #724).
- Accept: a `requested` conversation becomes `open`, assigned to the caller, with
  `accepted_at`, the caller's first message and `last_message_at` all at one database clock
  read. The first accept wins: the slower of two reads the conversation open under its lock and
  gets 409 support_chat_already_accepted; a closed one is 409 support_chat_closed. Anyone of
  the team above may accept, an admin too (Cesar 2026-12-17: the admin reads every
  conversation, read-only unless assigned).
- Write: only the assignee, only while open (409 support_chat_not_accepted while requested, 409
  support_chat_closed once closed, 403 support_chat_not_assignee for anyone else, an admin
  included). Rate-limited per staff member per conversation (the router).
- Close: the assignee or an admin, only while open (a requested conversation is 409
  support_chat_not_accepted: accept it first, so the pro always gets an answer). Records who
  and when. A closed conversation answers as it is and nothing is written.
- Hand over: admins only, as last committed; only while open; to someone who may be an
  assignee, read share-locked (422 otherwise). To the current assignee, it answers as it is
  and nothing is written.

Lock order, in every action (the account deletion's and the pro's send's, #734):
1. the caller's users row, FOR SHARE (AuditService.current_staff); for a hand-over, the new
   assignee's next, FOR SHARE. A deactivation (#722) and a permission's change (#723) take the
   row FOR NO KEY UPDATE and no conversation lock, so each waits for this commit or went first
   and is seen; an invite's accept takes it FOR UPDATE before it writes `accepted_at`. So the
   permissions and the invite read after this lock are as last committed too.
2. the conversation's pro's users row, FOR KEY SHARE (UserService.get_current_key_shared), the
   row the account deletion locks first (FOR UPDATE) before its erasure closes the pro's
   conversations: an action that waited for a deletion reads the conversation closed (409),
   and the deletion never meets a conversation lock taken before the user's.
3. the conversation's row, FOR NO KEY UPDATE, read again as last committed. Every check of its
   status and assignee runs on this read, and the database clock (clock_timestamp) is read
   under it: a message's created_at and the conversation's last_message_at are the same value,
   so a conversation's messages commit in (created_at, id) order, the pro's and the team's
   alike, and a close and a send run one after the other.

After an accept or a message commits, the pro gets a push (support_chat.notify, #737) unless
they have the conversation open or one went out within the cooldown: never the text, and never a
failed request for it.

Never logged or audited: a subject or a body. Logs and audit rows carry ids, statuses and a
body's length.
"""

import logging
import uuid
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import violated_constraint
from app.errors import ForbiddenError, NotFoundError
from app.modules.audit.service import AuditService
from app.modules.audit.types import ActorNotStaffError, AuditAction, AuditEntity, AuditEntityType
from app.modules.staff.errors import AssigneeLacksPermissionError
from app.modules.staff.service import AgentPermissions, InviteAcceptanceService
from app.modules.staff.types import Permission
from app.modules.support_chat.errors import (
    InvalidSupportChatAssigneeError,
    InvalidSupportChatInputError,
    SupportChatAlreadyAcceptedError,
    SupportChatClosedError,
    SupportChatNotAcceptedError,
    SupportChatNotAssigneeError,
)
from app.modules.support_chat.inbox import inbox_item, staff_message_out
from app.modules.support_chat.models import SupportChat, SupportChatMessage, SupportChatStatus
from app.modules.support_chat.notify import SupportChatNotifier
from app.modules.support_chat.repository import SupportChatRepository
from app.modules.support_chat.schemas import (
    SupportChatAcceptOut,
    SupportChatInboxItem,
    SupportChatMessageIn,
    SupportChatStaffMessageOut,
)
from app.modules.support_chat.service import BODY_CHECKS
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount, UserRole, UserStatus

logger = logging.getLogger(__name__)

_STAFF_ROLES = frozenset({UserRole.AGENT, UserRole.ADMIN})


class SupportChatActionService:
    def __init__(self, session: AsyncSession, notifier: SupportChatNotifier) -> None:
        self._session = session
        self._notifier = notifier
        self._chats = SupportChatRepository(session)
        self._users = UserService(session)
        self._audit = AuditService(session)
        self._invites = InviteAcceptanceService(session)
        self._permissions = AgentPermissions(session)

    async def accept(
        self, staff: UserAccount, chat_id: uuid.UUID, data: SupportChatMessageIn
    ) -> SupportChatAcceptOut:
        """Opens a requested conversation, assigned to the caller, with their first message;
        audited; one commit; then the pro's push."""
        actor = await self._actor(staff)
        await self._ensure_assignable(actor)  # the chat goes to the caller
        chat = await self._locked(chat_id)
        if chat.status is SupportChatStatus.OPEN:
            raise SupportChatAlreadyAcceptedError
        if chat.status is SupportChatStatus.CLOSED:
            raise SupportChatClosedError
        now = await self._chats.now()
        message = await self._add_message(chat, actor, data, now)
        chat = await self._chats.accept(chat.id, actor.id, now)
        await self._record(
            actor,
            AuditAction.SUPPORT_CHAT_ACCEPT,
            chat,
            {"status": SupportChatStatus.REQUESTED.value},
            {
                "status": SupportChatStatus.OPEN.value,
                "assigned_agent_id": str(actor.id),
                "message_id": str(message.id),
            },
        )
        answer = SupportChatAcceptOut(
            chat=await self._item(chat, actor), message=await self._message(message)
        )
        await self._session.commit()
        logger.info(
            "support_chat_accepted",
            extra={
                "chat_id": str(chat.id),
                "message_id": str(message.id),
                "staff_id": str(actor.id),
                "length": len(data.body),
            },
        )
        await self._notifier.team_message(chat.id, message.id, chat.pro_user_id)
        return answer

    async def send(
        self, staff: UserAccount, chat_id: uuid.UUID, data: SupportChatMessageIn
    ) -> SupportChatStaffMessageOut:
        """Stores the assignee's message in their open conversation; audited; one commit;
        then the pro's push."""
        actor = await self._actor(staff)
        chat = await self._locked(chat_id)
        _ensure_open(chat)
        if chat.assigned_agent_id != actor.id:
            raise SupportChatNotAssigneeError
        now = await self._chats.now()
        message = await self._add_message(chat, actor, data, now)
        chat.last_message_at = now
        await self._session.flush()
        await self._record(
            actor,
            AuditAction.SUPPORT_CHAT_MESSAGE_SENT,
            chat,
            {},
            {"message_id": str(message.id)},
        )
        answer = await self._message(message)
        await self._session.commit()
        logger.info(
            "support_chat_staff_message_sent",
            extra={
                "chat_id": str(chat.id),
                "message_id": str(message.id),
                "staff_id": str(actor.id),
                "length": len(data.body),
            },
        )
        await self._notifier.team_message(chat.id, message.id, chat.pro_user_id)
        return answer

    async def close(self, staff: UserAccount, chat_id: uuid.UUID) -> SupportChatInboxItem:
        """Closes an open conversation, by its assignee or an admin; audited; one commit. A
        closed one answers as it is, and nothing is written."""
        actor = await self._actor(staff)
        chat = await self._locked(chat_id)
        if chat.status is SupportChatStatus.CLOSED:
            answer = await self._item(chat, actor)
            await self._session.commit()  # nothing changed: only the locks go
            return answer
        if chat.status is SupportChatStatus.REQUESTED:
            raise SupportChatNotAcceptedError
        if chat.assigned_agent_id != actor.id and actor.role is not UserRole.ADMIN:
            raise SupportChatNotAssigneeError
        chat = await self._chats.close(chat.id, actor.id, await self._chats.now())
        await self._record(
            actor,
            AuditAction.SUPPORT_CHAT_CLOSE,
            chat,
            {"status": SupportChatStatus.OPEN.value},
            {"status": SupportChatStatus.CLOSED.value, "closed_by_id": str(actor.id)},
        )
        answer = await self._item(chat, actor)
        await self._session.commit()
        logger.info(
            "support_chat_closed", extra={"chat_id": str(chat.id), "staff_id": str(actor.id)}
        )
        return answer

    async def reassign(
        self, staff: UserAccount, chat_id: uuid.UUID, agent_id: uuid.UUID
    ) -> SupportChatInboxItem:
        """Hands an open conversation to another active agent or admin, by an admin; audited;
        one commit. To the current assignee it answers as it is, and nothing is written."""
        actor = await self._audit.current_staff(staff.id)
        if actor is None or actor.role is not UserRole.ADMIN:
            raise ForbiddenError
        pro_user_id = await self._pro_of(chat_id)
        # The new assignee as last committed, share-locked until this commits (users rows come
        # before the conversation's): one deactivated or left without support_chat first is
        # refused, and a change of theirs after waits for this commit.
        target = await self._ensure_assignable(await self._users.get_current_shared(agent_id))
        if Permission.SUPPORT_CHAT not in await self._permissions.of(target):
            raise AssigneeLacksPermissionError
        chat = await self._locked(chat_id, pro_user_id=pro_user_id)
        _ensure_open(chat)
        if chat.assigned_agent_id == target.id:
            answer = await self._item(chat, actor)
            await self._session.commit()  # nothing changed: only the locks go
            return answer
        before = chat.assigned_agent_id
        chat.assigned_agent_id = target.id
        await self._session.flush()
        await self._record(
            actor,
            AuditAction.SUPPORT_CHAT_REASSIGN,
            chat,
            {"assigned_agent_id": None if before is None else str(before)},
            {"assigned_agent_id": str(target.id)},
        )
        answer = await self._item(chat, actor)
        await self._session.commit()
        logger.info(
            "support_chat_reassigned",
            extra={
                "chat_id": str(chat.id),
                "staff_id": str(actor.id),
                "assignee_id": str(target.id),
            },
        )
        return answer

    async def _actor(self, staff: UserAccount) -> UserAccount:
        """The caller's account as last committed, share-locked until the commit (step 1 of
        the lock order): its role, status and permission decide, never the ones the route
        read."""
        if staff.role not in _STAFF_ROLES:
            raise ForbiddenError
        return await self._permissions.current_holder(staff.id, Permission.SUPPORT_CHAT)

    async def _ensure_assignable(self, account: UserAccount | None) -> UserAccount:
        """`account` (read share-locked by the caller) may be a chat's assignee: an active agent
        or admin as last committed, and a team member, so not an invited account that never
        accepted its invite (#722: its password is one nobody knows). 422 invalid_assignee
        otherwise."""
        if (
            account is None
            or account.role not in _STAFF_ROLES
            or account.status is not UserStatus.ACTIVE
        ):
            raise InvalidSupportChatAssigneeError
        if await self._invites.never_accepted([account.id]):
            raise InvalidSupportChatAssigneeError
        return account

    async def _pro_of(self, chat_id: uuid.UUID) -> uuid.UUID:
        """The conversation's pro, read without a lock (a conversation never changes pro); 404
        for an unknown id."""
        chat = await self._chats.get(chat_id)
        if chat is None:
            raise NotFoundError
        return chat.pro_user_id

    async def _locked(
        self, chat_id: uuid.UUID, *, pro_user_id: uuid.UUID | None = None
    ) -> SupportChat:
        """Steps 2 and 3 of the lock order: the pro's users row FOR KEY SHARE, then the
        conversation's row FOR NO KEY UPDATE, read as last committed."""
        if pro_user_id is None:
            pro_user_id = await self._pro_of(chat_id)
        await self._users.get_current_key_shared(pro_user_id)
        chat = await self._chats.get(chat_id, lock=True)
        if chat is None:  # a conversation is never deleted: kept for a defensive 404
            raise NotFoundError
        return chat

    async def _add_message(
        self,
        chat: SupportChat,
        actor: UserAccount,
        data: SupportChatMessageIn,
        now: datetime,
    ) -> SupportChatMessage:
        """The caller's message, stamped `now` (the clock read under the conversation's lock).
        Text the database counts as blank is a 422, as for the pro."""
        savepoint = await self._session.begin_nested()
        try:
            message = await self._chats.add_message(
                SupportChatMessage(
                    chat_id=chat.id,
                    sender_id=actor.id,
                    from_staff=True,
                    body=data.body,
                    created_at=now,
                )
            )
        except IntegrityError as error:
            await savepoint.rollback()
            if violated_constraint(error) in BODY_CHECKS:
                raise InvalidSupportChatInputError from None
            raise
        await savepoint.commit()
        return message

    async def _record(
        self,
        actor: UserAccount,
        action: AuditAction,
        chat: SupportChat,
        before: dict[str, str | None],
        after: dict[str, str | None],
    ) -> None:
        """The action's audit row, in its transaction: a failure rolls the action back."""
        try:
            await self._audit.record_staff_action(
                actor.id, action, AuditEntity(AuditEntityType.SUPPORT_CHAT, chat.id), before, after
            )
        except ActorNotStaffError:
            await self._session.rollback()
            raise ForbiddenError from None

    async def _item(self, chat: SupportChat, viewer: UserAccount) -> SupportChatInboxItem:
        """The conversation as the inbox lists it, with the viewer's unread count."""
        names = await self._users.first_names(
            {
                user_id
                for user_id in (chat.pro_user_id, chat.assigned_agent_id, chat.closed_by_id)
                if user_id is not None
            }
        )
        unread = (await self._chats.unread_from_pro([chat.id], viewer.id)).get(chat.id, 0)
        return inbox_item(chat, names, unread)

    async def _message(self, message: SupportChatMessage) -> SupportChatStaffMessageOut:
        return staff_message_out(message, await self._users.first_names({message.sender_id}))


def _ensure_open(chat: SupportChat) -> None:
    if chat.status is SupportChatStatus.REQUESTED:
        raise SupportChatNotAcceptedError
    if chat.status is SupportChatStatus.CLOSED:
        raise SupportChatClosedError
