"""The platform's fee rate for one pro (#611, part 1; the override #715).

`PlatformFeeService.rate_for(pro_id)` is the one answer to "what rate does this pro pay now":
the opportunity preview and the quote both ask it, and the quote stores the answer when it is
created, so a later change (a tier, a setting, staff) never changes the fee of a quote. One
between the preview and the quote refuses it when the app sent the rate it showed (#884,
quotes/service.py). The payment uses the quote's stored rate; only a legacy quote without one
reads the setting.

- The pro's fee override (`pro_profiles.fee_override_bps`, set by staff, NULL for none) comes
  FIRST: when there is one it is the rate, whatever the switch and the tiers say, and it is
  never clamped to the base (it may be above it). Zero is a rate, not "none".
- Switch off (settings `platform_fee_tiers_enabled`, false unless an admin turns it on): the
  flat `platform_take_rate_bps`, whatever tier rows exist.
- Switch on: the pro's tier row for the current UTC month, else the previous month's (the hours
  of a new month before the recompute has run); an older row never counts. No row, or a row
  without a reduced rate, is the base rate. A tier never raises a fee above the base.

A malformed base rate raises SettingMalformedError (503 not_configured) with the switch on or
off, and for a pro with an override too: the base is read first, so a broken setting is never
hidden. Money is integer basis points only; the split is app.money.split_amount. This module
reaches settings and the pro's profile through their services and has its own repository
(ADR 0003).
"""

import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.fees.repository import FeeTierRepository
from app.modules.pros.service import ProService
from app.modules.settings.service import SettingsService


def utc_now() -> datetime:
    return datetime.now(UTC)


def period_start(day: date) -> date:
    """The first day of the UTC month `day` is in."""
    return day.replace(day=1)


def previous_period(period: date) -> date:
    """The first day of the month before the one `period` starts."""
    first = period_start(period)
    return date(first.year - 1, 12, 1) if first.month == 1 else date(first.year, first.month - 1, 1)


class PlatformFeeService:
    def __init__(self, session: AsyncSession, clock: Callable[[], datetime] = utc_now) -> None:
        self._settings = SettingsService(session)
        self._tiers = FeeTierRepository(session)
        self._pros = ProService(session)
        self._clock = clock

    async def rate_for(self, pro_id: uuid.UUID) -> int:
        """The rate, in basis points, a quote of this pro is charged at now."""
        base = await self._settings.platform_take_rate_bps()  # raises when malformed, always
        override = await self._pros.fee_override_bps(pro_id)
        if override is not None:  # 0 is a rate
            return override
        if not await self._settings.platform_fee_tiers_enabled():
            return base
        current = period_start(self._clock().astimezone(UTC).date())
        row = await self._tiers.current_tier(pro_id, [current, previous_period(current)])
        if row is None or row.tier_rate_bps is None:
            return base
        return min(base, row.tier_rate_bps)
