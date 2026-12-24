"""#884: a quote carries the fee rate the app showed the pro (`fee_rate_bps`). When the pro's rate
is another one by then, nothing is stored: 409 fee_rate_changed with the rate now, and the pro
reviews it first. A body without the field is an older app's: fixed at the rate now, as before."""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.integrations.storage import get_storage
from app.middleware import REQUEST_ID_HEADER
from app.modules.addresses.models import Address
from app.modules.audit.service import AuditService
from app.modules.categories.models import Category
from app.modules.dispatch.models import DispatchStatus, RequestDispatch
from app.modules.fees.service import PlatformFeeService
from app.modules.pros.models import ProProfile
from app.modules.pros.repository import ProProfileRepository
from app.modules.quotes.models import Quote
from app.modules.requests.models import RequestOrigin, RequestStatus, ServiceRequest
from app.modules.requests.state_machine import LockedRequest, RequestStateMachine
from app.modules.settings.models import Setting
from app.modules.settings.service import PLATFORM_FEE_TIERS_ENABLED
from app.modules.users.models import User
from app.modules.users.types import UserRole
from app.money import split_amount
from app.observability import JsonFormatter
from app.queue import get_job_queue
from tests.conftest import Committed, backend_pid, make_settings, wait_until_blocked
from tests.helpers import as_status_writer, letter_tag, mentions_number
from tests.job_world import headers_for
from tests.test_opportunities_api import (
    NOT_FOUND,
    Pro,
    World,
    build_world,
    dispatch,
    dispatch_row,
    make_request,
)
from tests.test_quote_notes_payout import (
    NOT_CONFIGURED,
    TAKE_RATE,
    detail_path,
    put_tier,
    set_override,
)
from tests.test_quotes_api import (
    AMOUNT,
    SCOPE,
    TTL_HOURS,
    body,
    path,
    quote,
    quotes_of,
    set_setting,
    status_of,
)
from tests.test_requests_api import ENQUEUE_TIMEOUT, FakeStorage, RecordingQueue

DEFAULT_RATE: Final = 1500
VALIDATION_ERROR = {"error": {"code": "validation_error", "message": "The request is invalid."}}


def changed_to(rate: int) -> dict[str, Any]:
    """The whole body of the 409: it says that the fee changed and the rate now, and nothing
    of what changed it, or who."""
    return {
        "error": {
            "code": "fee_rate_changed",
            "message": "Your platform fee changed. Review your quote before sending it.",
            "fee_rate_bps": rate,
        }
    }


@pytest.fixture
def settings() -> Settings:
    return make_settings(job_enqueue_timeout_seconds=ENQUEUE_TIMEOUT)


@pytest.fixture(autouse=True)
def queue(app: FastAPI) -> RecordingQueue:
    """The new quote push's queue (#55): recorded, never Redis."""
    recorder = RecordingQueue()
    app.dependency_overrides[get_job_queue] = lambda: recorder
    return recorder


@pytest.fixture(autouse=True)
def storage(app: FastAPI) -> FakeStorage:
    fake = FakeStorage()
    app.dependency_overrides[get_storage] = lambda: fake
    return fake


@pytest.fixture
async def world(db_session: AsyncSession) -> World:
    """Two pros without an override, at the default rate; all in the rolled-back session."""
    await set_setting(db_session, "quote_ttl_hours", TTL_HOURS)
    await db_session.execute(delete(Setting).where(Setting.key == TAKE_RATE))
    return await build_world(db_session)


async def opened(client: httpx.AsyncClient, pro: Pro, dispatch_id: uuid.UUID) -> int:
    """The pro opens the opportunity in the app: the rate it then shows them."""
    response = await client.get(detail_path(dispatch_id), headers=pro.caller.headers)
    assert response.status_code == 200, response.text
    rate = response.json()["take_rate_bps"]
    assert type(rate) is int
    return rate


