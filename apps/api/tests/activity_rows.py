"""Rows of the audit log, and the things they are about, for the tests of the admins' reads of it
(#727). A row is inserted with its own time: one written through the services has the clock's, and
the log refuses an UPDATE."""

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final

import httpx
import pytest
from sqlalchemy import null, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLog
from app.modules.audit.types import AuditAction, AuditEntityType, AuditValue
from app.modules.disputes.models import Dispute, DisputeReason, DisputeResolution, DisputeStatus
from app.modules.jobs.models import Job
from app.modules.requests.models import ServiceRequest
from app.modules.support.models import SupportTicket, TicketRole, TicketTopic
from app.modules.support_chat.models import SupportChat
from app.modules.users.models import User
from tests.job_world import JobWorld, Party, build_world
from tests.log_fields import log_fields

# Not the default zone (America/New_York): the tests prove the days are read in the setting's.
ZONE: Final = "America/Chicago"
NOON: Final = datetime(2031, 4, 20, 17, 0, tzinfo=UTC)
AGENT_LAST: Final = "Agentlastzq"
DISPUTE_TEXT: Final = "zq727 the sink still leaks"
TICKET_TEXT: Final = "zq727 call me on 305 555 0188"
CHAT_SUBJECT: Final = "zq727 where is my payout"
NOTE_PHONE: Final = "305 555 0142"
NOTE_EMAIL: Final = "noted-zq727@leak.example"
# Staff's own words: the log keeps them as typed, and the lists show NOTE_SHOWN.
RESOLUTION_NOTE: Final = f"zq727 called {NOTE_PHONE} and wrote to {NOTE_EMAIL}: agreed"
NOTE_SHOWN: Final = "zq727 called ••• and wrote to •••: agreed"
VISITOR_NAME: Final = "Visitor Zqname"
VISITOR_EMAIL: Final = "visitor-zq727@leak.example"
ADMIN_LAST: Final = "Vancezq"
AGENT_NAME: Final = "Eva A."
ADMIN_NAME: Final = "Omar V."


async def build_staffed_world(session: AsyncSession) -> JobWorld:
    world = await build_world(session)
    for party, first, last in ((world.agent, "Eva", AGENT_LAST), (world.admin, "Omar", ADMIN_LAST)):
        await session.execute(
            update(User).where(User.id == party.id).values(first_name=first, last_name=last)
        )
    return world


async def wrote(
    session: AsyncSession,
    actor: Party | None,
    action: AuditAction | str,
    entity_type: AuditEntityType = AuditEntityType.SERVICE_REQUEST,
    entity_id: uuid.UUID | None = None,
    *,
    at: datetime = NOON,
    after: Mapping[str, AuditValue] | None = None,
    reason: str | None = None,
    row_id: uuid.UUID | None = None,
    numbered: bool = True,
) -> str:
    """One row as `actor` (None: the system) would have written it at `at`; its id as the API
    answers it. Without an `entity_id` it is about nothing that exists. The database gives it the
    next number of the log, or none with `numbered` False: a row from before the numbers (#981)."""
    row = AuditLog(
        id=row_id or uuid.uuid4(),
        actor_user_id=None if actor is None else actor.id,
        action=str(action),
        entity_type=entity_type.value,
        entity_id=entity_id or uuid.uuid4(),
        before={"idempotency_key": "zq727-before"},
        after={"stripe_refund_id": "re_zq727after", **(after or {})},
        reason=reason,
        created_at=at,
    )
    if not numbered:
        row.written_order = null()  # a None would be left to the column's default
    session.add(row)
    await session.flush()
    return str(row.id)


async def code_of(session: AsyncSession, request_id: uuid.UUID) -> str:
    return (
        await session.scalars(
            select(ServiceRequest.public_code).where(ServiceRequest.id == request_id)
        )
    ).one()


async def add_dispute(
    session: AsyncSession,
    job: Job,
    *,
    by: Party | None = None,
    resolution: DisputeResolution = DisputeResolution.PARTIAL_RELEASE,
    refund: int = 0,
    release: int = 0,
    at: datetime = NOON,
) -> uuid.UUID:
    """The job's dispute: open, or resolved `by` a staff member at `at` with this split."""
    decided: dict[str, Any] = {}
    if by is not None:
        decided = {
            "status": DisputeStatus.RESOLVED,
            "resolution": resolution,
            "resolved_by": by.id,
            "resolved_at": at,
            "resolution_note": RESOLUTION_NOTE,
            "customer_refund_cents": refund,
            "pro_release_cents": release,
        }
    dispute = Dispute(
        job_id=job.id,
        opened_by=job.customer_id,
        reason_code=DisputeReason.POOR_QUALITY,
        description=DISPUTE_TEXT,
        **decided,
    )
    session.add(dispute)
    await session.flush()
    return dispute.id


async def add_ticket(
    session: AsyncSession, topic: TicketTopic, *, job: Job | None = None
) -> uuid.UUID:
    """A ticket of the job's customer about it, or a visitor's with no account."""
    writer: dict[str, Any] = (
        {"role": TicketRole.VISITOR, "contact_name": VISITOR_NAME, "contact_email": VISITOR_EMAIL}
        if job is None
        else {"role": TicketRole.CUSTOMER, "user_id": job.customer_id, "job_id": job.id}
    )
    ticket = SupportTicket(topic=topic, message=TICKET_TEXT, **writer)
    session.add(ticket)
    await session.flush()
    return ticket.id


async def add_chat(session: AsyncSession, pro: Party) -> uuid.UUID:
    chat = SupportChat(pro_user_id=pro.id, subject=CHAT_SUBJECT)
    session.add(chat)
    await session.flush()
    return chat.id


async def read(client: httpx.AsyncClient, reader: Party, path: str, **query: Any) -> dict[str, Any]:
    response = await client.get(path, params=query, headers=reader.headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def read_all(
    client: httpx.AsyncClient, reader: Party, path: str, cursor: str | None = None, **query: Any
) -> list[dict[str, Any]]:
    """Every item, page after page, from `cursor` on. A page that leads to one already read
    fails: the pages would never end."""
    items: list[dict[str, Any]] = []
    followed: set[str] = set()
    while True:
        page = await read(client, reader, path, **query, **({"cursor": cursor} if cursor else {}))
        items += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return items
        assert cursor not in followed
        followed.add(cursor)


def read_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    """What each read of the log left in the application's own log, whole."""
    fixed = {"level", "logger", "message", "request_id"}
    return [
        {name: value for name, value in log_fields(record).items() if name not in fixed}
        for record in caplog.records
        if record.getMessage() == "audit_log_read"
    ]
