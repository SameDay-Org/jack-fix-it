"""The disputes' part of an account deletion (#97): an open dispute blocks it. Disputes are
kept untouched; the parties are anonymised in place. Both sides' text is stored with its contacts
masked, and since #984 so is the admin's note: one written before may hold a contact, which no
read shows (staff.py)."""

import uuid

from sqlalchemy import Select, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.disputes.models import Dispute, DisputeStatus


async def has_open_dispute(session: AsyncSession, job_ids: Select[uuid.UUID]) -> bool:
    """Whether one of these jobs (jobs.erasure's statement) has an open dispute."""
    statement = select(
        exists().where(Dispute.job_id.in_(job_ids), Dispute.status == DisputeStatus.OPEN)
    )
    return bool(await session.scalar(statement))