async def assert_only_opened(
    session: AsyncSession, request_id: uuid.UUID, dispatch_id: uuid.UUID
) -> None:
    """Nothing of a refused quote is left: the opportunity is as the pro's opening left it."""
    assert await quotes_of(session, request_id) == []
    row = await dispatch_row(session, dispatch_id)
    assert row.status is DispatchStatus.VIEWED
    assert row.responded_at == row.viewed_at is not None
    assert await status_of(session, request_id) is RequestStatus.FINDING_PRO


# The rate is the one the app showed


@pytest.mark.parametrize(
    ("platform", "override", "rate"),
    [
        (None, None, DEFAULT_RATE),
        (10_000, None, 10_000),
        (None, 0, 0),
        (None, 990, 990),
        (None, 2500, 2500),
    ],
    ids=["default", "platform_whole", "own_zero", "own", "own_maximum"],
)
async def test_the_rate_the_app_showed_is_stored_as_without_the_field(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: World,
    platform: int | None,
    override: int | None,
    rate: int,
) -> None:
    if platform is not None:
        await set_setting(db_session, TAKE_RATE, platform)
    await set_override(db_session, world.me.profile_id, override)
    requests = [await make_request(db_session, world) for _ in range(2)]
    dispatches = [await dispatch(db_session, request_id, world.me) for request_id in requests]
    shown = await opened(db_client, world.me, dispatches[0])
    assert shown == rate

    checked = await quote(db_client, world.me, dispatches[0], fee_rate_bps=shown)
    unchecked = await quote(db_client, world.me, dispatches[1])

    assert (checked.status_code, unchecked.status_code) == (201, 201), checked.text
    assert set(checked.json()) == set(unchecked.json())  # the answer has nothing new
    split = split_amount(AMOUNT, rate)
    for request_id, response in zip(requests, (checked, unchecked), strict=True):
        out = response.json()
        assert (out["amount_cents"], out["pro_payout_cents"], out["platform_fee_cents"]) == (
            AMOUNT,
            split.pro_payout_cents,
            split.platform_fee_cents,
        )
        [stored] = await quotes_of(db_session, request_id)
        assert (stored.amount_cents, stored.take_rate_bps) == (AMOUNT, rate)


# The rate changed between the opening and the send


@pytest.mark.parametrize(
    ("before", "after", "now"),
    [
        (1000, 2500, 2500),
        (1000, 500, 500),
        (1000, 1010, 1010),
        (None, 2500, 2500),
        (1000, None, DEFAULT_RATE),
        (1000, 0, 0),
        (0, 1000, 1000),
        (0, None, DEFAULT_RATE),
    ],
    ids=[
        "raised",
        "lowered",
        "one_step",
        "set",
        "cleared",
        "to_zero",
        "from_zero",
        "zero_cleared",
    ],
)
async def test_a_changed_override_is_409_with_the_rate_now_and_stores_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: World,
    queue: RecordingQueue,
    before: int | None,
    after: int | None,
    now: int,
) -> None:
    await set_override(db_session, world.me.profile_id, before)
    request_id = await make_request(db_session, world)
    dispatch_id = await dispatch(db_session, request_id, world.me)
    shown = await opened(db_client, world.me, dispatch_id)
    await set_override(db_session, world.me.profile_id, after)

    refused = await quote(db_client, world.me, dispatch_id, fee_rate_bps=shown)

    assert (refused.status_code, refused.json()) == (409, changed_to(now))
    await assert_only_opened(db_session, request_id, dispatch_id)
    assert queue.jobs == {}  # the customer hears of no quote

    # The app shows the new rate, the pro sends again: the opportunity is still theirs.
    reloaded = await opened(db_client, world.me, dispatch_id)
    assert reloaded == refused.json()["error"]["fee_rate_bps"] == now
    again = await quote(db_client, world.me, dispatch_id, fee_rate_bps=reloaded)

    assert again.status_code == 201, again.text
    assert again.json()["platform_fee_cents"] == split_amount(AMOUNT, now).platform_fee_cents
    [stored] = await quotes_of(db_session, request_id)
    assert stored.take_rate_bps == now
    assert len(queue.jobs) == 1


