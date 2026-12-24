"""The support tickets' part of an account deletion (#97): a ticket stays (staff's record of
it, its status and topic), but its message, stored as typed, is replaced, and the fingerprint
of the body that came with it goes. The replies staff sent on those tickets (#775) are text
written to that person, often quoting the message: they are deleted. So are the person's own
email answers (#878), and each ticket's reply token is cleared, so an answer that arrives later
matches no ticket and is dropped."""

import uuid

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.support.models import SupportTicket
from app.modules.support.repository import SupportInboundRepository, SupportReplyRepository
from app.modules.users.types import ERASED_TEXT


async def erase_messages(session: AsyncSession, user_id: uuid.UUID) -> int:
    """Replaces the message of every ticket of the user, clears its reply token, and deletes
    the replies and the email answers on them; how many messages.

    The tickets come FIRST, on purpose (#818): a staff reply holds its ticket's row lock from
    before its insert to its commit, so this UPDATE waits for a reply in flight, and the DELETE
    that follows (a new statement, which reads what has committed by then) finds it. Deleting the
    replies first would read the table while that reply is still uncommitted and miss it.
    An email answer being stored (#878) holds its ticket's row lock the same way, from before
    its insert to its commit: this UPDATE waits for it and the DELETE below finds it; one that
    comes after waits for this transaction and then finds the token gone."""
    result = await session.execute(
        update(SupportTicket)
        .where(SupportTicket.user_id == user_id)
        .values(
            message=ERASED_TEXT,
            idempotency_key=None,
            idempotency_fingerprint=None,
            reply_token=None,
        )
        .execution_options(synchronize_session=False)
    )
    await SupportReplyRepository(session).delete_of_writer(user_id)
    await SupportInboundRepository(session).delete_of_writer(user_id)
    return int(result.rowcount)  # type: ignore[attr-defined]  # CursorResult of a write
