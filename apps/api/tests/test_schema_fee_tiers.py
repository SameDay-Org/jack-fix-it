"""Schema of pro_fee_tiers and quotes.take_rate_bps (#611, part 1, ADR 0007)."""

import uuid
from datetime import date

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.fees.models import ProFeeTier
from app.modules.pros.models import ProProfile
from app.modules.quotes.models import Quote
from app.modules.settings.repository import SettingRepository
from app.modules.users.models import User, UserRole
from tests.test_opportunities_api import T0, build_world, dispatch, make_request
from tests.test_schema_core import assert_rejected

JAN = date(2027, 1, 1)
DECIDED_TABLE = [
    {"min_jobs": 10, "min_rating_tenths": 45, "rate_bps": 1200},
    {"min_jobs": 25, "min_rating_tenths": 47, "rate_bps": 1000},
    {"min_jobs": 50, "min_rating_tenths": 48, "rate_bps": 800},
    {"min_jobs": 100, "min_rating_tenths": 49, "rate_bps": 500},
]


@pytest.fixture
async def pro_id(db_session: AsyncSession) -> uuid.UUID:
    user = User(email=f"pro-{uuid.uuid4().hex[:8]}@x.com", password_hash="x", role=UserRole.PRO)
    db_session.add(user)
    await db_session.flush()
    profile = ProProfile(user_id=user.id)
    db_session.add(profile)
    await db_session.flush()
    return profile.id


def tier(pro_id: uuid.UUID, **overrides: object) -> ProFeeTier:
    values: dict[str, object] = {
        "pro_id": pro_id,
        "period_start": JAN,
        "jobs_completed": 12,
        "rating_count": 3,
        "rating_tenths": 47,
        "tier_rate_bps": 1200,
    }
    return ProFeeTier(**{**values, **overrides})


async def test_one_row_per_pro_and_period(db_session: AsyncSession, pro_id: uuid.UUID) -> None:
    db_session.add(tier(pro_id))
    await db_session.flush()

    await assert_rejected(db_session, tier(pro_id))
    # Another month is another row.
    db_session.add(tier(pro_id, period_start=date(2027, 2, 1)))
    await db_session.flush()


async def test_period_start_is_a_first_of_month(
    db_session: AsyncSession, pro_id: uuid.UUID
) -> None:
    await assert_rejected(db_session, tier(pro_id, period_start=date(2027, 1, 2)))
    await assert_rejected(db_session, tier(pro_id, period_start=date(2027, 1, 31)))

    db_session.add(tier(pro_id, period_start=date(2027, 1, 1)))
    await db_session.flush()


@pytest.mark.parametrize(
    "bad", [{"rating_tenths": 9}, {"rating_tenths": 51}, {"rating_tenths": None, "rating_count": 3}]
)
async def test_rating_bounds_and_matches_count(
    db_session: AsyncSession, pro_id: uuid.UUID, bad: dict[str, object]
) -> None:
    await assert_rejected(db_session, tier(pro_id, **bad))


@pytest.mark.parametrize(
    "good",
    [
        {"rating_tenths": None, "rating_count": 0},
        {"rating_tenths": 47, "rating_count": 3},
        {"rating_tenths": 10},
        {"rating_tenths": 50},
    ],
)
async def test_rating_values_that_are_accepted(
    db_session: AsyncSession, pro_id: uuid.UUID, good: dict[str, object]
) -> None:
    db_session.add(tier(pro_id, **good))
    await db_session.flush()


async def test_a_rating_with_no_ratings_is_refused(
    db_session: AsyncSession, pro_id: uuid.UUID
) -> None:
    await assert_rejected(db_session, tier(pro_id, rating_tenths=47, rating_count=0))


@pytest.mark.parametrize(
    "bad", [{"jobs_completed": -1}, {"rating_count": -1, "rating_tenths": None}]
)
async def test_counts_are_not_negative(
    db_session: AsyncSession, pro_id: uuid.UUID, bad: dict[str, object]
) -> None:
    await assert_rejected(db_session, tier(pro_id, **bad))


@pytest.mark.parametrize("bad", [-1, 10_001])
async def test_tier_rate_bounds_refuse(
    db_session: AsyncSession, pro_id: uuid.UUID, bad: int
) -> None:
    await assert_rejected(db_session, tier(pro_id, tier_rate_bps=bad))


@pytest.mark.parametrize("good", [0, None, 10_000])
async def test_tier_rate_bounds_accept(
    db_session: AsyncSession, pro_id: uuid.UUID, good: int | None
) -> None:
    db_session.add(tier(pro_id, tier_rate_bps=good))
    await db_session.flush()


async def test_quote_take_rate_is_nullable_and_bounded(db_session: AsyncSession) -> None:
    world = await build_world(db_session)
    quotes: list[Quote] = []
    for rate in (None, 0, 10_000):
        request_id = await make_request(db_session, world)
        await dispatch(db_session, request_id, world.me)
        quote = Quote(
            request_id=request_id,
            pro_id=world.me.profile_id,
            amount_cents=1000,
            scope="Fix it",
            duration_minutes=60,
            proposed_start_at=T0,
            expires_at=T0,
            take_rate_bps=rate,
        )
        db_session.add(quote)
        await db_session.flush()
        quotes.append(quote)
    assert [q.take_rate_bps for q in quotes] == [None, 0, 10_000]

    request_id = await make_request(db_session, world)
    await assert_rejected(
        db_session,
        Quote(
            request_id=request_id,
            pro_id=world.me.profile_id,
            amount_cents=1000,
            scope="Fix it",
            duration_minutes=60,
            proposed_start_at=T0,
            expires_at=T0,
            take_rate_bps=10_001,
        ),
    )


async def test_seeded_settings(db_session: AsyncSession) -> None:
    settings = SettingRepository(db_session)

    switch = await settings.get("platform_fee_tiers_enabled")
    table = await settings.get("platform_fee_tiers")

    assert switch is not None
    assert switch.value is False
    assert table is not None
    assert table.value == DECIDED_TABLE