async def a_new_platform_rate(session: AsyncSession, _: uuid.UUID) -> None:
    await set_setting(session, TAKE_RATE, DEFAULT_RATE + 1)  # one basis point is a change


async def a_tier(session: AsyncSession, pro_id: uuid.UUID) -> None:
    await put_tier(session, pro_id, 1200)


async def the_tiers_off(session: AsyncSession, _: uuid.UUID) -> None:
    await set_setting(session, PLATFORM_FEE_TIERS_ENABLED, False)


Change = Callable[[AsyncSession, uuid.UUID], Awaitable[None]]


@pytest.mark.parametrize(
    ("first", "then", "now"),
    [
        (None, a_new_platform_rate, DEFAULT_RATE + 1),
        (None, a_tier, 1200),
        (a_tier, the_tiers_off, DEFAULT_RATE),
    ],
    ids=["platform_rate", "tier_reached", "tiers_off"],
)
async def test_whatever_changed_the_rate_the_quote_is_refused(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: World,
    first: Change | None,
    then: Change,
    now: int,
) -> None:
    """Staff are not the only ones: the platform's own rate and the tiers move a pro's too."""
    if first is not None:
        await first(db_session, world.me.profile_id)
    request_id = await make_request(db_session, world)
    dispatch_id = await dispatch(db_session, request_id, world.me)
    shown = await opened(db_client, world.me, dispatch_id)
    assert shown != now
    await then(db_session, world.me.profile_id)

    refused = await quote(db_client, world.me, dispatch_id, fee_rate_bps=shown)

    assert (refused.status_code, refused.json()) == (409, changed_to(now))
    await assert_only_opened(db_session, request_id, dispatch_id)


async def test_the_second_quote_of_a_request_is_checked_too(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: World
) -> None:
    """Another pro's quote made the request ready. This one moves no status, and is compared all
    the same."""
    await set_override(db_session, world.me.profile_id, 1000)
    request_id = await make_request(db_session, world)
    dispatch_id = await dispatch(db_session, request_id, world.me)
    theirs = await dispatch(db_session, request_id, world.other)
    first = await quote(db_client, world.other, theirs)
    assert first.status_code == 201, first.text
    assert await status_of(db_session, request_id) is RequestStatus.QUOTE_READY
    shown = await opened(db_client, world.me, dispatch_id)
    await set_override(db_session, world.me.profile_id, 2500)

    refused = await quote(db_client, world.me, dispatch_id, fee_rate_bps=shown)

    assert (refused.status_code, refused.json()) == (409, changed_to(2500))
    assert [q.pro_id for q in await quotes_of(db_session, request_id)] == [world.other.profile_id]
    assert (await dispatch_row(db_session, dispatch_id)).status is DispatchStatus.VIEWED
    again = await quote(db_client, world.me, dispatch_id, fee_rate_bps=2500)
    assert again.status_code == 201, again.text
    stored = {q.pro_id: q.take_rate_bps for q in await quotes_of(db_session, request_id)}
    assert stored == {world.other.profile_id: DEFAULT_RATE, world.me.profile_id: 2500}


async def test_the_rate_is_the_pros_own_never_the_platforms_or_another_pros(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: World
) -> None:
    await set_override(db_session, world.me.profile_id, 1000)
    await set_override(db_session, world.other.profile_id, 2000)
    request_id = await make_request(db_session, world)
    dispatch_id = await dispatch(db_session, request_id, world.me)
    await opened(db_client, world.me, dispatch_id)

    for not_mine in (DEFAULT_RATE, 2000):
        refused = await quote(db_client, world.me, dispatch_id, fee_rate_bps=not_mine)
        assert (refused.status_code, refused.json()) == (409, changed_to(1000))

    await assert_only_opened(db_session, request_id, dispatch_id)


# An app that does not send it


