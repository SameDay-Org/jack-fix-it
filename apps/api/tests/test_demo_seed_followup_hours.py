"""#786: the demo seed's "due later today" follow-up is listed whatever the hour the seed runs.

The page lists what is due by the end of the business day. The seed once set the follow-up at
least five minutes ahead of now, which from 23:55 is tomorrow: the page then showed one item,
not two, and the whole-run test failed on a run that started at 23:55. Here the clock is frozen
(the ops clock seam, nothing sleeps) at the hours around the midnight, and the follow-up is made
through the API exactly as the seed makes it."""

import sys
from datetime import UTC, date, datetime, time, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tests.job_world import JobWorld
from tests.test_ops_actions_api import (
    FOLLOWUPS,
    Clock,
    act,
    queued_request,
)
from tests.test_ops_actions_api import (
    clock as clock,
)
from tests.test_ops_actions_api import (
    settings as settings,
)
from tests.test_ops_queue_api import racers as racers
from tests.test_ops_queue_api import storage as storage
from tests.test_ops_queue_api import world as world

DEMO_DIR = Path(__file__).resolve().parents[3] / "scripts" / "demo"
# The demo scripts are tooling outside apps/api: their folder is the import root.
sys.path.insert(0, str(DEMO_DIR))

from demo_seed.scenes import followup_due_today  # noqa: E402

# New York (the ops fixtures'' BUSINESS_TIME_ZONE) on the days below, after the 2 a.m. switch to
# daylight time on 9 March 2031: UTC-4. A fixed offset, so no tz database is needed here.
ZONE = timezone(timedelta(hours=-4))
# An ordinary day, and the one New York moves to daylight time (23 hours long).
ORDINARY = date(2031, 3, 12)
SPRING_FORWARD = date(2031, 3, 9)
OVERDUE_NOTE = "overdue"
TODAY_NOTE = "later today"


def at(day: date, hour: int, minute: int, second: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute, second), ZONE).astimezone(UTC)


def midnight_after(moment: datetime) -> datetime:
    """The business midnight that ends `moment`'s day."""
    day = moment.astimezone(ZONE).date()
    return datetime.combine(day + timedelta(days=1), time(0), ZONE).astimezone(UTC)


# (when the seed runs, whether the follow-up is still due by that night)
CASES = [
    pytest.param(at(ORDINARY, 0, 5), True, id="00:05"),
    pytest.param(at(ORDINARY, 22, 30), True, id="22:30"),
    pytest.param(at(ORDINARY, 23, 30), True, id="23:30"),
    pytest.param(at(ORDINARY, 23, 54), True, id="23:54"),
    pytest.param(at(ORDINARY, 23, 55), True, id="23:55 (the failed CI run)"),
    pytest.param(at(ORDINARY, 23, 58), True, id="23:58"),
    # The exact cutoff: the clamped due time (23:59:00) is kept while it is still 30 seconds
    # ahead, up to 23:58:30 inclusive; from the first instant after it, the last 90 seconds,
    # the follow-up falls due tomorrow.
    pytest.param(at(ORDINARY, 23, 58, 30), True, id="23:58:30 (last moment of the day's due time)"),
    pytest.param(
        at(ORDINARY, 23, 58, 30) + timedelta(microseconds=1),
        False,
        id="23:58:30.000001 (first moment of the fallback)",
    ),
    pytest.param(at(ORDINARY, 23, 59), False, id="23:59 (the day's last minute)"),
    pytest.param(at(SPRING_FORWARD, 23, 30), True, id="23:30 on a 23-hour day"),
    pytest.param(at(SPRING_FORWARD, 23, 55), True, id="23:55 on a 23-hour day"),
]


@pytest.mark.parametrize(("moment", "tonight"), CASES)
def test_the_follow_up_is_due_ahead_and_by_midnight_unless_the_day_is_over(
    moment: datetime, tonight: bool
) -> None:
    midnight = midnight_after(moment)

    due = followup_due_today(moment, midnight)

    assert due >= moment + timedelta(seconds=30)  # exactly 30 s at the cutoff
    assert (due < midnight) is tonight


@pytest.mark.parametrize(("moment", "tonight"), CASES)
async def test_the_follow_ups_page_and_badge_at_every_hour(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    clock: Clock,
    moment: datetime,
    tonight: bool,
) -> None:
    """The overdue follow-up (set four hours earlier, due two hours ago) and the one the seed
    makes at `moment`: both listed and counted, or only the overdue one when the day is over."""
    request_id = await queued_request(db_session, world)
    clock.now = moment - timedelta(hours=4)
    overdue = await act(
        db_client,
        world.admin,
        request_id,
        "followups",
        due_at=(moment - timedelta(hours=2)).isoformat(),
        note=OVERDUE_NOTE,
    )
    clock.now = moment
    later = await act(
        db_client,
        world.admin,
        request_id,
        "followups",
        due_at=followup_due_today(moment, midnight_after(moment)).isoformat(),
        note=TODAY_NOTE,
    )
    assert (overdue.status_code, later.status_code) == (201, 201), (overdue.text, later.text)

    listed = await db_client.get(FOLLOWUPS, headers=world.admin.headers)
    badge = await db_client.get(f"{FOLLOWUPS}/summary", headers=world.admin.headers)

    expected = [OVERDUE_NOTE, *([TODAY_NOTE] if tonight else [])]
    assert [item["note"] for item in listed.json()["items"]] == expected
    assert badge.json() == {"due_today": len(expected)}
