import asyncio
import importlib
import uuid
from collections.abc import AsyncIterator, Awaitable, Iterator
from types import ModuleType
from typing import Any, cast

import pytest
from arq import func
from arq.connections import ArqRedis
from arq.worker import Function, Worker, create_worker
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy.exc import ProgrammingError

import app.worker as app_worker
from app.config import Settings, get_settings
from app.integrations.live_updates import PushLiveUpdateSender
from app.integrations.mapbox import MapboxRouteProvider, UnconfiguredRouteProvider
from app.integrations.stripe_payments import StripePaymentsClient
from app.integrations.stripe_transfers import StripeTransfersClient
from app.modules.accounts.tasks import retry_account_cleanups
from app.modules.chat.tasks import purge_chat_originals
from app.modules.dispatch.tasks import dispatch_request, redispatch_stalled_requests
from app.modules.jobs.live_updates import LiveUpdateDeps, send_live_updates
from app.modules.jobs.tasks import auto_confirm_jobs
from app.modules.media.resweep import requeue_stale_media_copies
from app.modules.notifications.push_tasks import check_push_receipts
from app.modules.payments.cancel_refund_tasks import retry_cancel_refunds
from app.modules.payments.tasks import cancel_unpaid_payments
from app.modules.payments.transfer_tasks import check_transfer_reversals, release_confirmed_jobs
from app.modules.profile_photos.tasks import copy_profile_photos
from app.modules.quotes.tasks import expire_quotes
from app.modules.requests.tasks import SANITIZE_SPARE_TRIES
from app.modules.tips.tasks import cancel_unpaid_tips
from app.modules.tips.transfer_tasks import (
    check_tip_transfer_reversals,
    release_succeeded_tips,
)
from app.modules.uploads.tasks import sweep_orphan_uploads
from app.worker import WorkerSettings, every
from tests.conftest import make_settings