async def test_a_quote_without_the_field_is_fixed_at_the_rate_now(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: World
) -> None:
    """The builds in use when this shipped: unchanged, even when the rate moved."""
    await set_override(db_session, world.me.profile_id, 1000)
    request_id = await make_request(db_session, world)
    dispatch_id = await dispatch(db_session, request_id, world.me)
    assert await opened(db_client, world.me, dispatch_id) == 1000
    await set_override(db_session, world.me.profile_id, 2500)

    response = await quote(db_client, world.me, dispatch_id)

    assert response.status_code == 201, response.text
    assert response.json()["platform_fee_cents"] == split_amount(AMOUNT, 2500).platform_fee_cents
    [stored] = await quotes_of(db_session, request_id)
    assert stored.take_rate_bps == 2500


# What is a rate


@pytest.mark.parametrize(
    "sent",
    [None, "1500", 1500.0, 1500.5, True, -1, 10_001, [1500], {"bps": 1500}],
    ids=["null", "string", "float", "half", "true", "negative", "above_whole", "list", "object"],
)
async def test_what_is_not_a_rate_is_422_and_stores_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: World, sent: object
) -> None:
    """A null too. Only a body without the field goes unchecked, whichever app sent it: it cannot
    be told from an older app's."""
    request_id = await make_request(db_session, world)
    dispatch_id = await dispatch(db_session, request_id, world.me)
    await opened(db_client, world.me, dispatch_id)

    response = await quote(db_client, world.me, dispatch_id, fee_rate_bps=sent)

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
    await assert_only_opened(db_session, request_id, dispatch_id)


# The other refusals come first


async def test_a_repeat_after_the_change_says_the_quote_was_sent(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: World
) -> None:
    """The quote was stored and its answer lost; staff changed the fee; the app sends again. It
    must hear that the quote exists, never that there is a fee to review."""
    await set_override(db_session, world.me.profile_id, 1000)
    request_id = await make_request(db_session, world)
    dispatch_id = await dispatch(db_session, request_id, world.me)
    first = await quote(db_client, world.me, dispatch_id, fee_rate_bps=1000)
    assert first.status_code == 201, first.text
    await set_override(db_session, world.me.profile_id, 2500)

    again = await quote(db_client, world.me, dispatch_id, fee_rate_bps=1000)

    assert again.status_code == 409
    assert again.json()["error"]["code"] == "quote_exists"
    assert "fee_rate_bps" not in again.json()["error"]  # that refusal's body is unchanged
    [stored] = await quotes_of(db_session, request_id)
    assert stored.take_rate_bps == 1000


async def test_a_changed_rate_is_said_only_of_a_quote_that_could_be_sent(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: World
) -> None:
    """Another pro's opportunity, a closed one and a price over the cap answer as they do without
    the field: none of them says a rate."""
    await set_override(db_session, world.other.profile_id, 2000)
    await set_setting(db_session, "quote_max_amount_cents", AMOUNT)
    request_id = await make_request(db_session, world)
    mine = await dispatch(db_session, request_id, world.me)
    theirs = await dispatch(db_session, request_id, world.other)
    declined = await dispatch(
        db_session, await make_request(db_session, world), world.me, status=DispatchStatus.DECLINED
    )
    wrong = DEFAULT_RATE + 100

    foreign = await quote(db_client, world.me, theirs, fee_rate_bps=wrong)
    closed = await quote(db_client, world.me, declined, fee_rate_bps=wrong)
    over = await quote(db_client, world.me, mine, fee_rate_bps=wrong, amount_cents=AMOUNT + 1)

    assert (foreign.status_code, foreign.json()) == (404, NOT_FOUND)
    assert (closed.status_code, closed.json()["error"]["code"]) == (409, "not_quotable")
    assert (over.status_code, over.json()) == (422, VALIDATION_ERROR)
    for response in (foreign, closed, over):
        assert "fee_rate" not in response.text
    assert await quotes_of(db_session, request_id) == []


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (TAKE_RATE, "1500"),
        ("quote_max_amount_cents", "100000"),
        ("quote_max_duration_minutes", "600"),
        ("quote_ttl_hours", "48"),
    ],
)
async def test_a_setting_that_is_no_number_is_503_before_the_rate_is_compared(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: World, key: str, value: str
) -> None:
    request_id = await make_request(db_session, world)
    dispatch_id = await dispatch(db_session, request_id, world.me)
    await opened(db_client, world.me, dispatch_id)
    await set_setting(db_session, key, value)

    broken = await quote(db_client, world.me, dispatch_id, fee_rate_bps=DEFAULT_RATE + 100)

    assert (broken.status_code, broken.json()) == (503, NOT_CONFIGURED)
    await assert_only_opened(db_session, request_id, dispatch_id)


