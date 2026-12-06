"""The live updates (#596, PR 2b): what goes out, to whom, when, and never after the job.

The senders are fakes, or Expo on a mock transport: never the network. The guard runs in the
real Redis of REDIS_URL under a prefix of the test's own, deleted afterwards.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.integrations.expo_push import ExpoPushSender
from app.integrations.live_updates import (
    ACTIVITY_LIFETIME,
    ActivityTarget,
    ApnsCredentials,
    ApnsLiveActivitySender,
    AppVariant,
    ExpoAndroidLiveSender,
    LiveEnd,
    LiveTargets,
    LiveUpdate,
    PushLiveUpdateSender,
)
from app.integrations.mapbox import Coordinate
from app.modules.devices.models import Device, DevicePlatform
from app.modules.devices.service import DeviceService
from app.modules.jobs.live import JobLiveConfig, JobLiveService
from app.modules.jobs.live_tokens import LiveActivityTokenService
from app.modules.jobs.live_updates import (
    STAGE_RANK,
    LiveNearRule,
    LiveUpdateDeps,
    LiveUpdateService,
    RedisLiveUpdateGuard,
    kick_live_update,
    live_update_deps,
    send_live_update,
    send_live_update_near,
    send_live_updates,
    sweep_live_updates,
)
from app.modules.jobs.location import KEY_PREFIX, location_store_of
from app.modules.jobs.location_guard import LocationStoreRefusedError
from app.modules.jobs.models import Job, JobStatus, LiveActivityToken
from app.modules.jobs.route import JobRouteConfig, JobRouteService, meters_between
from app.modules.jobs.schemas import JobLiveOut, LiveActivityTokenIn, LiveStage
from app.modules.users.service import UserService
from tests.conftest import InMemoryJobLocationStore, InMemoryJobRouteCache, make_settings
from tests.helpers import as_status_writer
from tests.job_world import (
    CUSTOMER_EMAIL,
    CUSTOMER_FIRST,
    CUSTOMER_LAST,
    CUSTOMER_PHONE,
    LINE1,
    PRO_EMAIL,
    PRO_PHONE,
    JobWorld,
    Party,
    build_world,
    make_job,
    record_pushes,
)
from tests.test_apns_live_activity import CONTENT_STATE, FakeApns, apns_settings
from tests.test_job_live_api import NEEDLES
from tests.test_job_route_api import DESTINATION, NORTH_120_M, FakeMapbox, drive, locate
from tests.test_orphan_uploads import sessions_of
from tests.test_pro_location_api import (
    CODE,
    LAT,
    TTL,
    on_the_way_job,
    plant,
    position,
    prefix,
    redis,
)
from tests.test_requests_api import RecordingQueue

# Fixtures, used by name.
__all__ = ["prefix", "redis"]

T0 = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
INTERVAL = 90  # LIVE_UPDATE_INTERVAL_SECONDS here: a fixture value, not the default
# LIVE_UPDATE_NEAR_*: fixture values, as Cesar set them (2026-12-06).
NEAR = LiveNearRule(meters=2000, interval_seconds=15)
TOKEN = "a1b2c3d4" * 8


class RecordingSender:
    def __init__(self) -> None:
        self.sent: list[tuple[LiveUpdate, LiveTargets]] = []
        self.ended: list[tuple[LiveEnd, tuple[ActivityTarget, ...]]] = []
        self.calls: list[tuple[str, uuid.UUID]] = []  # in the order they went out

    async def send(self, update: LiveUpdate, targets: LiveTargets) -> frozenset[str]:
        self.sent.append((update, targets))
        self.calls.append(("send", update.job_id))
        return frozenset()

    async def end(self, end: LiveEnd, activities: Sequence[ActivityTarget]) -> frozenset[str]:
        self.ended.append((end, tuple(activities)))
        self.calls.append(("end", end.job_id))
        return frozenset(target.token for target in activities)  # APNs took every end


class FakeLive:
    """The live views the service reads: set per job by the test; None is not under way."""

    def __init__(self) -> None:
        self.views: dict[uuid.UUID, JobLiveOut | None] = {}
        self.looked = 0  # views put together

    async def current(self, job_id: uuid.UUID) -> JobLiveOut | None:
        self.looked += 1
        return self.views.get(job_id)

    async def public_code(self, job_id: uuid.UUID) -> str | None:
        return "JF-000777"


def view(stage: LiveStage, eta: int | None = None, at: datetime = T0) -> JobLiveOut:
    return JobLiveOut(
        job_public_code="JF-000777",
        stage=stage,
        eta_seconds=eta,
        distance_meters=None if eta is None else eta * 10,
        progress=0.25,
        updated_at=at,
    )


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_world(db_session)


@pytest.fixture
def guard(redis: Redis, prefix: str) -> RedisLiveUpdateGuard:
    return RedisLiveUpdateGuard(
        redis,
        None,
        interval_seconds=INTERVAL,
        ttl_seconds=600,
        timeout_seconds=2.0,
        near=NEAR,
        prefix=prefix,
    )


async def a_device(session: AsyncSession, party: Party, platform: DevicePlatform) -> Device:
    device = Device(
        user_id=party.id,
        expo_push_token=f"ExponentPushToken[live-{uuid.uuid4().hex[:12]}]",
        platform=platform,
        last_seen_at=T0,
    )
    session.add(device)
    await session.flush()
    return device


async def an_activity(
    session: AsyncSession,
    job: Job,
    device: Device,
    token: str = TOKEN,
    variant: AppVariant | None = AppVariant.PRODUCTION,
    kept_at: datetime | None = None,
) -> None:
    activity = LiveActivityToken(
        job_id=job.id, device_id=device.id, token=token, app_variant=variant
    )
    if kept_at is not None:
        activity.updated_at = kept_at
    session.add(activity)
    await session.flush()


def service(
    session: AsyncSession, live: FakeLive, guard: RedisLiveUpdateGuard, sender: RecordingSender
) -> LiveUpdateService:
    return LiveUpdateService(session, live, guard, sender, DeviceService(session, 10))


# When: once per stage change, an ETA change at most every interval


async def test_worker_sends_on_stage_change_not_every_tick(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    job = await make_job(db_session, world, JobStatus.ON_THE_WAY)
    android = await a_device(db_session, world.customer, DevicePlatform.ANDROID)
    live, sender = FakeLive(), RecordingSender()
    updates = service(db_session, live, guard, sender)

    async def tick(stage: LiveStage, eta: int | None, seconds: int) -> None:
        live.views[job.id] = view(stage, eta, T0 + timedelta(seconds=seconds))
        await updates.update(job.id)

    await tick(LiveStage.ON_THE_WAY, 600, 0)  # the first: sent
    await tick(LiveStage.ON_THE_WAY, 590, 30)  # same minute (9): not sent
    await tick(LiveStage.ON_THE_WAY, 530, 60)  # minute 8, but 60 s < 90 s: not sent
    await tick(LiveStage.ON_THE_WAY, 500, 90)  # minute 8, 90 s on: sent
    await tick(LiveStage.ON_THE_WAY, 490, 100)  # same minute: not sent
    await tick(LiveStage.ARRIVED, None, 105)  # a stage change: sent at once
    await tick(LiveStage.ARRIVED, None, 300)  # nothing new: not sent
    await tick(LiveStage.WORKING, None, 310)  # sent

    assert [(update.stage, update.eta_seconds) for update, _ in sender.sent] == [
        ("on_the_way", 600),
        ("on_the_way", 500),
        ("arrived", None),
        ("working", None),
    ]
    assert all(targets.android_tokens == (android.expo_push_token,) for _, targets in sender.sent)


async def test_live_update_skipped_after_confirm(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    """A job no longer under way gets no update: its activity is ended, and its Live Activity
    tokens go."""
    job = await make_job(db_session, world, JobStatus.CONFIRMED)
    iphone = await a_device(db_session, world.customer, DevicePlatform.IOS)
    await an_activity(db_session, job, iphone)
    live, sender = FakeLive(), RecordingSender()
    live.views[job.id] = None  # what JobLiveService.current says of a confirmed job

    await service(db_session, live, guard, sender).update(job.id)

    assert sender.sent == []
    assert [(end.job_id, activities) for end, activities in sender.ended] == [
        (job.id, (ActivityTarget(TOKEN, AppVariant.PRODUCTION),))
    ]
    tokens = await db_session.scalars(
        select(LiveActivityToken.id).where(LiveActivityToken.job_id == job.id)
    )
    assert list(tokens) == []


# To whom: the job's customer only


async def test_targets_are_the_customers_own_devices(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    """The activities of iPhones still the customer's, and their Android devices: never a
    phone that moved to another account, never the pro's."""
    job = await make_job(db_session, world, JobStatus.ON_THE_WAY)
    iphone = await a_device(db_session, world.customer, DevicePlatform.IOS)
    moved = await a_device(db_session, world.customer, DevicePlatform.IOS)
    android = await a_device(db_session, world.customer, DevicePlatform.ANDROID)
    pros_android = await a_device(db_session, world.pro, DevicePlatform.ANDROID)
    await an_activity(db_session, job, iphone, TOKEN)
    await an_activity(db_session, job, moved, "ff" * 32)
    moved.user_id = world.other_customer.id  # the phone changed hands since
    await db_session.flush()
    live, sender = FakeLive(), RecordingSender()
    live.views[job.id] = view(LiveStage.ON_THE_WAY, 300)

    await service(db_session, live, guard, sender).update(job.id)

    [(_, targets)] = sender.sent
    assert targets.activities == (ActivityTarget(TOKEN, AppVariant.PRODUCTION),)
    assert targets.android_tokens == (android.expo_push_token,)
    assert pros_android.expo_push_token not in targets.android_tokens


