"""The live updates of an ongoing job to its customer's lock screen (#596, PR 2b; Cesar
2026-11-23, the Foreman's answers 2026-11-24).

- What goes out: the live view (live.py) as a LiveUpdate (app/integrations/live_updates.py):
  no name, address, arrival code, amount or position.
- To whom: the job's customer only. The Live Activity tokens kept for the job (live_tokens.py)
  of devices still theirs (a phone can move to another account), and their Android devices.
- When: once per stage change, kicked after each step commits (On my way, the check-in, the
  start, done: `kick_live_update`), and while the pro is on the way, when the ETA in whole
  minutes changes, at most every LIVE_UPDATE_INTERVAL_SECONDS: a cron looks at every job on
  the way each minute (`send_live_updates`).
  - A cron run is timed by the minute it runs for, not by when a job's view is ready (a route
    from Mapbox, the jobs before it in the run): two runs a minute apart are 60 s apart, so
    with the defaults every run can send a changed minute.
  - A kicked run is timed by its view. So the first ETA after On my way (the stage goes out at
    once, often before any route) waits a full interval from that update.
  - Near the customer (#597, Cesar 2026-12-06): each position the pro sends that is kept
    queues a look at the job (`kick_near_live_update`, `update_near`). Once the road left is
    at most LIVE_UPDATE_NEAR_METERS, an update goes at most every
    LIVE_UPDATE_NEAR_INTERVAL_SECONDS, when the road left changed by
    LIVE_UPDATE_NEAR_MOVE_METERS since the last one sent (LiveNearRule): up to 4 a minute per
    job with the defaults, none while the pro stands still. The road left is the view's own,
    the distance the lock screen shows; the route behind it is asked again once the pro has
    moved ROUTE_REFRESH_DISTANCE_M or it is older than ROUTE_CACHE_SECONDS (route.py). The
    view is put together only when what was last sent lets the rule apply (`near_ready`).
- The guard decides: one key per job in the positions' Redis (the ETA is position-derived),
  for LIVE_UPDATE_STATE_TTL_SECONDS, holding the last stage, ETA minute and road left sent and
  when. One Lua step decides and records at once, so two runs never both send the same change.
  - Stages only move forward (transitions.py has no edge back; a check-in is never undone): a
    stage behind the one last sent is never sent. A run that read the job before a later step
    and answers after it (its route took a while) is stale, whatever its time.
  - A guard that cannot answer sends nothing: an update is never worth a flood.
- The end (#597): once the job is no longer under way (confirmed, cancelled, or disputed: the
  only ways out of its stages), its Live Activities get an `end` event, dismissed at once,
  sent while their tokens are kept: by a run for that job, and by the cron for every such
  job that still has tokens. A token goes once APNs accepted its end or answered it gone,
  once its activity can no longer be shown (ACTIVITY_LIFETIME after the token was kept), or
  once its iPhone is no longer the customer's. Any other stays, and the cron tries its end
  again a minute later: APNs refused it or could not be reached, it was not tried, its build
  is unknown, or APNs is not configured.
  - The delete itself decides, row by row: a token goes for its end only while it is still the
    one that was sent, and for its age or its iPhone as they stand then. So a token kept while
    the end was out (a registration that passed the job's live check just before the job
    ended, replacing a token or adding one) stays, and the next run ends it.
- A token APNs answers gone (410) is deleted at once; the job's other tokens stay.
- An update that did not go out is not tried again; the next one replaces it.
- Logs carry the job's id, the stage and counts, never a token or the payload.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Set
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.integrations.expo_push import ExpoPushSender
from app.integrations.live_updates import (
    ACTIVITY_LIFETIME,
    ActivityTarget,
    ApnsLiveActivitySender,
    ExpoAndroidLiveSender,
    LiveEnd,
    LiveTargets,
    LiveUpdate,
    LiveUpdateSender,
    PushLiveUpdateSender,
)
from app.integrations.mapbox import RouteProvider, provider_from_settings
from app.modules.devices.service import DeviceService
from app.modules.jobs.live import JobLiveConfig, JobLiveService
from app.modules.jobs.location import (
    KEY_PREFIX,
    LocationBackend,
    location_backend,
    location_store_of,
    utc_now,
)
from app.modules.jobs.location_guard import EphemeralRedisGuard, LocationStoreRefusedError
from app.modules.jobs.models import Job, JobStatus, LiveActivityToken
from app.modules.jobs.route import JobRouteConfig, JobRouteService, route_cache_of
from app.modules.jobs.schemas import JobLiveOut, LiveStage
from app.queue import JobQueue, enqueue

logger = logging.getLogger(__name__)

# The statuses a job is under way in (live.live_stage): a token of any other job is dropped.
LIVE_STATUSES: Final = (JobStatus.ON_THE_WAY, JobStatus.IN_PROGRESS, JobStatus.COMPLETED)

# The stages in the only order a job goes through them (live.live_stage).
STAGE_RANK: Final = {
    LiveStage.ON_THE_WAY: 0,
    LiveStage.ARRIVED: 1,
    LiveStage.WORKING: 2,
    LiveStage.DONE_WAITING_CONFIRM: 3,
}

# Decides and records in one step. KEYS[1]: the job's guard. ARGV: the stage, its rank, the ETA
# minute ('' when unknown), now and the interval (whole seconds), the key's lifetime, the road
# left in metres ('' when unknown). 1 when the update is due (and recorded as sent), 0 when it
# is not (nothing written): a later stage than the one recorded is due, an earlier one never,
# the same one when its ETA minute changed and the interval has passed.
_DUE_SCRIPT: Final = """
local stored = redis.call('HMGET', KEYS[1], 'rank', 'eta', 'sent')
local rank = tonumber(ARGV[2])
local due = false
if not stored[1] or rank > tonumber(stored[1]) then
  due = true