@pytest.fixture
def worker_module(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    # WorkerSettings reads REDIS_URL at import time, like the real `arq` process does.
    monkeypatch.setenv("DATABASE_URL", "postgresql://test:test@localhost:5432/test")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    get_settings.cache_clear()
    import app.worker

    yield importlib.reload(app.worker)
    get_settings.cache_clear()


def test_worker_registers_at_least_one_function(worker_module: ModuleType) -> None:
    # ARQ refuses to start with zero functions.
    assert worker_module.WorkerSettings.functions


async def test_ping_task_answers_pong(worker_module: ModuleType) -> None:
    assert await worker_module.ping({}) == "pong"


# No job result in Redis (#176): a failed job's result is its pickled exception, and a database
# error's text holds its SQL statement with literals.


def test_every_worker_function_discards_results() -> None:
    for function in WorkerSettings.functions:
        # A bare coroutine would take the worker's default: register it with discarding_result.
        assert isinstance(function, Function), function
        assert (function.keep_result_s, function.keep_result_forever) == (0, False), function.name
    for job in WorkerSettings.cron_jobs:
        assert (job.keep_result_s, job.keep_result_forever) == (0, False), job.name
    # ARQ writes its own result for a job that fails before it runs, with the worker's default.
    assert (WorkerSettings.keep_result, WorkerSettings.keep_result_forever) == (0, False)


def test_registration_keeps_names_tries_and_timeouts() -> None:
    functions = {
        f.name: (f.max_tries, f.timeout_s)
        for f in WorkerSettings.functions
        if isinstance(f, Function)
    }

    # None: the worker's own default, as when the coroutine was registered bare.
    assert functions == {
        "ping": (None, None),
        "dispatch_request": (None, None),
        # One run per kick (#478): the re-dispatch sweep is its retry.
        "redispatch_for_pro": (1, None),
        "send_push": (get_settings().push_max_attempts, None),
        "sanitize_request_media": (
            get_settings().media_sanitize_max_tries + SANITIZE_SPARE_TRIES,
            get_settings().media_sanitize_job_timeout_seconds,
        ),
        "sanitize_job_photos": (
            get_settings().media_sanitize_max_tries + SANITIZE_SPARE_TRIES,
            get_settings().media_sanitize_job_timeout_seconds,
        ),
        "sanitize_dispute_photos": (
            get_settings().media_sanitize_max_tries + SANITIZE_SPARE_TRIES,
            get_settings().media_sanitize_job_timeout_seconds,
        ),
        "sanitize_profile_photos": (
            get_settings().media_sanitize_max_tries + SANITIZE_SPARE_TRIES,
            get_settings().media_sanitize_job_timeout_seconds,
        ),
        "process_stripe_event": (get_settings().stripe_webhook_max_attempts, None),
        # One try: each run that reaches Mapbox is a billed call (#384).
        "geocode_address": (1, None),
        # One run per queued confirmation (#68): the sweep is its retry.
        "release_transfer": (1, None),
        # One run per tip that succeeded (#273 PR A2): its sweep is the retry.
        "release_tip_transfer": (1, None),
        # Tried again while Resend or Stripe is unavailable (#62).
        "send_payment_receipt": (get_settings().receipt_email_max_attempts, None),
        "send_tip_receipt": (get_settings().receipt_email_max_attempts, None),
        # One run per cancel (#69): the sweep is its retry.
        "refund_cancellation": (1, None),
        # One run per account deletion (#97): the sweep is its retry.
        "clean_up_deleted_account": (1, None),
        # One try: a live update is best effort, the next one replaces it (#596).
        "send_live_update": (1, None),
        # One try per position kept near the customer (#597): the next one is the retry.
        "send_live_update_near": (1, None),
    }


def test_cron_jobs_keep_names_cadences_and_timeouts() -> None:
    crons = {
        job.name: (job.coroutine, job.minute, job.timeout_s, job.max_tries)
        for job in WorkerSettings.cron_jobs
    }

    # max_tries 1: ARQ's own default for a cron; the next run is the retry.
    assert crons == {
        "cron:send_live_updates": (
            send_live_updates,
            every(1),
            get_settings().live_update_sweep_timeout_seconds,
            1,
        ),
        "cron:check_push_receipts": (
            check_push_receipts,
            every(get_settings().push_receipt_check_minutes),
            None,
            1,
        ),
        "cron:requeue_stale_media_copies": (
            requeue_stale_media_copies,
            every(get_settings().media_sanitize_resweep_minutes),
            get_settings().media_sanitize_resweep_timeout_seconds,
            1,
        ),
        # Profile photos' safe copies (#655): the backfill, each new photo, the unused ones.
        "cron:copy_profile_photos": (
            copy_profile_photos,
            every(get_settings().profile_photo_copy_minutes),
            get_settings().profile_photo_copy_timeout_seconds,
            1,
        ),
        "cron:sweep_orphan_uploads": (
            sweep_orphan_uploads,
            every(get_settings().orphan_upload_sweep_minutes),
            get_settings().orphan_upload_sweep_timeout_seconds,
            1,
        ),
        "cron:redispatch_stalled_requests": (
            redispatch_stalled_requests,
            every(get_settings().redispatch_sweep_minutes),
            get_settings().redispatch_sweep_timeout_seconds,
            1,
        ),
        "cron:expire_quotes": (
            expire_quotes,
            every(get_settings().quote_expiry_sweep_minutes),
            get_settings().quote_expiry_timeout_seconds,
            1,
        ),
        "cron:cancel_unpaid_payments": (
            cancel_unpaid_payments,
            every(get_settings().payment_unpaid_sweep_minutes),
            get_settings().payment_unpaid_sweep_timeout_seconds,
            1,
        ),
        # Tips left unpaid (#273): the unpaid payments' cadence and timeout.
        "cron:cancel_unpaid_tips": (
            cancel_unpaid_tips,
            every(get_settings().payment_unpaid_sweep_minutes),
            get_settings().payment_unpaid_sweep_timeout_seconds,
            1,
        ),
        "cron:purge_chat_originals": (
            purge_chat_originals,
            every(get_settings().chat_original_purge_minutes),
            get_settings().chat_original_purge_timeout_seconds,
            1,
        ),
        "cron:auto_confirm_jobs": (
            auto_confirm_jobs,
            every(get_settings().job_auto_confirm_sweep_minutes),
            get_settings().job_auto_confirm_sweep_timeout_seconds,
            1,
        ),
        "cron:release_confirmed_jobs": (
            release_confirmed_jobs,
            every(get_settings().transfer_release_sweep_minutes),
            get_settings().transfer_release_sweep_timeout_seconds,
            1,
        ),
        # The reversal check's recovery (#416 r2): the release sweep's cadence and timeout.
        "cron:check_transfer_reversals": (
            check_transfer_reversals,
            every(get_settings().transfer_release_sweep_minutes),
            get_settings().transfer_release_sweep_timeout_seconds,
            1,
        ),
        # The tips' transfers (#273 PR A2): the job transfers' cadence and timeout.
        "cron:release_succeeded_tips": (
            release_succeeded_tips,
            every(get_settings().transfer_release_sweep_minutes),
            get_settings().transfer_release_sweep_timeout_seconds,
            1,
        ),
        "cron:check_tip_transfer_reversals": (
            check_tip_transfer_reversals,
            every(get_settings().transfer_release_sweep_minutes),
            get_settings().transfer_release_sweep_timeout_seconds,
            1,
        ),
        "cron:retry_cancel_refunds": (
            retry_cancel_refunds,
            every(get_settings().cancel_refund_sweep_minutes),
            get_settings().cancel_refund_sweep_timeout_seconds,
            1,
        ),
        "cron:retry_account_cleanups": (
            retry_account_cleanups,
            every(get_settings().account_deletion_sweep_minutes),
            get_settings().account_deletion_sweep_timeout_seconds,
            1,
        ),
    }


def test_worker_registers_expire_quotes_without_results(
    worker_module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cadence and the timeout come from the settings, read when the worker starts.
    monkeypatch.setenv("QUOTE_EXPIRY_SWEEP_MINUTES", "20")
    monkeypatch.setenv("QUOTE_EXPIRY_TIMEOUT_SECONDS", "111")
    get_settings.cache_clear()
    module = importlib.reload(worker_module)

    [job] = [j for j in module.WorkerSettings.cron_jobs if j.coroutine is expire_quotes]
    assert job.name == "cron:expire_quotes"
    assert (job.keep_result_s, job.keep_result_forever) == (0, False)
    assert job.minute == {0, 20, 40}
    assert job.timeout_s == 111


def test_worker_registers_cancel_unpaid_payments_without_results(
    worker_module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cadence and the timeout come from the settings, read when the worker starts.
    monkeypatch.setenv("PAYMENT_UNPAID_SWEEP_MINUTES", "15")
    monkeypatch.setenv("PAYMENT_UNPAID_SWEEP_TIMEOUT_SECONDS", "222")
    get_settings.cache_clear()
    module = importlib.reload(worker_module)

    [job] = [j for j in module.WorkerSettings.cron_jobs if j.coroutine is cancel_unpaid_payments]
    assert job.name == "cron:cancel_unpaid_payments"
    assert (job.keep_result_s, job.keep_result_forever) == (0, False)
    assert job.minute == {0, 15, 30, 45}
    assert job.timeout_s == 222


def test_worker_registers_release_confirmed_jobs_without_results(
    worker_module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #68: the cadence and the timeout come from the settings, read when the worker starts.
    monkeypatch.setenv("TRANSFER_RELEASE_SWEEP_MINUTES", "20")
    monkeypatch.setenv("TRANSFER_RELEASE_SWEEP_TIMEOUT_SECONDS", "444")
    get_settings.cache_clear()
    module = importlib.reload(worker_module)

    [job] = [j for j in module.WorkerSettings.cron_jobs if j.coroutine is release_confirmed_jobs]
    assert job.name == "cron:release_confirmed_jobs"
    assert (job.keep_result_s, job.keep_result_forever) == (0, False)
    assert job.minute == {0, 20, 40}
    assert job.timeout_s == 444


def test_worker_registers_purge_chat_originals_without_results(
    worker_module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #72: the cadence and the timeout come from the settings, read when the worker starts.
    monkeypatch.setenv("CHAT_ORIGINAL_PURGE_MINUTES", "30")
    monkeypatch.setenv("CHAT_ORIGINAL_PURGE_TIMEOUT_SECONDS", "333")
    get_settings.cache_clear()
    module = importlib.reload(worker_module)

    [job] = [j for j in module.WorkerSettings.cron_jobs if j.coroutine is purge_chat_originals]
    assert job.name == "cron:purge_chat_originals"
    assert (job.keep_result_s, job.keep_result_forever) == (0, False)
    assert job.minute == {0, 30}
    assert job.timeout_s == 333


def test_worker_registers_auto_confirm_jobs_without_results(
    worker_module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cadence and the timeout come from the settings, read when the worker starts.
    monkeypatch.setenv("JOB_AUTO_CONFIRM_SWEEP_MINUTES", "20")
    monkeypatch.setenv("JOB_AUTO_CONFIRM_SWEEP_TIMEOUT_SECONDS", "333")
    get_settings.cache_clear()
    module = importlib.reload(worker_module)

    [job] = [j for j in module.WorkerSettings.cron_jobs if j.coroutine is auto_confirm_jobs]
    assert job.name == "cron:auto_confirm_jobs"
    assert (job.keep_result_s, job.keep_result_forever) == (0, False)
    assert job.minute == {0, 20, 40}
    assert job.timeout_s == 333


def test_auto_confirm_settings_defaults() -> None:
    # Cesar 2026-10-29 (epic #272): keep the 48 h auto-confirm.
    settings = make_settings()
    assert settings.job_auto_confirm_after_hours == 48
    assert settings.job_auto_confirm_sweep_minutes == 15
    assert settings.job_auto_confirm_sweep_timeout_seconds == 840


@pytest.mark.parametrize(
    "field",
    [
        "job_auto_confirm_after_hours",
        "job_auto_confirm_sweep_minutes",
        "job_auto_confirm_sweep_timeout_seconds",
    ],
)
def test_auto_confirm_settings_must_be_positive(field: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(**{field: 0})


def test_auto_confirm_sweep_runs_at_most_hourly() -> None:
    with pytest.raises(ValidationError):
        make_settings(job_auto_confirm_sweep_minutes=61)


@pytest.mark.parametrize("value", ["0", "-1"])
def test_unpaid_cancel_window_must_be_positive(value: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(payment_unpaid_cancel_after_seconds=int(value))


async def test_startup_gives_the_live_updates_the_workers_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """send_live_update and send_live_updates (#596) read ctx["live_updates"]: built at
    startup on the worker's session factory and on its Redis (the positions' outside staging
    and production, LOCATION_REDIS_URL's there), with both senders."""
    monkeypatch.setattr(app_worker, "configure_logging", lambda level: None)
    monkeypatch.setattr(app_worker, "init_sentry", lambda settings: None)
    settings = make_settings()
    monkeypatch.setattr(app_worker, "get_settings", lambda: settings)
    redis = Redis.from_url(settings.redis_url)
    ctx: dict[str, Any] = {"redis": redis}
    try:
        await app_worker.startup(ctx)
        await app_worker.shutdown(ctx)
    finally:
        await redis.aclose()

    deps = ctx["live_updates"]
    assert isinstance(deps, LiveUpdateDeps)
    assert deps.sessions is ctx["session_factory"]
    assert deps.backend is not None
    assert deps.backend.redis is redis
    assert isinstance(deps.sender, PushLiveUpdateSender)


async def test_startup_gives_the_sweep_a_stripe_client_only_with_a_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The unpaid payment sweep reads ctx["stripe_payments"] and the transfers to the pros
    (#68) ctx["stripe_transfers"]: a client with the secret key, None without it."""
    monkeypatch.setattr(app_worker, "configure_logging", lambda level: None)
    monkeypatch.setattr(app_worker, "init_sentry", lambda settings: None)
    contexts: list[dict[str, Any]] = []
    for key in (None, "sk_test_fixture-not-a-real-key"):
        settings = make_settings(stripe_secret_key=key)
        monkeypatch.setattr(app_worker, "get_settings", lambda settings=settings: settings)
        ctx: dict[str, Any] = {}
        await app_worker.startup(ctx)
        await app_worker.shutdown(ctx)
        contexts.append(ctx)

    without_key, with_key = contexts
    assert without_key["stripe_payments"] is None
    assert isinstance(with_key["stripe_payments"], StripePaymentsClient)
    assert without_key["stripe_transfers"] is None
    assert isinstance(with_key["stripe_transfers"], StripeTransfersClient)


async def test_startup_gives_the_geocode_task_mapbox_only_with_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """geocode_address (#384) reads ctx["address_geocoder"]: the Mapbox client with the
    token, the stand-in whose every call is unavailable without it."""
    monkeypatch.setattr(app_worker, "configure_logging", lambda level: None)
    monkeypatch.setattr(app_worker, "init_sentry", lambda settings: None)
    geocoders: list[object] = []
    for token in (None, "pk.test-mapbox-token-not-real"):
        settings = make_settings(mapbox_access_token=token)
        monkeypatch.setattr(app_worker, "get_settings", lambda settings=settings: settings)
        ctx: dict[str, Any] = {}
        await app_worker.startup(ctx)
        await app_worker.shutdown(ctx)
        geocoders.append(ctx["address_geocoder"])

    without_token, with_token = geocoders
    assert isinstance(without_token, UnconfiguredRouteProvider)
    assert isinstance(with_token, MapboxRouteProvider)


@pytest.fixture
async def redis() -> AsyncIterator[ArqRedis]:
    """The real Redis of REDIS_URL, on a private queue whose keys are deleted afterwards."""
    client = ArqRedis.from_url(Settings().redis_url)
    client.default_queue_name = f"test-worker-{uuid.uuid4().hex}"
    try:
        yield client
    finally:
        keys = [key async for key in client.scan_iter(match=f"*{client.default_queue_name}*")]
        await client.delete(client.default_queue_name, *keys)
        await client.aclose()


async def redis_contents(redis: ArqRedis) -> bytes:
    """Every key and value in Redis: where a leaked literal would show."""
    chunks: list[bytes] = []
    async for key in redis.scan_iter(count=1_000):
        chunks.append(key)
        kind = (await redis.type(key)).decode()
        if kind == "string":
            chunks.append(await redis.get(key) or b"")
        elif kind == "hash":
            # cast: redis-py types these replies as sync or async; this client is async.
            pairs = await cast("Awaitable[dict[bytes, bytes]]", redis.hgetall(key))
            for field, value in pairs.items():
                chunks += [field, value]
        elif kind == "list":
            chunks += await cast("Awaitable[list[bytes]]", redis.lrange(key, 0, -1))
        elif kind == "set":
            chunks += list(await cast("Awaitable[set[bytes]]", redis.smembers(key)))
        elif kind == "zset":
            chunks += await redis.zrange(key, 0, -1)
    return b"|".join(chunks)


def failing_database(canary: str) -> dict[str, object]:
    """A job context whose database refuses a statement holding `canary` as a literal."""

    def session_factory() -> None:
        # Only an error's text: the statement never reaches a database.
        statement = f"UPDATE service_requests SET description = '{canary}'"  # noqa: S608
        raise ProgrammingError(statement, {"description": canary}, Exception("permission denied"))

    return {"session_factory": session_factory}


async def run_burst(worker: Worker) -> None:
    async with asyncio.timeout(15):
        await worker.async_run()


def burst_worker(redis: ArqRedis, ctx: dict[str, object], **overrides: object) -> Worker:
    """The worker as WorkerSettings builds it, on the private queue, without its cron jobs and
    startup (the context is the test's)."""
    options: dict[str, object] = {
        "redis_pool": redis,
        "queue_name": redis.default_queue_name,
        "burst": True,
        "handle_signals": False,
        "poll_delay": 0.01,
        "cron_jobs": None,
        "on_startup": None,
        "on_shutdown": None,
        "ctx": ctx,
    }
    # create_worker types each keyword as its Worker parameter; these are mixed test overrides.
    return create_worker(WorkerSettings, **{**options, **overrides})  # type: ignore[arg-type]


@pytest.mark.parametrize("registered", [True, False])
async def test_failed_job_leaves_no_result_in_redis(redis: ArqRedis, registered: bool) -> None:
    # registered=False is the control: dispatch_request registered bare, with ARQ's default of an
    # hour, keeps the statement's literal in Redis. So the check below can see a leak.
    canary = f"canary-{uuid.uuid4().hex}"
    job_id = f"{redis.default_queue_name}:dispatch"
    overrides: dict[str, object] = {}
    if not registered:
        overrides = {"functions": [func(dispatch_request)], "keep_result": 3_600}
    worker = burst_worker(redis, failing_database(canary), **overrides)

    await redis.enqueue_job("dispatch_request", str(uuid.uuid4()), _job_id=job_id)
    await run_burst(worker)

    assert (worker.jobs_failed, worker.jobs_complete) == (1, 0)
    kept = await redis.exists(f"arq:result:{job_id}")
    leaked = canary.encode() in await redis_contents(redis)
    assert (kept, leaked) == ((0, False) if registered else (1, True))


async def test_job_past_its_tries_leaves_no_result_in_redis(redis: ArqRedis) -> None:
    # ARQ fails such a job before it runs and writes its result with the worker's default.
    job_id = f"{redis.default_queue_name}:dispatch"
    worker = burst_worker(redis, failing_database("unused"))

    await redis.enqueue_job("dispatch_request", str(uuid.uuid4()), _job_id=job_id, _job_try=99)
    await run_burst(worker)

    assert worker.jobs_failed == 1
    assert not await redis.exists(f"arq:result:{job_id}")