async def test_no_target_no_send_but_the_change_is_recorded(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    job = await make_job(db_session, world, JobStatus.IN_PROGRESS)
    live, sender = FakeLive(), RecordingSender()
    live.views[job.id] = view(LiveStage.WORKING)

    await service(db_session, live, guard, sender).update(job.id)

    assert sender.sent == []


# What goes out


def test_live_update_payload_has_no_personal_data() -> None:
    update = LiveUpdate(
        job_id=uuid.uuid4(),
        job_public_code="JF-000777",
        stage="on_the_way",
        eta_seconds=480,
        distance_meters=3200,
        progress=0.3,
        updated_at=T0,
    )
    payloads = json.dumps(update.as_data()) + json.dumps(update.as_content_state())

    for needle in (
        CUSTOMER_EMAIL,
        CUSTOMER_FIRST,
        CUSTOMER_LAST,
        CUSTOMER_PHONE,
        PRO_EMAIL,
        PRO_PHONE,
        "María",
        LINE1,
        CODE,
        "cents",
        "lat",
        "lng",
    ):
        assert needle not in payloads, needle
    assert set(update.as_data()) == {
        "type",
        "job_id",
        "job_public_code",
        "stage",
        "eta_seconds",
        "distance_meters",
        "progress",
        "updated_at",
    }
    assert update.as_data()["eta_seconds"] == "480"


async def test_android_gets_a_data_only_message_and_apns_is_not_configured(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"status": "ok", "id": "ticket-1"}]})

    expo = ExpoPushSender(
        access_token=None, timeout_seconds=2.0, transport=httpx.MockTransport(handler)
    )
    apns = ApnsLiveActivitySender(None, timeout_seconds=2.0)
    sender = PushLiveUpdateSender(apns, ExpoAndroidLiveSender(expo))
    update = LiveUpdate(
        job_id=uuid.uuid4(),
        job_public_code="JF-000777",
        stage="arrived",
        eta_seconds=None,
        distance_meters=None,
        progress=0.5,
        updated_at=T0,
    )

    with caplog.at_level(logging.INFO):
        await sender.send(
            update,
            LiveTargets(
                activities=(ActivityTarget(TOKEN, AppVariant.PRODUCTION),),
                android_tokens=("ExponentPushToken[a1]",),
            ),
        )

    [[message]] = seen
    # No title, body or sound: no alert, the app makes the ongoing notification.
    assert set(message) == {"to", "data", "priority", "_contentAvailable"}
    assert message["data"]["stage"] == "arrived"
    assert message["data"]["eta_seconds"] == ""
    assert "live_update_apns_not_configured" in caplog.messages
    output = "\n".join(str(record.__dict__) for record in caplog.records)
    assert TOKEN not in output
    assert "ExponentPushToken[a1]" not in output


# The kick after a stage change


async def test_a_stage_change_kicks_one_update_per_stage() -> None:
    queue = RecordingQueue()
    job_id = uuid.uuid4()

    await kick_live_update(queue, job_id, LiveStage.ON_THE_WAY, timeout_seconds=1.0)
    await kick_live_update(queue, job_id, LiveStage.ON_THE_WAY, timeout_seconds=1.0)
    await kick_live_update(queue, job_id, LiveStage.ARRIVED, timeout_seconds=1.0)

    assert queue.jobs == {
        f"live-update:{job_id}:on_the_way": ("send_live_update", (str(job_id),)),
        f"live-update:{job_id}:arrived": ("send_live_update", (str(job_id),)),
    }