elseif rank == tonumber(stored[1]) and stored[2] ~= ARGV[3]
    and tonumber(ARGV[4]) - tonumber(stored[3]) >= tonumber(ARGV[5]) then
  due = true
end
if due then
  redis.call('HSET', KEYS[1], 'stage', ARGV[1], 'rank', ARGV[2], 'eta', ARGV[3], 'sent', ARGV[4],
    'meters', ARGV[7])
  redis.call('EXPIRE', KEYS[1], ARGV[6])
  return 1
end
return 0
"""

# The near rule (#597), in one step as above. ARGV: the stage, its rank, the ETA minute ('' when
# unknown), now, the near interval, the key's lifetime, the road left in metres, the near
# distance, the move. Due only within the near distance, and then: the first update of the job,
# or the same stage once the near interval has passed since the last update sent (whichever
# path sent it) and the road left changed by the move since. A stage behind the one recorded
# never goes.
_NEAR_SCRIPT: Final = """
local stored = redis.call('HMGET', KEYS[1], 'rank', 'sent', 'meters')
local meters = tonumber(ARGV[7])
if meters > tonumber(ARGV[8]) then
  return 0
end
if stored[1] then
  if tonumber(ARGV[2]) < tonumber(stored[1]) then
    return 0
  end
  if tonumber(ARGV[4]) - tonumber(stored[2]) < tonumber(ARGV[5]) then
    return 0
  end
  local last = tonumber(stored[3])
  if last and math.abs(meters - last) < tonumber(ARGV[9]) then
    return 0
  end
end
redis.call('HSET', KEYS[1], 'stage', ARGV[1], 'rank', ARGV[2], 'eta', ARGV[3], 'sent', ARGV[4],
  'meters', ARGV[7])
