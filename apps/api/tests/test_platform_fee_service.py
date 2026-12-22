"""PlatformFeeService.rate_for: the rate one pro is charged at now (#611, part 1)."""

import uuid
from datetime import UTC, date, datetime

import pytest
from pydantic import JsonValue
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.fees.models import ProFeeTier
from app.modules.fees.service import PlatformFeeService, period_start, previous_period
from app.modules.pros.models import ProProfile
from app.modules.settings.errors import SettingMalformedError
from app.modules.settings.models import Setting
from app.modules.settings.service import PLATFORM_FEE_TIERS_ENABLED, PLATFORM_TAKE_RATE_BPS
from app.modules.users.models import User, UserRole

MID_JANUARY = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)
JAN, DEC, NOV = date(2027, 1, 1), date(2026, 12, 1), date(2026, 11, 1)


async def put(session: AsyncSession, key: str, value: JsonValue) -> None:
    await session.execute(delete(Setting).where(Setting.key == key))
    session.add(Setting(key=key, value=value))
    await session.flush()


async def make_pro(session: AsyncSession) -> uuid.UUID:
    user = User(email=f"pro-{uuid.uuid4().hex[:8]}@x.com", password_hash="x", role=UserRole.PRO)
    session.add(user)
    await session.flush()
    profile = ProProfile(user_id=user.id)
    session.add(profile)
    await session.flush()
    return profile.id


async def add_tier(
    session: AsyncSession, pro_id: uuid.UUID, period: date, rate: int | None
) -> None:
    session.add(
        ProFeeTier(
            pro_id=pro_id,
            period_start=period,
            jobs_completed=12,
            rating_count=3,
            rating_tenths=47,
            tier_rate_bps=rate,
        )
    )
    await session.flush()


async def rate(session: AsyncSession, pro_id: uuid.UUID, now: datetime = MID_JANUARY) -> int:
    return await PlatformFeeService(session, clock=lambda: now).rate_for(pro_id)


async def set_override(session: AsyncSession, pro_id: uuid.UUID, bps: int | None) -> None:
    """A statement that leaves an entity the session already holds as it was (as a commit of
    another session would): what a later staff route does."""
    await session.execute(
        update(ProProfile)
        .where(ProProfile.id == pro_id)
        .values(fee_override_bps=bps)
        .execution_options(synchronize_session=False)
    )


@pytest.fixture
async def pro_id(db_session: AsyncSession) -> uuid.UUID:
    """A pro, the base rate absent (the default 1500) and the switch ON: tests turn it off."""
    await db_session.execute(delete(Setting).where(Setting.key == PLATFORM_TAKE_RATE_BPS))
    await put(db_session, PLATFORM_FEE_TIERS_ENABLED, True)
    return await make_pro(db_session)


