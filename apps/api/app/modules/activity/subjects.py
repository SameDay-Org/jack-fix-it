"""What the rows of a page of the audit log are about, and who did them (#727).

A row holds ids only (audit.types.AuditEntry). Each fact comes from the module that owns it, by
the ids of the whole page at once: at most eight statements whatever the page holds, and none
for a kind of row the page has none of. Nothing here joins another module's table (ADR 0003).

An id may match nothing: `entity_id` has no foreign key, a deleted pro's documents are gone, and
a refused repair records the id its operator typed. That fact is then null and the row is
listed all the same.
"""

import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.schemas import (
    ActivityAccount,
    ActivityDispute,
    ActivityPro,
    ActivityRequest,
    ActivitySubject,
)
from app.modules.audit.types import AuditEntityType, AuditEntry
from app.modules.disputes.outcomes import DisputeOutcome, outcomes_by_dispute
from app.modules.jobs.service import JobDisputes
from app.modules.pros.service import ProCard, ProService
from app.modules.requests.service import CustomerRequestReader
from app.modules.support.service import TicketSubject, ticket_subjects
from app.modules.support_chat.inbox import chat_pros
from app.modules.users.service import UserService
from app.modules.users.types import NamedAccount


@dataclass(frozen=True)
class Subjects:
    """The facts of one page's rows, by the ids the rows hold."""

    pros: Mapping[uuid.UUID, ProCard]
    disputes: Mapping[uuid.UUID, tuple[uuid.UUID, DisputeOutcome]]
    tickets: Mapping[uuid.UUID, TicketSubject]
    chat_pros: Mapping[uuid.UUID, uuid.UUID]
    job_requests: Mapping[uuid.UUID, uuid.UUID]
    request_codes: Mapping[uuid.UUID, str]
    accounts: Mapping[uuid.UUID, NamedAccount]

    def of(self, entry: AuditEntry) -> ActivitySubject:
        dispute = ticket = job_id = request_id = account_id = None
        match entry.entity_type:
            case AuditEntityType.DISPUTE:
                job_id, dispute = self.disputes.get(entry.entity_id, (None, None))
            case AuditEntityType.SUPPORT_TICKET:
                ticket = self.tickets.get(entry.entity_id)
                job_id = None if ticket is None else ticket.job_id
            case AuditEntityType.JOB:
                job_id = entry.entity_id
            case AuditEntityType.SERVICE_REQUEST:
                request_id = entry.entity_id
            case AuditEntityType.SUPPORT_CHAT:
                account_id = self.chat_pros.get(entry.entity_id)
            case AuditEntityType.USER:
                account_id = entry.entity_id
        if job_id is not None:
            request_id = self.job_requests.get(job_id)
        return ActivitySubject(
            pro=self._pro(_pro_of(entry)),
            request=self._request(request_id),
            dispute=None
            if dispute is None
            else ActivityDispute(
                status=dispute.status,
                resolution=dispute.resolution,
                customer_refund_cents=dispute.customer_refund_cents,
                pro_release_cents=dispute.pro_release_cents,
            ),
            ticket_topic=None if ticket is None else ticket.topic,
            account=self.account(account_id),
        )

    def account(self, user_id: uuid.UUID | None) -> ActivityAccount | None:
        """An account by its id; None for no id, and for one that names nobody."""
        account = None if user_id is None else self.accounts.get(user_id)
        if user_id is None or account is None:
            return None
        return ActivityAccount(
            id=user_id, name=account.name, role=account.role, deleted=account.deleted
        )

    def _pro(self, pro_id: uuid.UUID | None) -> ActivityPro | None:
        card = None if pro_id is None else self.pros.get(pro_id)
        if card is None:
            return None
        return ActivityPro(id=card.pro_id, name=card.name, deleted=card.deleted)

    def _request(self, request_id: uuid.UUID | None) -> ActivityRequest | None:
        code = None if request_id is None else self.request_codes.get(request_id)
        if request_id is None or code is None:
            return None
        return ActivityRequest(id=request_id, code=code)


async def read_subjects(
    session: AsyncSession, entries: Sequence[AuditEntry], *, actors: bool
) -> Subjects:
    """The facts of these rows; with `actors`, also the accounts that wrote them."""
    ids: defaultdict[str, set[uuid.UUID]] = defaultdict(set)
    for entry in entries:
        ids[entry.entity_type].add(entry.entity_id)
    pros = ProService(session)
    disputes = await outcomes_by_dispute(session, ids[AuditEntityType.DISPUTE])
    tickets = await ticket_subjects(session, ids[AuditEntityType.SUPPORT_TICKET])
    pros_of_chats = await chat_pros(session, ids[AuditEntityType.SUPPORT_CHAT])
    jobs = await JobDisputes(session, pros).read_many(
        ids[AuditEntityType.JOB]
        | {job_id for job_id, _ in disputes.values()}
        | {ticket.job_id for ticket in tickets.values() if ticket.job_id is not None}
    )
    job_requests = {job_id: job.request_id for job_id, job in jobs.items()}
    written_by = {entry.actor_user_id for entry in entries if actors and entry.actor_user_id}
    return Subjects(
        pros=await pros.cards({pro_id for entry in entries if (pro_id := _pro_of(entry))}),
        disputes=disputes,
        tickets=tickets,
        chat_pros=pros_of_chats,
        job_requests=job_requests,
        request_codes=await CustomerRequestReader(session).public_codes(
            ids[AuditEntityType.SERVICE_REQUEST] | set(job_requests.values())
        ),
        accounts=await UserService(session).named_accounts(
            ids[AuditEntityType.USER] | set(pros_of_chats.values()) | written_by
        ),
    )


def _pro_of(entry: AuditEntry) -> uuid.UUID | None:
    """The profile a row is about: its own, or the one it names (a document's, or the pro a
    request was given to)."""
    if entry.entity_type == AuditEntityType.PRO_PROFILE:
        return entry.entity_id
    return entry.pro_id