redis.call('EXPIRE', KEYS[1], ARGV[6])
return 1
"""


@dataclass(frozen=True)
class LiveNearRule:
    """When a position the pro sends may bring an update (#597): within `meters` of road left,
    at most once every `interval_seconds` per job, and only once the road left moved by
    `move_meters` since the last update sent. So this path sends at most 60 / interval_seconds
    updates a minute per job (4 with the defaults), and none while the pro stands still."""

    meters: int
    interval_seconds: int
    move_meters: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "LiveNearRule":
        return cls(
            meters=settings.live_update_near_meters,
            interval_seconds=settings.live_update_near_interval_seconds,
            move_meters=settings.live_update_near_move_meters,
        )


def guard_key(prefix: str, job_id: uuid.UUID) -> str:
    return f"{prefix}:live:{job_id}"


def _eta_minute(view: JobLiveOut) -> int | None:
    return None if view.eta_seconds is None else view.eta_seconds // 60


class LiveUpdateGuard(Protocol):
    """Every call may raise RedisError, OSError or LocationStoreRefusedError."""

    async def due(
        self,
        job_id: uuid.UUID,
        stage: str,
        eta_minute: int | None,
        now: datetime,
        *,
        meters: int | None = None,
    ) -> bool:
        """Whether an update of this stage and ETA minute goes out now, recorded as sent (with
        its road left, `meters`) when it does."""
        ...

    async def near_ready(self, job_id: uuid.UUID, now: datetime) -> bool:
        """Whether the near rule could let an update go now, from what was last sent: worth
        putting the view together for. `due_near` decides."""
        ...

    async def due_near(
        self, job_id: uuid.UUID, stage: str, eta_minute: int | None, now: datetime, meters: int
    ) -> bool:
        """Whether the near rule (LiveNearRule) sends this update now, recorded as sent when
        it does."""
        ...


class RedisLiveUpdateGuard:
    def __init__(
        self,
        redis: Redis,
        guard: EphemeralRedisGuard | None,
        *,
        interval_seconds: int,
        ttl_seconds: int,
        timeout_seconds: float,
        near: LiveNearRule,
        prefix: str = KEY_PREFIX,
    ) -> None:
        self._redis = redis
        self._guard = guard
        self._interval = interval_seconds
        self._ttl = ttl_seconds
        self._timeout = timeout_seconds
        self._near = near
        self._prefix = prefix
        self._script = redis.register_script(_DUE_SCRIPT)
        self._near_script = redis.register_script(_NEAR_SCRIPT)

    async def due(
        self,
        job_id: uuid.UUID,
        stage: str,
        eta_minute: int | None,
        now: datetime,
        *,
        meters: int | None = None,
    ) -> bool:
        async with asyncio.timeout(self._timeout):
            if self._guard is not None:
                await self._guard.require()
            answer = await self._script(
                keys=[guard_key(self._prefix, job_id)],
                args=[
                    stage,
                    STAGE_RANK[LiveStage(stage)],
                    "" if eta_minute is None else str(eta_minute),
                    int(now.timestamp()),
                    self._interval,
                    self._ttl,
                    "" if meters is None else str(meters),
                ],
            )
        return bool(answer)

    async def near_ready(self, job_id: uuid.UUID, now: datetime) -> bool:
        async with asyncio.timeout(self._timeout):
            if self._guard is not None:
                await self._guard.require()
            # As location.py's reads: on redis.asyncio, hmget is always awaitable.
            sent, meters = await self._redis.hmget(  # type: ignore[misc]
                guard_key(self._prefix, job_id), ["sent", "meters"]
            )
        if sent is None:
            return True
        if int(now.timestamp()) - int(sent) < self._near.interval_seconds:
            return False
        # The road left last sent is unknown (no route then), or near already.
        return not meters or int(meters) <= self._near.meters

    async def due_near(
        self, job_id: uuid.UUID, stage: str, eta_minute: int | None, now: datetime, meters: int
    ) -> bool:
        async with asyncio.timeout(self._timeout):
            if self._guard is not None:
                await self._guard.require()
            answer = await self._near_script(
                keys=[guard_key(self._prefix, job_id)],
                args=[
                    stage,
                    STAGE_RANK[LiveStage(stage)],
                    "" if eta_minute is None else str(eta_minute),
                    int(now.timestamp()),
                    self._near.interval_seconds,
                    self._ttl,
                    meters,
                    self._near.meters,
                    self._near.move_meters,
                ],
            )
        return bool(answer)


class LiveViews(Protocol):
    async def current(self, job_id: uuid.UUID) -> JobLiveOut | None:
        """The live view of a job under way; None otherwise (JobLiveService.current)."""
        ...

    async def public_code(self, job_id: uuid.UUID) -> str | None:
        """The code of the job's request, whatever its status; None for an unknown job."""
        ...


class LiveUpdateService:
    def __init__(
        self,
        session: AsyncSession,
        live: LiveViews,
        guard: LiveUpdateGuard,
        sender: LiveUpdateSender,
        devices: DeviceService,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._session = session
        self._live = live
        self._guard = guard
        self._sender = sender
        self._devices = devices
        self._clock = clock

    async def update(self, job_id: uuid.UUID, *, at: datetime | None = None) -> None:
        """Sends the job's update when it is due; for a job not under way, ends its Live
        Activities instead (`end`). `at` times the update for the guard (a cron run's minute);
        by default, when its view was made."""
        view = await self._live.current(job_id)
        if view is None:
            await self.end(job_id)
            return
        due = await self._asked(
            job_id,
            self._guard.due(
                job_id,
                view.stage.value,
                _eta_minute(view),
                view.updated_at if at is None else at,
                meters=view.distance_meters,
            ),
        )
        if due:
            await self._send(job_id, view)

    async def update_near(self, job_id: uuid.UUID) -> None:
        """A position the pro just sent (#597): the job's update goes now when the pro is near
        and the near rule lets it (LiveNearRule). Only on the way: the stages, and the end,
        have their own runs. The view is put together only when the rule could let it go."""
        if not await self._asked(job_id, self._guard.near_ready(job_id, self._clock())):
            return
        view = await self._live.current(job_id)
        if view is None or view.stage is not LiveStage.ON_THE_WAY or view.distance_meters is None:
            return
        due = await self._asked(
            job_id,
            self._guard.due_near(
                job_id, view.stage.value, _eta_minute(view), view.updated_at, view.distance_meters
            ),
        )
        if due:
            await self._send(job_id, view)

    async def _asked(self, job_id: uuid.UUID, question: Awaitable[bool]) -> bool:
        """The guard's answer; False, logged, when it cannot answer."""
        ids = {"job_id": str(job_id)}
        try:
            return await question
        except LocationStoreRefusedError as refused:
            logger.error("live_update_guard_refused", extra={**ids, "reason": refused.reason})
        except (RedisError, OSError):  # OSError includes TimeoutError
            logger.error("live_update_guard_unavailable", extra=ids)
        return False

    async def _send(self, job_id: uuid.UUID, view: JobLiveOut) -> None:
        ids = {"job_id": str(job_id)}
        targets = await self._targets(job_id)
        await self._session.commit()  # nothing is held while the update goes out
        if targets.empty:
            return
        update = LiveUpdate(
            job_id=job_id,
            job_public_code=view.job_public_code,
            stage=view.stage.value,
            eta_seconds=view.eta_seconds,
            distance_meters=view.distance_meters,
            progress=view.progress,
            updated_at=view.updated_at,
        )
        gone = await self._sender.send(update, targets)
        logger.info(
            "live_update_sent",
            extra={
                **ids,
                "stage": view.stage.value,
                "activities": len(targets.activities),
                "android": len(targets.android_tokens),
            },
        )
        await self._drop_gone(job_id, gone)

    async def end(self, job_id: uuid.UUID) -> int:
        """Ends the Live Activities of a job no longer under way: one `end` per activity of an
        iPhone still the customer's, kept within ACTIVITY_LIFETIME, sent while its token is
        kept (APNs needs it to end the activity). Then the tokens done with go (`_forget`);
        those whose end is worth another try (`LiveUpdateSender.end`), and any kept meanwhile,
        stay for the next run. The tokens deleted."""
        now = self._clock()
        kept_since = now - ACTIVITY_LIFETIME
        activities = await self._activities(job_id, kept_since=kept_since)
        code = await self._live.public_code(job_id) if activities else None
        await self._session.commit()  # nothing is held while the end goes out
        done: frozenset[str] = frozenset()
        if activities and code is not None:
            ended = LiveEnd(job_id=job_id, job_public_code=code, ended_at=now)
            done = await self._sender.end(ended, activities)
        again = {target.token for target in activities} - done
        if activities:
            logger.info(
                "live_update_ended",
                extra={
                    "job_id": str(job_id),
                    "activities": len(activities),
                    "try_again": len(again),
                },
            )
        return await self._forget(job_id, done=done, kept_since=kept_since)

    async def _targets(self, job_id: uuid.UUID) -> LiveTargets:
        customer_id = await self._customer_of(job_id)
        if customer_id is None:
            return LiveTargets(activities=(), android_tokens=())
        android = await self._devices.androids_of(customer_id)
        return LiveTargets(
            activities=await self._activities(job_id, customer_id),
            android_tokens=tuple(target.expo_push_token for target in android),
        )

    async def _customer_of(self, job_id: uuid.UUID) -> uuid.UUID | None:
        return await self._session.scalar(select(Job.customer_id).where(Job.id == job_id))

    async def _activities(
        self,
        job_id: uuid.UUID,
        customer_id: uuid.UUID | None = None,
        *,
        kept_since: datetime | None = None,
    ) -> tuple[ActivityTarget, ...]:
        """The job's Live Activities on iPhones still its customer's, each with its build; with
        `kept_since`, only those whose token was kept since then."""
        if customer_id is None:
            customer_id = await self._customer_of(job_id)
        if customer_id is None:
            return ()
        iphones = {target.device_id for target in await self._devices.iphones_of(customer_id)}
        if not iphones:
            return ()
        query = (
            select(LiveActivityToken.token, LiveActivityToken.app_variant)
            .where(LiveActivityToken.job_id == job_id)
            .where(LiveActivityToken.device_id.in_(iphones))
            .order_by(LiveActivityToken.device_id)
        )
        if kept_since is not None:
            query = query.where(LiveActivityToken.updated_at >= kept_since)
        rows = await self._session.execute(query)
        return tuple(ActivityTarget(token=token, variant=variant) for token, variant in rows)

    async def _drop_gone(self, job_id: uuid.UUID, gone: frozenset[str]) -> None:
        """Deletes the job's tokens APNs answered gone (410)."""
        if not gone:
            return
        result = await self._session.execute(
            delete(LiveActivityToken)
            .where(LiveActivityToken.job_id == job_id)
            .where(LiveActivityToken.token.in_(gone))
        )
        await self._session.commit()
        count = result.rowcount  # type: ignore[attr-defined]  # CursorResult of a DELETE
        logger.info("live_activity_tokens_gone", extra={"job_id": str(job_id), "count": count})

    async def _forget(self, job_id: uuid.UUID, *, done: Set[str], kept_since: datetime) -> int:
        """Deletes the job's tokens done with, each decided as it is deleted: a token whose end
        APNs took (`done`, matched by value: a token replaced meanwhile is another one, never
        sent), one kept before `kept_since`, one of a device no longer the customer's iPhone. A
        token kept since the targets were read matches none of these and stays."""
        customer = select(Job.customer_id).where(Job.id == job_id).scalar_subquery()
        gone_when = [
            LiveActivityToken.updated_at < kept_since,
            LiveActivityToken.device_id.not_in(DeviceService.iphone_ids_of(customer)),
        ]
        if done:
            gone_when.append(LiveActivityToken.token.in_(done))
        statement = (
            delete(LiveActivityToken)
            .where(LiveActivityToken.job_id == job_id)
            .where(or_(*gone_when))
        )
        result = await self._session.execute(statement)
        await self._session.commit()
        count: int = result.rowcount  # type: ignore[attr-defined]  # CursorResult of a DELETE
        if count:
            logger.info(
                "live_activity_tokens_dropped", extra={"job_id": str(job_id), "count": count}
            )
        return count


async def kick_live_update(
    queue: JobQueue, job_id: uuid.UUID, stage: str, *, timeout_seconds: float
) -> None:
    """Queues the update of a stage the job just reached, after the step committed: one job per
    job and stage. A queue that fails is logged and never fails the step; the stage shows on
    the next update or when the app reads the view."""
    try:
        await enqueue(
            queue,
            "send_live_update",
            str(job_id),
            job_id=f"live-update:{job_id}:{stage}",
            timeout_seconds=timeout_seconds,
        )
    except (TimeoutError, RedisError, OSError):
        logger.error("live_update_enqueue_failed", extra={"job_id": str(job_id), "stage": stage})


async def kick_near_live_update(
    queue: JobQueue, job_id: uuid.UUID, *, timeout_seconds: float
) -> None:
    """Queues a look at the job's update after its pro's position was kept (#597): one job
    queued per job at a time. The worker decides whether anything goes out (`update_near`).
    A queue that fails is logged and never fails the position."""
    try:
        await enqueue(
            queue,
            "send_live_update_near",
            str(job_id),
            job_id=f"live-near:{job_id}",
            timeout_seconds=timeout_seconds,
        )
    except (TimeoutError, RedisError, OSError):
        logger.error("live_update_near_enqueue_failed", extra={"job_id": str(job_id)})


# The worker side.


@dataclass(frozen=True)
class LiveUpdateDeps:
    settings: Settings
    sessions: async_sessionmaker[AsyncSession]
    backend: LocationBackend | None
    provider: RouteProvider
    sender: LiveUpdateSender
    clock: Callable[[], datetime] = utc_now

    @classmethod
    def from_context(cls, ctx: dict[str, Any]) -> "LiveUpdateDeps | None":
        """None in a context the worker's startup did not build (the demo seed runs queued
        tasks inline): the live updates then send nothing."""
        deps: LiveUpdateDeps | None = ctx.get("live_updates")
        return deps


def live_update_deps(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    queue_redis: Redis | None,
    push_sender: ExpoPushSender,
) -> LiveUpdateDeps:
    """What the worker's live updates use, built once at its startup (app.worker). Without
    ARQ's Redis (only a test's bare context) there are no positions, and nothing is sent."""
    return LiveUpdateDeps(
        settings=settings,
        sessions=sessions,
        backend=None if queue_redis is None else location_backend(settings, queue_redis),
        provider=provider_from_settings(settings),
        sender=PushLiveUpdateSender(
            ApnsLiveActivitySender.from_settings(settings), ExpoAndroidLiveSender(push_sender)
        ),
    )


def _service(deps: LiveUpdateDeps, session: AsyncSession) -> LiveUpdateService:
    settings = deps.settings
    store = location_store_of(deps.backend, settings)
    routes = JobRouteService(
        session,
        JobRouteConfig.from_settings(settings),
        store,
        route_cache_of(deps.backend, settings),
        deps.provider,
        deps.clock,
    )
    live = JobLiveService(session, JobLiveConfig.from_settings(settings), store, routes, deps.clock)
    guard: LiveUpdateGuard = (
        _NoGuard()
        if deps.backend is None
        else RedisLiveUpdateGuard(
            deps.backend.redis,
            deps.backend.guard,
            interval_seconds=settings.live_update_interval_seconds,
            ttl_seconds=settings.live_update_state_ttl_seconds,
            timeout_seconds=settings.pro_location_timeout_seconds,
            near=LiveNearRule.from_settings(settings),
        )
    )
    devices = DeviceService(session, settings.push_max_devices_per_user)
    return LiveUpdateService(session, live, guard, deps.sender, devices, deps.clock)


class _NoGuard:
    """Without the positions' Redis (LOCATION_REDIS_URL missing where it is required) nothing
    can be remembered, so nothing is sent."""

    async def due(
        self,
        job_id: uuid.UUID,
        stage: str,
        eta_minute: int | None,
        now: datetime,
        *,
        meters: int | None = None,
    ) -> bool:
        raise LocationStoreRefusedError("not_configured")

    async def near_ready(self, job_id: uuid.UUID, now: datetime) -> bool:
        raise LocationStoreRefusedError("not_configured")

    async def due_near(
        self, job_id: uuid.UUID, stage: str, eta_minute: int | None, now: datetime, meters: int
    ) -> bool:
        raise LocationStoreRefusedError("not_configured")


async def send_live_update(ctx: dict[str, Any], job_id: str) -> None:
    """One job's update, kicked by a stage change."""
    deps = LiveUpdateDeps.from_context(ctx)
    if deps is None:
        logger.info("live_updates_not_configured", extra={"job_id": job_id})
        return
    async with deps.sessions() as session:
        await _service(deps, session).update(uuid.UUID(job_id))


async def send_live_update_near(ctx: dict[str, Any], job_id: str) -> None:
    """One job's look at its update, kicked by a position its pro sent (#597)."""
    deps = LiveUpdateDeps.from_context(ctx)
    if deps is None:
        logger.info("live_updates_not_configured", extra={"job_id": job_id})
        return
    async with deps.sessions() as session:
        await _service(deps, session).update_near(uuid.UUID(job_id))


async def send_live_updates(ctx: dict[str, Any]) -> None:
    """The cron, every minute (app.worker)."""
    deps = LiveUpdateDeps.from_context(ctx)
    if deps is None:
        logger.info("live_updates_not_configured")
        return
    # The minute this run is for (app.worker runs it at the start of every minute), not when
    # each job's view is ready: runs a minute apart are an interval apart, however long a
    # route or the jobs before it took.
    minute = deps.clock().replace(second=0, microsecond=0)
    async with deps.sessions() as session:
        jobs, dropped = await sweep_live_updates(session, _service(deps, session), at=minute)
    logger.info("live_updates_swept", extra={"jobs": jobs, "tokens_dropped": dropped})


async def sweep_live_updates(
    session: AsyncSession, service: LiveUpdateService, *, at: datetime
) -> tuple[int, int]:
    """Gives each job on the way (the stage whose ETA moves) its update when due, timed `at`
    (the run's minute), then ends the Live Activities of every job no longer under way that
    still has tokens (the tokens done with deleted after, the others tried again by the next
    run): (jobs looked at, tokens dropped). The updates go first: while APNs is down, ends
    kept for another try each wait out the send timeout, and must not use up the run's time
    before the jobs on the way, Android's included, get theirs (Vault, #662)."""
    over = select(Job.id).where(Job.status.not_in(LIVE_STATUSES))
    ended = list(
        await session.scalars(
            select(LiveActivityToken.job_id)
            .distinct()
            .where(LiveActivityToken.job_id.in_(over))
            .order_by(LiveActivityToken.job_id)
        )
    )
    tracked = list(
        await session.scalars(
            select(Job.id).where(Job.status == JobStatus.ON_THE_WAY, Job.checked_in_at.is_(None))
        )
    )
    await session.commit()
    for job_id in tracked:
        await service.update(job_id, at=at)
    dropped = 0
    for job_id in ended:
        dropped += await service.end(job_id)
    return len(tracked), dropped