async def test_switch_off_ignores_tier_rows(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    await add_tier(db_session, pro_id, JAN, 1000)
    await put(db_session, PLATFORM_FEE_TIERS_ENABLED, False)

    assert await rate(db_session, pro_id) == 1500


async def test_no_row_is_base(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    assert await rate(db_session, pro_id) == 1500


async def test_current_period_row_applies(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    await add_tier(db_session, pro_id, JAN, 1200)

    assert await rate(db_session, pro_id) == 1200


async def test_null_tier_is_base(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    await add_tier(db_session, pro_id, JAN, None)

    assert await rate(db_session, pro_id) == 1500


async def test_previous_period_row_applies(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    await add_tier(db_session, pro_id, DEC, 1000)

    assert await rate(db_session, pro_id) == 1000


async def test_the_current_row_wins_over_the_previous_one(
    db_session: AsyncSession, pro_id: uuid.UUID
) -> None:
    await add_tier(db_session, pro_id, DEC, 1000)
    await add_tier(db_session, pro_id, JAN, 1200)

    assert await rate(db_session, pro_id) == 1200


async def test_a_current_row_without_a_tier_is_base_even_with_an_earlier_tier(
    db_session: AsyncSession, pro_id: uuid.UUID
) -> None:
    """A rating drop moves the pro back: the newest row says no tier, an old one never revives."""
    await add_tier(db_session, pro_id, DEC, 1000)
    await add_tier(db_session, pro_id, JAN, None)

    assert await rate(db_session, pro_id) == 1500


async def test_older_row_is_ignored(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    await add_tier(db_session, pro_id, NOV, 1000)

    assert await rate(db_session, pro_id) == 1500


async def test_tier_never_above_base(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    await add_tier(db_session, pro_id, JAN, 1200)
    await put(db_session, PLATFORM_TAKE_RATE_BPS, 1000)

    assert await rate(db_session, pro_id) == 1000


async def test_other_pros_row_never_applies(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    other = await make_pro(db_session)
    await add_tier(db_session, other, JAN, 500)

    assert await rate(db_session, pro_id) == 1500
    assert await rate(db_session, other) == 500


@pytest.mark.parametrize("switch", [True, False])
async def test_malformed_base_raises_switch_on_and_off(
    db_session: AsyncSession, pro_id: uuid.UUID, switch: bool
) -> None:
    await put(db_session, PLATFORM_FEE_TIERS_ENABLED, switch)
    await put(db_session, PLATFORM_TAKE_RATE_BPS, "1500")

    with pytest.raises(SettingMalformedError):
        await rate(db_session, pro_id)


async def test_the_turn_of_a_month_in_utc(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    await add_tier(db_session, pro_id, DEC, 1000)
    last_second = datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)
    first_second = datetime(2027, 1, 1, 0, 0, 0, tzinfo=UTC)
    after_a_month = datetime(2027, 2, 1, 0, 0, 0, tzinfo=UTC)

    assert await rate(db_session, pro_id, last_second) == 1000  # December is still current
    assert await rate(db_session, pro_id, first_second) == 1000  # January: December is previous
    assert await rate(db_session, pro_id, after_a_month) == 1500  # February: two months old


def test_periods() -> None:
    assert period_start(date(2027, 1, 31)) == JAN
    assert period_start(JAN) == JAN
    assert previous_period(JAN) == DEC
    assert previous_period(date(2027, 3, 1)) == date(2027, 2, 1)
    assert previous_period(date(2027, 3, 15)) == date(2027, 2, 1)


# The pro's fee override (#715) comes first


@pytest.mark.parametrize("switch", [True, False])
async def test_override_applies_with_tiers_on_or_off(
    db_session: AsyncSession, pro_id: uuid.UUID, switch: bool
) -> None:
    await put(db_session, PLATFORM_FEE_TIERS_ENABLED, switch)
    await set_override(db_session, pro_id, 1000)

    assert await rate(db_session, pro_id) == 1000


async def test_override_beats_the_tier(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    await add_tier(db_session, pro_id, JAN, 800)
    await set_override(db_session, pro_id, 1200)

    assert await rate(db_session, pro_id) == 1200


async def test_override_is_not_clamped_to_the_base(
    db_session: AsyncSession, pro_id: uuid.UUID
) -> None:
    """An override above the base (an admin's 2000 while the base is 1500) applies as stored,
    unlike a tier."""
    await set_override(db_session, pro_id, 2000)

    assert await rate(db_session, pro_id) == 2000


async def test_zero_override_is_zero(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    """A rate of 0 is a rate, not "none": the base and the tier do not take over."""
    await add_tier(db_session, pro_id, JAN, 800)
    await set_override(db_session, pro_id, 0)

    assert await rate(db_session, pro_id) == 0


async def test_a_null_override_changes_nothing(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    await add_tier(db_session, pro_id, JAN, 1200)
    await set_override(db_session, pro_id, None)

    assert await rate(db_session, pro_id) == 1200


async def test_other_pros_override_never_applies(
    db_session: AsyncSession, pro_id: uuid.UUID
) -> None:
    other = await make_pro(db_session)
    await set_override(db_session, pro_id, 1000)

    assert await rate(db_session, pro_id) == 1000
    assert await rate(db_session, other) == 1500


async def test_an_unknown_pro_has_no_override(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    assert await rate(db_session, uuid.uuid4()) == 1500


@pytest.mark.parametrize("switch", [True, False])
async def test_malformed_base_raises_even_with_an_override(
    db_session: AsyncSession, pro_id: uuid.UUID, switch: bool
) -> None:
    """The base is read first: one failure mode for everyone, a broken setting never hidden."""
    await put(db_session, PLATFORM_FEE_TIERS_ENABLED, switch)
    await put(db_session, PLATFORM_TAKE_RATE_BPS, "1500")
    await set_override(db_session, pro_id, 1000)

    with pytest.raises(SettingMalformedError):
        await rate(db_session, pro_id)


async def test_override_read_is_fresh(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    """The profile is loaded (as a payment or a quote does) and its column then changed by a
    statement: the answer is the new value, not the one the session already holds."""
    profile = await db_session.get(ProProfile, pro_id)
    assert profile is not None
    assert profile.fee_override_bps is None
    assert await rate(db_session, pro_id) == 1500

    await set_override(db_session, pro_id, 900)

    assert await rate(db_session, pro_id) == 900
    assert profile.fee_override_bps is None  # the entity still holds the old value