# Logs and the contract


async def test_a_refusal_logs_no_rate_price_or_text(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: World,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await set_override(db_session, world.me.profile_id, 1000)
    dispatch_id = await dispatch(db_session, await make_request(db_session, world), world.me)

    with caplog.at_level(logging.DEBUG):
        refused = await quote(db_client, world.me, dispatch_id, fee_rate_bps=2500)

    assert refused.status_code == 409
    assert [r.name for r in caplog.records if r.name.startswith("app.")] == ["app.access"]
    output = "\n".join(JsonFormatter().format(r) for r in caplog.records)
    assert "bps" not in output
    assert SCOPE not in output
    assert not mentions_number(output, AMOUNT, ignore=[refused.headers[REQUEST_ID_HEADER]])


def test_the_contract_a_rate_or_nothing_and_a_409_with_the_rate_now(app: FastAPI) -> None:
    schema = app.openapi()
    components = schema["components"]["schemas"]
    operation = schema["paths"]["/v1/pros/me/opportunities/{dispatch_id}/quote"]["post"]

    # Sent: optional, and a number when it is there, so a typed client cannot send a null.
    sent = components["QuoteCreate"]
    assert "fee_rate_bps" not in sent["required"]
    field = sent["properties"]["fee_rate_bps"]
    assert (field["type"], field["minimum"], field["maximum"]) == ("integer", 0, 10_000)

    # Answered: beside the code and the message, only for the one code.
    conflict = operation["responses"]["409"]
    for code in ("quote_exists", "not_quotable", "fee_rate_changed"):
        assert code in conflict["description"]
    answer = conflict["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
    detail = components[answer]["properties"]["error"]["$ref"].rsplit("/", 1)[-1]
    assert set(components[detail]["properties"]) == {"code", "message", "fee_rate_bps"}
    assert components[detail]["required"] == ["code", "message"]
    assert components[detail]["properties"]["fee_rate_bps"]["type"] == "integer"


# Staff's change and the quote at the same time (real commits, separate connections)

SHOWN: Final = 1000  # the pro's rate when both opportunities were opened
CHANGED: Final = 2500  # what staff set meanwhile
RACE_DEADLINE_SECONDS: Final = 60
# What is committed for one opportunity: its quotes' rates, the statuses of the dispatch and of
# the request.
Left = tuple[list[int | None], str, str]


@dataclass(frozen=True)
class Opportunity:
    request_id: uuid.UUID
    dispatch_id: uuid.UUID


@dataclass(frozen=True)
class Race:
    """A pro at SHOWN with two opportunities, and an admin: every row committed."""

    client: httpx.AsyncClient
    sessions: async_sessionmaker[AsyncSession]
    pro_id: uuid.UUID
    pro_headers: dict[str, str]
    admin_headers: dict[str, str]
    first: Opportunity
    second: Opportunity

    async def send(self, opportunity: Opportunity) -> httpx.Response:
        """The pro's quote with the rate they were shown."""
        return await self.client.post(
            path(opportunity.dispatch_id),
            json=body(fee_rate_bps=SHOWN),
            headers=self.pro_headers,
        )

    async def change_the_rate(self) -> httpx.Response:
        """Staff set CHANGED on the pro, through their route (#716)."""
        return await self.client.post(
            f"/v1/admin/pros/{self.pro_id}/fee-override",
            json={"fee_override_bps": CHANGED, "reason": "The rate agreed with this pro."},
            headers=self.admin_headers,
        )

    async def left(self, opportunity: Opportunity) -> Left:
        async with self.sessions() as session:
            rates = [q.take_rate_bps for q in await quotes_of(session, opportunity.request_id)]
            row = await dispatch_row(session, opportunity.dispatch_id)
            request = await status_of(session, opportunity.request_id)
        return rates, row.status.value, request.value


STORED_AT_SHOWN: Final[Left] = ([SHOWN], "quoted", "quote_ready")
UNTOUCHED: Final[Left] = ([], "sent", "finding_pro")


@pytest.fixture
async def race(
    app: FastAPI, committed: Committed, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Race]:
    """The rows of a race, deleted afterwards. audit_log is append-only, so staff's change
    writes no row there (the column and its locks are the real ones)."""

    async def no_row(self: AuditService, *args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(AuditService, "record_staff_action", no_row)
    tag = letter_tag(10)
    async with committed.sessions() as session:
        customer, owner, admin = (
            User(email=f"fee884-{tag}-{role.value}@x.com", password_hash="x", role=role)
            for role in (UserRole.CUSTOMER, UserRole.PRO, UserRole.ADMIN)
        )
        category = Category(slug=f"test-{tag}", names={"en": "Test", "es": "Prueba"})
        session.add_all([customer, owner, admin, category])
        await session.flush()
        profile = ProProfile(user_id=owner.id, fee_override_bps=SHOWN)
        address = Address(
            user_id=customer.id, line1="1 Main St", city="Orlando", state="FL", zip_code="32801"
        )
        session.add_all([profile, address])
        await session.flush()
        requests = [
            ServiceRequest(
                customer_id=customer.id,
                address_id=address.id,
                category_id=category.id,
                description="Fix a leak",
                origin=RequestOrigin.APP,
                status=RequestStatus.FINDING_PRO,
            )
            for _ in range(2)
        ]
        async with as_status_writer(session):  # the database guard (#163)
            session.add_all(requests)
            await session.flush()
        dispatches = [
            RequestDispatch(request_id=r.id, pro_id=profile.id, sent_at=datetime.now(UTC))
            for r in requests
        ]
        session.add_all(dispatches)
        await session.commit()
    first, second = (Opportunity(r.id, d.id) for r, d in zip(requests, dispatches, strict=True))
    try:
        yield Race(
            committed.client,
            committed.sessions,
            profile.id,
            headers_for(owner.id, UserRole.PRO),
            headers_for(admin.id, UserRole.ADMIN),
            first,
            second,
        )
    finally:
        ids = [first.request_id, second.request_id]
        async with committed.sessions() as session:
            await session.execute(delete(Quote).where(Quote.request_id.in_(ids)))
            await session.execute(
                delete(RequestDispatch).where(RequestDispatch.request_id.in_(ids))
            )
            await session.execute(delete(ServiceRequest).where(ServiceRequest.id.in_(ids)))
            await session.execute(delete(Address).where(Address.id == address.id))
            await session.execute(delete(ProProfile).where(ProProfile.id == profile.id))
            await session.execute(
                delete(User).where(User.id.in_([customer.id, owner.id, admin.id]))
            )
            await session.execute(delete(Category).where(Category.id == category.id))
            await session.commit()


async def test_a_change_committed_right_after_the_check_never_reaches_the_quote(
    race: Race, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tightest order: the quote reads its rate, staff's change commits, the quote goes on.
    It is stored at the rate it was checked against, the one the pro saw; the next is refused."""
    rate_for = PlatformFeeService.rate_for
    reads: list[int] = []

    async def read_then_change(self: PlatformFeeService, pro_id: uuid.UUID) -> int:
        rate = await rate_for(self, pro_id)
        reads.append(rate)
        if len(reads) == 1:
            changed = await race.change_the_rate()
            assert changed.status_code == 200, changed.text
        return rate

    monkeypatch.setattr(PlatformFeeService, "rate_for", read_then_change)

    async with asyncio.timeout(RACE_DEADLINE_SECONDS):
        during = await race.send(race.first)
        after = await race.send(race.second)

    assert reads[0] == SHOWN  # the change came after the first quote's read, not before
    assert during.status_code == 201, during.text
    assert during.json()["platform_fee_cents"] == split_amount(AMOUNT, SHOWN).platform_fee_cents
    assert await race.left(race.first) == STORED_AT_SHOWN
    assert (after.status_code, after.json()) == (409, changed_to(CHANGED))
    assert await race.left(race.second) == UNTOUCHED


async def test_two_quotes_and_a_change_in_flight_at_once(
    race: Race, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both quotes carry the rate the pro saw. One reads it while staff's change is written and
    not committed yet: it waits for the profile's row at its insert, commits after the change,
    and is stored at the rate it carried. The other reads the rate once the change is in: it is
    refused. Neither is ever stored at the new rate."""
    pids: dict[uuid.UUID, int] = {}
    arrived = {o.request_id: asyncio.Event() for o in (race.first, race.second)}
    lock = RequestStateMachine.lock

    async def say_who_then_lock(
        self: RequestStateMachine, request_id: uuid.UUID
    ) -> LockedRequest | None:
        pids[request_id] = await backend_pid(self._session)
        arrived[request_id].set()
        return await lock(self, request_id)

    staff_pid: list[int] = []
    written, may_commit = asyncio.Event(), asyncio.Event()
    write = ProProfileRepository.set_fee_override

    async def write_then_hold(
        self: ProProfileRepository, pro_id: uuid.UUID, bps: int | None
    ) -> None:
        await write(self, pro_id, bps)
        staff_pid.append(await backend_pid(self._session))
        written.set()
        await may_commit.wait()

    monkeypatch.setattr(RequestStateMachine, "lock", say_who_then_lock)
    monkeypatch.setattr(ProProfileRepository, "set_fee_override", write_then_hold)

    tasks: list[asyncio.Task[httpx.Response]] = []
    async with race.sessions() as holder:
        try:
            async with asyncio.timeout(RACE_DEADLINE_SECONDS):
                # The second quote is on its way, and waits for its request's row.
                holder_pid = await backend_pid(holder)
                await holder.execute(
                    select(ServiceRequest.id)
                    .where(ServiceRequest.id == race.second.request_id)
                    .with_for_update()
                )
                tasks.append(second := asyncio.create_task(race.send(race.second)))
                await arrived[race.second.request_id].wait()
                await wait_until_blocked(
                    race.sessions, waiter=pids[race.second.request_id], holder=holder_pid
                )
                # Staff's change is written, not committed.
                tasks.append(change := asyncio.create_task(race.change_the_rate()))
                await written.wait()
                # The first quote passes its check and waits for the profile staff hold.
                tasks.append(first := asyncio.create_task(race.send(race.first)))
                await arrived[race.first.request_id].wait()
                await wait_until_blocked(
                    race.sessions, waiter=pids[race.first.request_id], holder=staff_pid[0]
                )
                may_commit.set()
                changed, kept = await change, await first
                await holder.rollback()  # the second one goes on, with the change in
                refused = await second
        finally:
            # All done already, unless a step failed: then their transactions end before the
            # rows are deleted.
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    assert changed.status_code == 200, changed.text
    assert kept.status_code == 201, kept.text
    assert kept.json()["platform_fee_cents"] == split_amount(AMOUNT, SHOWN).platform_fee_cents
    assert await race.left(race.first) == STORED_AT_SHOWN
    assert (refused.status_code, refused.json()) == (409, changed_to(CHANGED))
    assert await race.left(race.second) == UNTOUCHED
    async with race.sessions() as session:
        rate = select(ProProfile.fee_override_bps).where(ProProfile.id == race.pro_id)
        assert await session.scalar(rate) == CHANGED
