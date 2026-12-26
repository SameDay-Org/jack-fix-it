"""A job's dispute as other modules read its outcome (#472, #488; ADR 0003): whether it is
open or resolved, how, and the split an admin decided; and what one admin decided in all
(#727). A leaf: it imports the disputes module's own repository only, so the jobs and requests
modules can read it without a cycle."""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.disputes.models import DisputeResolution as DisputeResolution
from app.modules.disputes.models import DisputeStatus as DisputeStatus
from app.modules.disputes.repository import DisputeRepository


@dataclass(frozen=True)
class DisputeOutcome:
    """A job's dispute: its status, and once resolved how (released, partial_release,
    refunded) with the parts decided. Plain values."""

    status: DisputeStatus
    resolution: DisputeResolution | None
    pro_release_cents: int | None
    customer_refund_cents: int | None

    @property
    def resolved(self) -> bool:
        return self.status is DisputeStatus.RESOLVED


async def dispute_outcomes(
    session: AsyncSession, job_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, DisputeOutcome]:
    """The dispute of each job among `job_ids` that has one (one per job), by job, in one
    statement; jobs without a dispute are left out."""
    rows = await DisputeRepository(session).outcomes_of_jobs(job_ids)
    return {
        job_id: DisputeOutcome(status, resolution, pro_release, customer_refund)
        for job_id, status, resolution, pro_release, customer_refund in rows
    }


async def outcomes_by_dispute(
    session: AsyncSession, dispute_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, tuple[uuid.UUID, DisputeOutcome]]:
    """The job and the outcome, as they stand now, of each dispute among `dispute_ids`, by the
    dispute's id, in one statement (#727: what a row of the audit log is about); an unknown id
    is left out."""
    rows = await DisputeRepository(session).outcomes(dispute_ids)
    return {
        dispute_id: (job_id, DisputeOutcome(status, resolution, pro_release, customer_refund))
        for dispute_id, job_id, status, resolution, pro_release, customer_refund in rows
    }


@dataclass(frozen=True)
class DecidedCents:
    """What an admin's decisions on disputes gave back to customers and released to pros."""

    refunded: int
    released: int


async def decided_cents(
    session: AsyncSession,
    admin_id: uuid.UUID,
    start: ColumnElement[datetime] | None,
    end: ColumnElement[datetime] | None,
) -> DecidedCents:
    """The refunds and the releases of the disputes `admin_id` resolved from `start` on and
    before `end` (None: no bound), in one statement (#727). As decided on the dispute, whatever
    Stripe has paid since."""
    refunded, released = await DisputeRepository(session).decided_by(admin_id, start, end)
    return DecidedCents(refunded=refunded, released=released)