async def test_the_jobs_own_view_for_the_worker(db_session: AsyncSession, world: JobWorld) -> None:
    """JobLiveService.current, with no caller: the view of a job under way, None otherwise."""
    settings = make_settings()
    store = InMemoryJobLocationStore()
    routes = JobRouteService(
        db_session,
        JobRouteConfig.from_settings(settings),
        store,
        InMemoryJobRouteCache(),
        FakeMapbox(),
        lambda: T0,
    )
    live = JobLiveService(
        db_session, JobLiveConfig.from_settings(settings), store, routes, lambda: T0
    )
    working = await make_job(db_session, world, JobStatus.IN_PROGRESS)
    confirmed = await make_job(db_session, world, JobStatus.CONFIRMED)

    seen = await live.current(working.id)

    assert seen is not None
    assert (seen.stage, seen.progress, seen.updated_at) == (LiveStage.WORKING, 0.75, T0)
    assert await live.current(confirmed.id) is None
    assert await live.current(uuid.uuid4()) is None


async def test_the_cron_drops_finished_jobs_tokens_and_updates_jobs_on_the_way(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    on_the_way = await make_job(db_session, world, JobStatus.ON_THE_WAY)
    arrived = await make_job(db_session, world, JobStatus.ON_THE_WAY, checked_in_at=T0)
    working = await make_job(db_session, world, JobStatus.IN_PROGRESS)
    cancelled = await make_job(db_session, world, JobStatus.CANCELLED)
    iphone = await a_device(db_session, world.customer, DevicePlatform.IOS)
    for job in (on_the_way, working, cancelled):
        await an_activity(db_session, job, iphone)
    live, sender = FakeLive(), RecordingSender()
    for job in (on_the_way, arrived, working):
        live.views[job.id] = view(LiveStage.ON_THE_WAY, 300)

    looked_at, dropped = await sweep_live_updates(
        db_session, service(db_session, live, guard, sender), at=T0
    )

    # Only the job still on the way is looked at; the cancelled job's activity was ended,
    # then its token went. The update goes first, so ends kept for another try never hold it.
    assert dropped >= 1
    assert sender.calls == [("send", on_the_way.id), ("end", cancelled.id)]
    assert looked_at >= 1
    kept = set(await db_session.scalars(select(LiveActivityToken.job_id)))
    assert cancelled.id not in kept
    assert {on_the_way.id, working.id} <= kept


async def test_on_my_way_kicks_the_live_update(
    app: Any, db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    queue = record_pushes(app)
    job = await make_job(db_session, world, JobStatus.SCHEDULED)

    response = await db_client.post(
        f"/v1/pros/me/jobs/{job.id}/on-the-way",
        json={"eta_minutes": 20},
        headers=world.pro.headers,
    )

    assert response.status_code == 200, response.text
    assert queue.jobs[f"live-update:{job.id}:on_the_way"] == ("send_live_update", (str(job.id),))


async def test_a_context_without_the_live_updates_sends_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A context the worker's startup did not build (the demo seed runs queued tasks inline):
    the job and the cron log and return."""
    with caplog.at_level(logging.INFO):
        await send_live_update({}, str(uuid.uuid4()))
        await send_live_updates({})

    assert caplog.messages.count("live_updates_not_configured") == 2


# The guard's rules (#631 round 1)


class FailingGuard:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def due(
        self, job_id: uuid.UUID, stage: str, eta_minute: int | None, now: datetime
    ) -> bool:
        raise self.error

    async def near_ready(self, job_id: uuid.UUID, now: datetime) -> bool:
        raise self.error

    async def due_near(
        self, job_id: uuid.UUID, stage: str, eta_minute: int | None, now: datetime, meters: int
    ) -> bool:
        raise self.error


@pytest.mark.parametrize(
    "error",
    [RedisError("down"), TimeoutError(), LocationStoreRefusedError("not_ephemeral")],
    ids=["redis error", "redis timeout", "refused"],
)
async def test_a_guard_that_cannot_answer_sends_nothing(
    db_session: AsyncSession, world: JobWorld, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    """The module's rule: without the guard's answer nothing goes out, never one send per
    run."""
    job = await make_job(db_session, world, JobStatus.ON_THE_WAY)
    await a_device(db_session, world.customer, DevicePlatform.ANDROID)
    live, sender = FakeLive(), RecordingSender()
    live.views[job.id] = view(LiveStage.ON_THE_WAY, 300)
    updates = LiveUpdateService(
        db_session, live, FailingGuard(error), sender, DeviceService(db_session, 10)
    )

    with caplog.at_level(logging.INFO):
        await updates.update(job.id)
        await updates.update_near(job.id)

    assert sender.sent == []
    assert live.looked == 1  # the near look stopped at the guard, before any view
    assert {"live_update_guard_refused", "live_update_guard_unavailable"} & set(caplog.messages)


async def test_the_eta_counts_in_whole_minutes(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    """Past the interval, an ETA in the same minute is no change: nothing goes out."""
    job = await make_job(db_session, world, JobStatus.ON_THE_WAY)
    await a_device(db_session, world.customer, DevicePlatform.ANDROID)
    live, sender = FakeLive(), RecordingSender()
    updates = service(db_session, live, guard, sender)

    live.views[job.id] = view(LiveStage.ON_THE_WAY, 600, T0)  # minute 10: sent
    await updates.update(job.id)
    live.views[job.id] = view(LiveStage.ON_THE_WAY, 601, T0 + timedelta(seconds=INTERVAL + 10))
    await updates.update(job.id)  # minute 10 again, the interval passed: not sent

    assert [update.eta_seconds for update, _ in sender.sent] == [600]


def test_every_stage_has_its_place() -> None:
    assert list(STAGE_RANK) == list(LiveStage)
    assert list(STAGE_RANK.values()) == list(range(len(LiveStage)))


class SlowLive(FakeLive):
    """A view that takes its time (the route from Mapbox): `current` waits for `release`."""

    def __init__(self, stale: JobLiveOut) -> None:
        super().__init__()
        self.stale = stale
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def current(self, job_id: uuid.UUID) -> JobLiveOut | None:
        self.entered.set()
        await self.release.wait()
        return self.stale


async def test_a_slow_run_never_sends_a_stage_behind_the_one_sent(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    """#631 round 1, B2. The cron's run reads the job on the way and waits for its route; the
    pro checks in meanwhile and "arrived" goes out; then the route answers. Its view is made
    last, so its time is the latest, but its stage is behind: it is never sent."""
    job = await make_job(db_session, world, JobStatus.ON_THE_WAY)
    await a_device(db_session, world.customer, DevicePlatform.ANDROID)
    sender = RecordingSender()
    fast = FakeLive()
    fast.views[job.id] = view(LiveStage.ON_THE_WAY, 300, T0)
    await service(db_session, fast, guard, sender).update(job.id)  # On my way: sent
    slow = SlowLive(view(LiveStage.ON_THE_WAY, 120, T0 + timedelta(seconds=INTERVAL + 2)))

    cron = asyncio.create_task(service(db_session, slow, guard, sender).update(job.id))
    async with asyncio.timeout(5):
        await slow.entered.wait()
    fast.views[job.id] = view(LiveStage.ARRIVED, None, T0 + timedelta(seconds=INTERVAL + 1))
    await service(db_session, fast, guard, sender).update(job.id)  # the check-in: sent
    slow.release.set()
    async with asyncio.timeout(5):
        await cron

    assert [update.stage for update, _ in sender.sent] == ["on_the_way", "arrived"]


async def test_with_the_defaults_each_cron_minute_sends_a_changed_eta(
    db_session: AsyncSession, world: JobWorld, redis: Redis, prefix: str
) -> None:
    """#631 round 1, B3. With the default interval, cron runs a minute apart each send a
    changed ETA minute, wherever in its minute a job's view is ready (a route, the jobs before
    it): a run is timed by its minute. A second run for the same minute sends nothing."""
    settings = make_settings()
    guard = RedisLiveUpdateGuard(
        redis,
        None,
        interval_seconds=settings.live_update_interval_seconds,
        ttl_seconds=600,
        timeout_seconds=2.0,
        near=LiveNearRule.from_settings(settings),
        prefix=prefix,
    )
    job = await make_job(db_session, world, JobStatus.ON_THE_WAY)
    await a_device(db_session, world.customer, DevicePlatform.ANDROID)
    live, sender = FakeLive(), RecordingSender()
    updates = service(db_session, live, guard, sender)

    # (the run's minute, when the view was ready, the ETA): the Gatekeeper's cases.
    for minute, ready, eta in (
        (0, 1.6, 600),  # minute 10
        (1, 60.7, 530),  # minute 8: 59.1 s after the last view, but a minute after its run
        (2, 122.3, 470),  # minute 7
        (3, 181.1, 410),  # minute 6
        (3, 181.9, 350),  # the same run's minute again: not sent
    ):
        live.views[job.id] = view(LiveStage.ON_THE_WAY, eta, T0 + timedelta(seconds=ready))
        await sweep_live_updates(db_session, updates, at=T0 + timedelta(minutes=minute))

    assert [update.eta_seconds for update, _ in sender.sent] == [600, 530, 470, 410]


async def test_expo_unavailable_is_logged_and_never_raised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An Android send that cannot reach Expo ends quietly: the cron's run goes on with the
    jobs after it."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    expo = ExpoPushSender(
        access_token=None, timeout_seconds=2.0, transport=httpx.MockTransport(handler)
    )
    update = LiveUpdate(
        job_id=uuid.uuid4(),
        job_public_code="JF-000777",
        stage="on_the_way",
        eta_seconds=480,
        distance_meters=3200,
        progress=0.3,
        updated_at=T0,
    )

    with caplog.at_level(logging.INFO):
        await ExpoAndroidLiveSender(expo).send(update, ["ExponentPushToken[a1]"])

    assert "live_update_android_unavailable" in caplog.messages


# The worker's own job and cron, as app.worker wires them (#631 round 1, B4)


def expo_recording(messages: list[dict[str, Any]]) -> ExpoPushSender:
    def handler(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        messages.extend(sent)
        tickets = [{"status": "ok", "id": f"ticket-{n}"} for n in range(len(sent))]
        return httpx.Response(200, json={"data": tickets})

    return ExpoPushSender(
        access_token=None, timeout_seconds=2.0, transport=httpx.MockTransport(handler)
    )


def worker_context(
    settings: Settings,
    session: AsyncSession,
    redis: Redis | None,
    push: ExpoPushSender,
    **overrides: Any,
) -> dict[str, Any]:
    """The context app.worker's startup makes (live_update_deps), on the test's session."""
    sessions = cast(async_sessionmaker[AsyncSession], sessions_of(session))
    deps = live_update_deps(settings, sessions, redis, push)
    return {"live_updates": replace(deps, **overrides)}


async def test_the_worker_job_and_cron_send_a_real_jobs_updates(
    db_session: AsyncSession, world: JobWorld, redis: Redis
) -> None:
    """From a real job, its position in the positions' Redis and its route, to what Expo gets:
    the kicked job sends the stage, each cron minute a changed ETA minute, and nothing of
    either person, the address or the arrival code goes out."""
    settings = make_settings()
    messages: list[dict[str, Any]] = []
    mapbox = FakeMapbox()
    now = [T0]
    ctx = worker_context(
        settings,
        db_session,
        redis,
        expo_recording(messages),
        provider=mapbox,
        clock=lambda: now[0],
    )
    deps: LiveUpdateDeps = ctx["live_updates"]
    job = await on_the_way_job(db_session, world)
    await locate(db_session, world)
    android = await a_device(db_session, world.customer, DevicePlatform.ANDROID)
    store = location_store_of(deps.backend, settings)

    async def ping(seconds: float, duration: float) -> None:
        """The clock, the pro's latest position, and what Mapbox would answer now."""
        now[0] = T0 + timedelta(seconds=seconds)
        mapbox.found = replace(drive(), duration_s=duration)
        await plant(store, job.id, now[0])

    try:
        await ping(-29.6, 1260.4)  # On my way, 11:59:30.4
        await send_live_update(ctx, str(job.id))  # the stage and minute 21: sent
        await ping(0.6, 1230.0)
        await send_live_updates(ctx)  # 30 s on: not yet
        await ping(61.9, 1169.0)
        await send_live_updates(ctx)  # minute 19: sent
        await ping(120.3, 1110.0)
        await send_live_updates(ctx)  # minute 18, 58.4 s later but the next minute: sent
    finally:
        keys = [key async for key in redis.scan_iter(match=f"{KEY_PREFIX}*{job.id}*")]
        if keys:
            await redis.delete(*keys)

    sent = [(m["data"]["stage"], int(m["data"]["eta_seconds"]) // 60) for m in messages]
    assert sent == [("on_the_way", 21), ("on_the_way", 19), ("on_the_way", 18)]
    assert {message["to"] for message in messages} == {android.expo_push_token}
    assert {message["data"]["job_id"] for message in messages} == {str(job.id)}
    # The job's own ids aside (a random one could hold any four digits), nothing personal.
    shown = [
        {k: v for k, v in m["data"].items() if k not in ("job_id", "job_public_code")}
        for m in messages
    ]
    wire = json.dumps(shown)
    for needle in NEEDLES:
        assert needle not in wire, needle


async def test_without_the_positions_redis_nothing_is_sent(
    db_session: AsyncSession, world: JobWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """A worker with no positions' Redis (LOCATION_REDIS_URL missing in staging or
    production): its job and its cron send nothing, and say why."""
    settings = make_settings()
    messages: list[dict[str, Any]] = []
    ctx = worker_context(settings, db_session, None, expo_recording(messages))
    job = await make_job(db_session, world, JobStatus.ON_THE_WAY)
    await a_device(db_session, world.customer, DevicePlatform.ANDROID)

    with caplog.at_level(logging.INFO):
        await send_live_update(ctx, str(job.id))
        await send_live_updates(ctx)

    assert messages == []
    assert caplog.messages.count("live_update_guard_refused") == 2


# The end (#597): once a job is no longer under way


class EndOrderSender(RecordingSender):
    """Records, for each end, the job's tokens still kept when the end went out."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__()
        self._session = session
        self.kept_at_end: list[set[str]] = []

    async def end(self, end: LiveEnd, activities: Sequence[ActivityTarget]) -> frozenset[str]:
        kept = await self._session.scalars(
            select(LiveActivityToken.token).where(LiveActivityToken.job_id == end.job_id)
        )
        self.kept_at_end.append(set(kept))
        return await super().end(end, activities)


@pytest.mark.parametrize("status", [JobStatus.CONFIRMED, JobStatus.CANCELLED, JobStatus.DISPUTED])
async def test_a_job_no_longer_under_way_ends_each_activity_then_drops_the_tokens(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard, status: JobStatus
) -> None:
    """One end per activity of an iPhone still the customer's, sent while the tokens are still
    kept; then every token of the job goes, the moved phone's too."""
    job = await make_job(db_session, world, status)
    iphone = await a_device(db_session, world.customer, DevicePlatform.IOS)
    ipad = await a_device(db_session, world.customer, DevicePlatform.IOS)
    moved = await a_device(db_session, world.customer, DevicePlatform.IOS)
    await an_activity(db_session, job, iphone, TOKEN, AppVariant.PRODUCTION)
    await an_activity(db_session, job, ipad, "bb" * 32, AppVariant.PREVIEW)
    await an_activity(db_session, job, moved, "ff" * 32)
    moved.user_id = world.other_customer.id
    await db_session.flush()
    live, sender = FakeLive(), EndOrderSender(db_session)
    live.views[job.id] = None

    await service(db_session, live, guard, sender).update(job.id)

    assert sender.sent == []
    [(end, activities)] = sender.ended
    assert (end.job_id, end.job_public_code) == (job.id, "JF-000777")
    assert sorted(activities, key=lambda target: target.token) == sorted(
        [
            ActivityTarget(TOKEN, AppVariant.PRODUCTION),
            ActivityTarget("bb" * 32, AppVariant.PREVIEW),
        ],
        key=lambda target: target.token,
    )
    assert sender.kept_at_end == [{TOKEN, "bb" * 32, "ff" * 32}]
    left = await db_session.scalars(
        select(LiveActivityToken.id).where(LiveActivityToken.job_id == job.id)
    )
    assert list(left) == []


async def test_a_job_with_no_activity_ends_nothing(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    job = await make_job(db_session, world, JobStatus.CONFIRMED)
    live, sender = FakeLive(), RecordingSender()
    live.views[job.id] = None

    await service(db_session, live, guard, sender).update(job.id)

    assert (sender.sent, sender.ended) == ([], [])


def apns_service(
    session: AsyncSession, guard: RedisLiveUpdateGuard, apns: FakeApns
) -> LiveUpdateService:
    """The service on the real APNs sender, APNs on a mock transport, timed T0; every job it
    is asked about is no longer under way."""
    sender = PushLiveUpdateSender(
        ApnsLiveActivitySender(
            ApnsCredentials.from_settings(apns_settings()),
            timeout_seconds=2.0,
            clock=lambda: T0,
            transport=apns.transport,
        ),
        ExpoAndroidLiveSender(expo_recording([])),
    )
    return LiveUpdateService(
        session, FakeLive(), guard, sender, DeviceService(session, 10), lambda: T0
    )


async def tokens_of(session: AsyncSession, job: Job) -> set[str]:
    return set(
        await session.scalars(
            select(LiveActivityToken.token).where(LiveActivityToken.job_id == job.id)
        )
    )


def tried(apns: FakeApns) -> list[str]:
    return sorted(request.url.path.rsplit("/", 1)[-1] for request in apns.requests)


@pytest.mark.parametrize(
    ("answers", "error", "requests"),
    [
        ({}, httpx.ConnectError, 1),
        (
            {
                TOKEN: (503, {"reason": "ServiceUnavailable"}),
                "bb" * 32: (429, {"reason": "TooManyRequests"}),
            },
            None,
            2,
        ),
    ],
    ids=["unreachable_then_not_tried", "refused"],
)
async def test_an_end_apns_did_not_take_keeps_its_token_and_the_cron_tries_again(
    db_session: AsyncSession,
    world: JobWorld,
    guard: RedisLiveUpdateGuard,
    answers: dict[str, tuple[int, dict[str, Any] | str]],
    error: type[httpx.TransportError] | None,
    requests: int,
) -> None:
    """The Gatekeeper's two-activity probe (#662): no end accepted, so no token goes, the one
    never tried included. The cron's next run sends both ends again; once APNs takes them,
    the tokens go."""
    job = await make_job(db_session, world, JobStatus.CONFIRMED)
    iphone = await a_device(db_session, world.customer, DevicePlatform.IOS)
    ipad = await a_device(db_session, world.customer, DevicePlatform.IOS)
    await an_activity(db_session, job, iphone, TOKEN)
    await an_activity(db_session, job, ipad, "bb" * 32)
    failing = FakeApns(answers, error)

    dropped = await apns_service(db_session, guard, failing).end(job.id)

    assert (len(failing.requests), dropped) == (requests, 0)
    assert await tokens_of(db_session, job) == {TOKEN, "bb" * 32}

    working = FakeApns()
    _, dropped = await sweep_live_updates(
        db_session, apns_service(db_session, guard, working), at=T0
    )

    assert tried(working) == sorted([TOKEN, "bb" * 32])
    assert [body["aps"]["event"] for body in working.bodies()] == ["end", "end"]
    assert dropped == 2
    assert await tokens_of(db_session, job) == set()


async def test_an_end_drops_only_the_tokens_apns_accepted_or_answered_gone(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    """Accepted (200) and gone (410) go; a refusal worth another try, and a token without its
    build (no topic yet), stay for the next run."""
    accepted, gone, refused, no_build = "aa" * 32, "bb" * 32, "cc" * 32, "dd" * 32
    job = await make_job(db_session, world, JobStatus.CANCELLED)
    for token in (accepted, gone, refused):
        device = await a_device(db_session, world.customer, DevicePlatform.IOS)
        await an_activity(db_session, job, device, token)
    device = await a_device(db_session, world.customer, DevicePlatform.IOS)
    await an_activity(db_session, job, device, no_build, None)
    apns = FakeApns(
        {
            gone: (410, {"reason": "Unregistered", "timestamp": 1}),
            refused: (500, {"reason": "InternalServerError"}),
        }
    )

    dropped = await apns_service(db_session, guard, apns).end(job.id)

    assert tried(apns) == sorted([accepted, gone, refused])
    assert dropped == 2
    assert await tokens_of(db_session, job) == {refused, no_build}


async def test_an_end_is_tried_again_only_while_the_activity_can_still_be_shown(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    """ActivityKit takes an activity off the lock screen within ACTIVITY_LIFETIME: a token kept
    longer ago gets no end and goes, whatever APNs answers the others."""
    job = await make_job(db_session, world, JobStatus.CONFIRMED)
    iphone = await a_device(db_session, world.customer, DevicePlatform.IOS)
    ipad = await a_device(db_session, world.customer, DevicePlatform.IOS)
    stale_at = T0 - ACTIVITY_LIFETIME - timedelta(minutes=1)
    await an_activity(db_session, job, iphone, TOKEN, kept_at=stale_at)
    await an_activity(db_session, job, ipad, "bb" * 32, kept_at=T0 - timedelta(hours=1))
    apns = FakeApns(error=httpx.ConnectError)

    dropped = await apns_service(db_session, guard, apns).end(job.id)

    assert tried(apns) == ["bb" * 32]
    assert dropped == 1
    assert await tokens_of(db_session, job) == {"bb" * 32}


class HeldDevices(DeviceService):
    """A registration's device lookup, held until the test lets it go: the registration has
    passed the job's live check and waits there, as a slow request would."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, 10)
        self.waiting = asyncio.Event()
        self.go = asyncio.Event()

    async def own_device_id(self, user_id: uuid.UUID, token: str) -> uuid.UUID | None:
        self.waiting.set()
        await self.go.wait()
        return await super().own_device_id(user_id, token)


class ApnsAnsweringLate(FakeApns):
    """APNs that runs `meanwhile` before it answers: what happens while an end is out."""

    def __init__(
        self,
        answers: dict[str, tuple[int, dict[str, Any] | str]],
        meanwhile: Callable[[], Awaitable[None]],
    ) -> None:
        super().__init__(answers)
        self._meanwhile = meanwhile
        self.transport = httpx.MockTransport(self._answer_late)

    async def _answer_late(self, request: httpx.Request) -> httpx.Response:
        await self._meanwhile()
        return self._handle(request)


REPLACEMENT = "ee" * 32


@pytest.mark.parametrize(
    ("answer", "same_iphone", "dropped"),
    [
        ((200, ""), True, 0),
        ((503, {"reason": "ServiceUnavailable"}), True, 0),
        ((200, ""), False, 1),
    ],
    ids=["accepted_then_replaced", "refused_then_replaced", "accepted_then_another_iphone"],
)
async def test_a_token_kept_while_an_end_is_out_stays_and_the_next_run_ends_it(
    db_session: AsyncSession,
    world: JobWorld,
    guard: RedisLiveUpdateGuard,
    answer: tuple[int, dict[str, Any] | str],
    same_iphone: bool,
    dropped: int,
) -> None:
    """The Gatekeeper's race (#662, round 2), with the real registration: it passes the job's
    live check while the job is done; the customer confirms; the end of the token kept goes
    out, and the registration stores its token (replacing that one, or on another iPhone)
    while APNs has not answered. That token was never sent an end, so it stays, whatever APNs
    answers; the cron's next run ends it, then it goes."""
    job = await make_job(db_session, world, JobStatus.COMPLETED)
    iphone = await a_device(db_session, world.customer, DevicePlatform.IOS)
    ipad = await a_device(db_session, world.customer, DevicePlatform.IOS)
    await an_activity(db_session, job, iphone, TOKEN)
    customer = await UserService(db_session).get_by_id(world.customer.id)
    assert customer is not None
    devices = HeldDevices(db_session)
    registration = asyncio.create_task(
        LiveActivityTokenService(db_session, devices).keep(
            customer,
            job.id,
            LiveActivityTokenIn(
                expo_push_token=(iphone if same_iphone else ipad).expo_push_token,
                live_activity_token=REPLACEMENT,
                app_variant=AppVariant.PRODUCTION,
            ),
        )
    )
    await devices.waiting.wait()  # past the live check: the job was still done
    async with as_status_writer(db_session):
        job.status = JobStatus.CONFIRMED
        await db_session.flush()

    async def register() -> None:
        devices.go.set()
        await registration

    apns = ApnsAnsweringLate({TOKEN: answer}, register)
    assert await apns_service(db_session, guard, apns).end(job.id) == dropped

    assert registration.done()  # stored while APNs had not answered
    assert tried(apns) == [TOKEN]
    assert await tokens_of(db_session, job) == {REPLACEMENT}

    working = FakeApns()
    _, swept = await sweep_live_updates(db_session, apns_service(db_session, guard, working), at=T0)

    assert tried(working) == [REPLACEMENT]
    assert [body["aps"]["event"] for body in working.bodies()] == ["end"]
    assert swept == 1
    assert await tokens_of(db_session, job) == set()


class GoneSender(RecordingSender):
    def __init__(self, gone: frozenset[str]) -> None:
        super().__init__()
        self._gone = gone

    async def send(self, update: LiveUpdate, targets: LiveTargets) -> frozenset[str]:
        await super().send(update, targets)
        return self._gone


async def test_a_token_apns_answers_gone_is_dropped_and_the_others_stay(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    job = await make_job(db_session, world, JobStatus.ON_THE_WAY)
    other_job = await make_job(db_session, world, JobStatus.ON_THE_WAY)
    iphone = await a_device(db_session, world.customer, DevicePlatform.IOS)
    ipad = await a_device(db_session, world.customer, DevicePlatform.IOS)
    await an_activity(db_session, job, iphone, TOKEN)
    await an_activity(db_session, job, ipad, "bb" * 32)
    await an_activity(db_session, other_job, iphone, TOKEN)  # the same token, another job
    live, sender = FakeLive(), GoneSender(frozenset({TOKEN}))
    live.views[job.id] = view(LiveStage.ON_THE_WAY, 300)

    await service(db_session, live, guard, sender).update(job.id)

    rows = await db_session.execute(
        select(LiveActivityToken.job_id, LiveActivityToken.token).execution_options(
            populate_existing=True
        )
    )
    assert sorted(rows) == sorted([(job.id, "bb" * 32), (other_job.id, TOKEN)])


async def test_the_apns_payloads_of_a_real_job_carry_the_live_view_only(
    db_session: AsyncSession, world: JobWorld, redis: Redis
) -> None:
    """From real jobs to what APNs gets, as the worker wires it: the update of a job on the
    way and the end of a confirmed one carry the ContentState's keys only, and nothing of
    either person, the address, the arrival code or an amount."""
    settings = apns_settings()
    apns = FakeApns()
    sender = PushLiveUpdateSender(
        ApnsLiveActivitySender(
            ApnsCredentials.from_settings(settings), timeout_seconds=2.0, transport=apns.transport
        ),
        ExpoAndroidLiveSender(expo_recording([])),
    )
    ctx = worker_context(
        settings,
        db_session,
        redis,
        expo_recording([]),
        provider=FakeMapbox(),
        clock=lambda: T0,
        sender=sender,
    )
    on_the_way = await on_the_way_job(db_session, world)
    confirmed = await make_job(db_session, world, JobStatus.CONFIRMED, arrival_code=CODE)
    iphone = await a_device(db_session, world.customer, DevicePlatform.IOS)
    await an_activity(db_session, on_the_way, iphone, TOKEN)
    await an_activity(db_session, confirmed, iphone, "bb" * 32)

    try:
        await send_live_update(ctx, str(on_the_way.id))
        await send_live_updates(ctx)
    finally:
        keys = [key async for key in redis.scan_iter(match=f"{KEY_PREFIX}*{on_the_way.id}*")]
        if keys:
            await redis.delete(*keys)

    bodies = apns.bodies()
    assert [body["aps"]["event"] for body in bodies] == ["update", "end"]
    for body in bodies:
        assert set(body) == {"aps"}
        assert set(body["aps"]["content-state"]) == CONTENT_STATE
    shown = [
        {k: v for k, v in body["aps"]["content-state"].items() if k != "jobPublicCode"}
        for body in bodies
    ]
    wire = json.dumps(shown) + json.dumps([body["aps"]["timestamp"] for body in bodies])
    for needle in (*NEEDLES, "cents", "price", "payout"):
        assert needle not in wire, needle


# Near the customer (#597, Cesar 2026-12-06): each position kept may bring an update


def near(
    meters: int | None,
    at: datetime,
    stage: LiveStage = LiveStage.ON_THE_WAY,
    eta: int | None = None,
) -> JobLiveOut:
    """The view of a job whose road left is `meters`, put together at `at`; its ETA is `eta`
    seconds, or a tenth of the metres."""
    return JobLiveOut(
        job_public_code="JF-000777",
        stage=stage,
        eta_seconds=eta if eta is not None or meters is None else meters // 10,
        distance_meters=meters,
        progress=0.3,
        updated_at=at,
    )


async def near_world(
    session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> tuple[Job, FakeLive, RecordingSender, LiveUpdateService, list[datetime]]:
    """A job on the way with one Live Activity, its views set by the test, timed by `now`."""
    job = await make_job(session, world, JobStatus.ON_THE_WAY)
    iphone = await a_device(session, world.customer, DevicePlatform.IOS)
    await an_activity(session, job, iphone)
    live, sender, now = FakeLive(), RecordingSender(), [T0]
    updates = LiveUpdateService(
        session, live, guard, sender, DeviceService(session, 10), lambda: now[0]
    )
    return job, live, sender, updates, now


async def test_near_each_position_sends_once_the_interval_passed_moved_or_not(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    """Within 2 km the interval is the only throttle (#666 round 1, the Foreman 2026-12-06):
    the first position sends, the next within 15 s sends nothing, and one 15 s on sends whether
    the pro moved a lot, a little or not at all."""
    job, live, sender, updates, now = await near_world(db_session, world, guard)

    async def at_position(seconds: int, meters: int) -> None:
        now[0] = T0 + timedelta(seconds=seconds)
        live.views[job.id] = near(meters, now[0])
        await updates.update_near(job.id)

    await at_position(0, 1500)  # within 2 km: sent
    await at_position(10, 1400)  # 10 s on: not yet
    await at_position(15, 1400)  # 15 s on, 100 m less: sent
    await at_position(25, 1400)  # 10 s on: not yet
    await at_position(30, 1400)  # 15 s on, stood still: sent
    await at_position(45, 1395)  # 15 s on, 5 m: sent
    await at_position(50, 1200)  # 5 s on: not yet

    assert [(update.updated_at - T0).seconds for update, _ in sender.sent] == [0, 15, 30, 45]
    assert [update.distance_meters for update, _ in sender.sent] == [1500, 1400, 1400, 1395]
    assert {update.progress for update, _ in sender.sent} == {0.3}
    assert sender.ended == []
    # The looks too soon (10, 25 and 50 s) stopped before the view: no route asked.
    assert live.looked == 4


async def test_near_a_stopped_pro_gets_at_most_four_updates_a_minute(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    """Apple's budget: a position every second for a minute, the pro standing within 2 km,
    sends one update every 15 s: four."""
    job, live, sender, updates, now = await near_world(db_session, world, guard)

    for second in range(60):
        now[0] = T0 + timedelta(seconds=second)
        live.views[job.id] = near(900, now[0])
        await updates.update_near(job.id)

    assert [(update.updated_at - T0).seconds for update, _ in sender.sent] == [0, 15, 30, 45]


async def test_near_beyond_the_near_distance_sends_nothing(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    job, live, sender, updates, now = await near_world(db_session, world, guard)

    for seconds, meters in ((0, 2001), (20, 2500), (40, 9000)):
        now[0] = T0 + timedelta(seconds=seconds)
        live.views[job.id] = near(meters, now[0])
        await updates.update_near(job.id)

    assert sender.sent == []


@pytest.mark.parametrize(
    "shown",
    [
        near(800, T0, LiveStage.ARRIVED),
        near(None, T0),  # no route: the road left is unknown
        None,  # no longer under way: the end is the cron's and the kick's, never this look's
    ],
    ids=["arrived", "no road left", "not under way"],
)
async def test_near_a_job_not_on_the_way_sends_nothing(
    db_session: AsyncSession,
    world: JobWorld,
    guard: RedisLiveUpdateGuard,
    shown: JobLiveOut | None,
) -> None:
    job, live, sender, updates, _ = await near_world(db_session, world, guard)
    live.views[job.id] = shown

    await updates.update_near(job.id)

    assert (sender.sent, sender.ended) == ([], [])
    assert await tokens_of(db_session, job) == {TOKEN}


@pytest.mark.parametrize("entry", [60, 120, 180], ids=["60 s", "120 s", "180 s"])
async def test_near_a_far_update_sent_never_keeps_the_near_path_out(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard, entry: int
) -> None:
    """#666 round 1 (the Gatekeeper's probe, on the real Redis guard): the cron sent 2.1 km at
    ETA minute 5, and the minute stays 5 as the pro nears, so the cron sends nothing more.
    Whichever cron minute first sees the pro within 2 km, the next position sends; the far
    positions before it send nothing."""
    job, live, sender, updates, now = await near_world(db_session, world, guard)

    def shown(seconds: int, meters: int) -> None:
        now[0] = T0 + timedelta(seconds=seconds)
        live.views[job.id] = near(meters, now[0], eta=330)  # ETA minute 5 throughout

    shown(0, 2100)
    await updates.update(job.id, at=now[0])  # the cron: sent
    for minute in range(60, entry + 1, 60):
        shown(minute, 1900 if minute == entry else 2050)
        await updates.update(job.id, at=now[0])  # the cron: the same minute, nothing sent
        if minute < entry:
            shown(minute + 10, 2040)
            await updates.update_near(job.id)  # a position, still far: nothing
    shown(entry + 10, 1880)
    await updates.update_near(job.id)  # the next position: sent

    assert [update.distance_meters for update, _ in sender.sent] == [2100, 1880]


async def test_near_the_guard_lets_the_near_path_in_after_any_update(
    guard: RedisLiveUpdateGuard,
) -> None:
    """The same probe on the guard alone: after the cron's update at ETA minute 5, cron runs
    at 60, 120 and 180 s with that minute again send nothing, and each time a near look may
    put its view together and send."""
    job_id, stage = uuid.uuid4(), LiveStage.ON_THE_WAY.value
    assert await guard.due(job_id, stage, 5, T0)  # 2.1 km

    for seconds, meters in ((60, 1900), (120, 1700), (180, 1500)):
        at = T0 + timedelta(seconds=seconds)
        assert not await guard.due(job_id, stage, 5, at)
        assert await guard.near_ready(job_id, at)
        assert await guard.due_near(job_id, stage, 5, at, meters)


async def test_near_updates_keep_the_cron_quiet_for_its_interval(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    """Apple's budget: a near update counts as the job's last update for the cron too, so the
    two paths together send at most one update per near interval."""
    job, live, sender, updates, now = await near_world(db_session, world, guard)
    live.views[job.id] = near(1500, T0)
    await updates.update_near(job.id)  # sent

    now[0] = T0 + timedelta(seconds=INTERVAL - 1)
    live.views[job.id] = near(1490, now[0])  # a new ETA minute, but within the interval
    await updates.update(job.id, at=now[0])

    assert [update.distance_meters for update, _ in sender.sent] == [1500]


async def test_near_two_looks_at_once_send_one_update(guard: RedisLiveUpdateGuard) -> None:
    """Two looks that both found an update could go (a look still running when the next
    position's was queued): the guard's own step lets the first through, then holds the
    interval whatever the road left."""
    job_id = uuid.uuid4()
    assert await guard.near_ready(job_id, T0)
    assert await guard.near_ready(job_id, T0)

    assert await guard.due_near(job_id, LiveStage.ON_THE_WAY.value, 2, T0, 1500)
    assert not await guard.due_near(job_id, LiveStage.ON_THE_WAY.value, 2, T0, 1500)
    later = T0 + timedelta(seconds=NEAR.interval_seconds - 1)
    assert not await guard.due_near(job_id, LiveStage.ON_THE_WAY.value, 1, later, 900)
    later = T0 + timedelta(seconds=NEAR.interval_seconds)
    assert await guard.due_near(job_id, LiveStage.ON_THE_WAY.value, 1, later, 900)


async def test_near_never_sends_a_stage_behind_the_one_sent(
    db_session: AsyncSession, world: JobWorld, guard: RedisLiveUpdateGuard
) -> None:
    """A near look whose view was put together before the check-in, done after the arrival
    went out, sends nothing: the lock screen never goes back to on the way."""
    job, live, sender, updates, now = await near_world(db_session, world, guard)
    live.views[job.id] = view(LiveStage.ARRIVED, at=T0)
    await updates.update(job.id)  # the check-in's kick: the arrival, sent

    now[0] = T0 + timedelta(seconds=30)
    live.views[job.id] = near(300, now[0])  # put together before the check-in, late
    await updates.update_near(job.id)

    assert [update.stage for update, _ in sender.sent] == [LiveStage.ARRIVED.value]


async def test_near_a_real_jobs_positions_reach_apns_with_the_live_view_only(
    db_session: AsyncSession, world: JobWorld, redis: Redis
) -> None:
    """As the worker wires it, from a real job, its positions and routes to what APNs gets:
    the first position within 2 km of road sends at once (the straight line to the address is
    over 10 km: the road left decides), the next one too soon asks nothing (not even Mapbox),
    and each one after the interval sends, the pro standing still or not. Each update carries
    the road left and the progress, and nothing of either person, the address or the arrival
    code."""
    settings = apns_settings(live_update_near_meters=2000, live_update_near_interval_seconds=15)
    apns, mapbox, now = FakeApns(), FakeMapbox(), [T0]
    sender = PushLiveUpdateSender(
        ApnsLiveActivitySender(
            ApnsCredentials.from_settings(settings), timeout_seconds=2.0, transport=apns.transport
        ),
        ExpoAndroidLiveSender(expo_recording([])),
    )
    ctx = worker_context(
        settings,
        db_session,
        redis,
        expo_recording([]),
        provider=mapbox,
        clock=lambda: now[0],
        sender=sender,
    )
    deps: LiveUpdateDeps = ctx["live_updates"]
    job = await on_the_way_job(db_session, world)
    await locate(db_session, world)
    iphone = await a_device(db_session, world.customer, DevicePlatform.IOS)
    await an_activity(db_session, job, iphone, TOKEN)
    store = location_store_of(deps.backend, settings)
    north = 0.0

    async def at_position(seconds: int, meters: float, moved: float) -> None:
        """The pro's position `moved` metres further, and the road left Mapbox answers."""
        nonlocal north
        now[0] = T0 + timedelta(seconds=seconds)
        north += moved
        mapbox.found = replace(drive(), distance_m=meters)
        here = position(now[0], lat=LAT + NORTH_120_M * north / 120)
        assert meters_between(Coordinate(lat=here.lat, lng=here.lng), DESTINATION) > 10_000
        assert await store.put(job.id, here, min_interval=timedelta(0), ttl_seconds=TTL)
        await send_live_update_near(ctx, str(job.id))

    try:
        await at_position(0, 2600.0, 0)  # beyond 2 km: nothing
        await at_position(10, 1500.0, 400)  # within: sent
        asked = len(mapbox.routes)
        await at_position(20, 1350.0, 150)  # 10 s on: nothing, not even Mapbox
        assert len(mapbox.routes) == asked
        await at_position(30, 1350.0, 0)  # 20 s on: sent
        await at_position(45, 1350.0, 0)  # 15 s on, stood still: sent
    finally:
        keys = [key async for key in redis.scan_iter(match=f"{KEY_PREFIX}*{job.id}*")]
        if keys:
            await redis.delete(*keys)

    bodies = apns.bodies()
    assert [body["aps"]["event"] for body in bodies] == ["update", "update", "update"]
    states = [body["aps"]["content-state"] for body in bodies]
    assert all(set(state) == CONTENT_STATE for state in states)
    assert [state["distanceMeters"] for state in states] == [1500, 1350, 1350]
    assert all(0 <= state["progress"] <= 0.5 for state in states)
    shown = [{k: v for k, v in state.items() if k != "jobPublicCode"} for state in states]
    wire = json.dumps(shown)
    for needle in (*NEEDLES, CODE, CUSTOMER_FIRST, CUSTOMER_LAST, LINE1, "cents", "price"):
        assert needle not in wire, needle
