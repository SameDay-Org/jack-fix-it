import uuid
from datetime import date

from sqlalchemy import CheckConstraint, Date, ForeignKey, SmallInteger, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, IdTimestampsMixin


class ProFeeTier(IdTimestampsMixin, Base):
    """One pro's fee tier for one UTC month (#611): what the month's recompute (a later part)
    decided from the last 12 months of completed jobs and published reviews. One row per pro per
    month, never updated. Numbers and dates only (no PII), so an account deletion keeps it, like
    jobs and reviews.

    `tier_rate_bps` is the reduced rate that month earned, or NULL when none applied (the base
    rate, settings `platform_take_rate_bps`, applies). `rating_tenths` is the average rating in
    tenths (47 = 4.7), NULL with no rating."""

    __tablename__ = "pro_fee_tiers"
    __table_args__ = (
        # One row per pro and month. Its index, led by pro_id, also serves the foreign key and
        # the "latest row of a pro" read.
        UniqueConstraint("pro_id", "period_start"),
        CheckConstraint("EXTRACT(DAY FROM period_start) = 1", name="period_start_first_of_month"),
        CheckConstraint("jobs_completed >= 0", name="jobs_completed_not_negative"),
        CheckConstraint("rating_count >= 0", name="rating_count_not_negative"),
        CheckConstraint("rating_tenths BETWEEN 10 AND 50", name="rating_tenths_range"),
        CheckConstraint(
            "(rating_tenths IS NULL) = (rating_count = 0)", name="rating_matches_count"
        ),
        CheckConstraint("tier_rate_bps BETWEEN 0 AND 10000", name="tier_rate_bps_range"),
    )

    pro_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("pro_profiles.id"))
    # The first day of a UTC month.
    period_start: Mapped[date] = mapped_column(Date)
    jobs_completed: Mapped[int]
    rating_count: Mapped[int]
    rating_tenths: Mapped[int | None] = mapped_column(SmallInteger)
    tier_rate_bps: Mapped[int | None]
