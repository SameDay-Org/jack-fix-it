import asyncio
import os
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
import sentry_sdk
from alembic import command
from alembic.config import Config
from fastapi import FastAPI, Request
from sqlalchemy import URL, delete, make_url, pool, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import redaction
from app.config import Settings
from app.db import Base, get_session
from app.email_layout import NO_IDENTITY
from app.integrations.email import EmailSender
from app.main import create_app
from app.modules.auth.models import RefreshToken
from app.modules.chat.notify import ChatNotifier, get_chat_notifier
from app.modules.chat.presence import PushClaim
from app.modules.jobs.location import Position, get_job_location_store
from app.modules.jobs.route import CachedRoute, Turn, get_job_route_cache
from app.modules.support_chat.notify import (
    ChatRequestAlert,
    SupportChatNotifier,
    get_support_chat_presence,
)
from app.modules.uploads.router import get_upload_grants
from app.modules.users.models import User
from app.queue import get_job_queue
from app.rate_limit import RateLimitResult, get_rate_limiter, window_position
from app.redaction import MASK, RedactionResult
from tests.sharding import SHARD_ENV, parse_shard, split, weight

API_DIR = Path(__file__).resolve().parents[1]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """With PYTEST_SHARD set (CI's api jobs, #613), only this share's test files run; the
    others are reported as deselected. Unset, every collected test runs."""
    spec = os.environ.get(SHARD_ENV)
    if not spec:
        return
    try:
        shard, shards = parse_shard(spec)
    except ValueError:
        raise pytest.UsageError(
            f"{SHARD_ENV} must be <index>/<count>, e.g. 1/2; got {spec!r}"
        ) from None
    names = {item.path: item.path.relative_to(config.rootpath).as_posix() for item in items}
    shares = split({name: weight(path) for path, name in names.items()}, shards)
    kept = [item for item in items if shares[names[item.path]] == shard]
    dropped = [item for item in items if shares[names[item.path]] != shard]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = kept


# Fixture value only; real secrets live in Railway variables.
TEST_JWT_SECRET = "test-jwt-secret-not-for-real-use-0123456789"
# Fixture values only: a dummy endpoint (.invalid never resolves) and fake credentials. Signing is
# local, so nothing reaches a network.
TEST_STORAGE_SETTINGS: dict[str, object] = {
    "s3_endpoint_url": "https://storage.example.invalid",
    "s3_bucket": "jack-test-bucket",
    "s3_access_key_id": "test-access-key-id",
    "s3_secret_access_key": "test-secret-access-key-not-real",
}
# Fixture values only, never real Twilio credentials; tests never call Twilio.
TEST_TWILIO_SETTINGS: dict[str, object] = {
    "twilio_account_sid": "ACtest00000000000000000000000000",
    "twilio_auth_token": "test-twilio-auth-token-not-real",
    "twilio_verify_service_sid": "VAtest00000000000000000000000000",
}
# Fixture value only. make_settings leaves it unset, so tests use the development key unless
# a test sets it; deployed settings must have one.
TEST_RATE_LIMIT_SETTINGS: dict[str, object] = {
    "rate_limit_key_secret": "test-rate-limit-key-secret-not-real-0123",
}
# Fixture value only, never a real key. make_settings leaves it unset, so the web service's
# routes refuse every call unless a test sets it; deployed settings must have one (#409).
TEST_WEB_SERVICE_SETTINGS: dict[str, object] = {
    "web_service_key": "test-web-service-key-not-real-0123456789",
}
# Fixture value only. make_settings leaves it unset, so tests use the development rotation key
# unless a test sets it; deployed settings must have one (#152).
TEST_REFRESH_SETTINGS: dict[str, object] = {
    "refresh_rotation_secret": "test-refresh-rotation-secret-not-real-01",
}
# Fixture values only: a fake key, and a sender on a domain that never resolves. Tests never
# call Resend.
TEST_EMAIL_SETTINGS: dict[str, object] = {
    "resend_api_key": "re_test_key_not_real",
    "email_from": "John Got It <no-reply@example.invalid>",
}
# Fixture values only: test-mode-shaped keys that are not keys (tests never call Stripe), and
# a public URL that never resolves.
TEST_STRIPE_SETTINGS: dict[str, object] = {
    "stripe_secret_key": "sk_test_fixture-not-a-real-key",
    "stripe_publishable_key": "pk_test_fixtureNotARealKey",
    "public_api_url": "https://api.example.invalid",
}


def make_settings(**overrides: object) -> Settings:
    """Settings for tests: never reads the developer's .env, never needs a real database."""
    values: dict[str, object] = {
        "app_env": "test",
        "database_url": "postgresql://test:test@localhost:5432/test",
        "redis_url": "redis://localhost:6379/0",
        "jwt_secret": TEST_JWT_SECRET,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


class InMemoryRateLimiter:
    """Test-only RateLimiter: the same fixed windows as RedisRateLimiter, kept in a Counter, and
    the same places, each with when it ends. tests/test_rate_limit.py runs both alike."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.counts: Counter[str] = Counter()
        self.places: dict[str, dict[str, int]] = {}

    async def hit(
        self, scope: str, identifier: str, *, limit: int, window_seconds: int
    ) -> RateLimitResult:
        index, retry_after = window_position(self.clock(), window_seconds)
        key = f"{scope}:{identifier}:{index}"
        self.counts[key] += 1
        return RateLimitResult(allowed=self.counts[key] <= limit, retry_after_seconds=retry_after)

    async def admit(
        self, scope: str, identifier: str, member: str, *, limit: int, window_seconds: int
    ) -> bool:
        now = int(self.clock() * 1000)  # in whole milliseconds, as Redis is asked
        places = self.places.setdefault(f"{scope}:{identifier}", {})
        for taken in [taken for taken, end in places.items() if end <= now]:
            del places[taken]
        if member not in places and len(places) >= limit:
            return False
        places[member] = now + window_seconds * 1000
        return True


class InMemoryChatPresence:
    """Test-only ChatPresence: RedisChatPresence's rules in two dicts, on a clock the test sets
    (`now`, seconds). tests/test_chat_push.py runs the Redis one itself."""

    def __init__(self, *, presence_seconds: int = 15, cooldown_seconds: int = 60) -> None:
        self.presence_seconds = presence_seconds
        self.cooldown_seconds = cooldown_seconds
        self.now = 0.0
        self.present: dict[tuple[uuid.UUID, uuid.UUID], float] = {}
        self.pushed: dict[tuple[uuid.UUID, uuid.UUID], float] = {}

    async def seen(self, job_id: uuid.UUID, user_id: uuid.UUID) -> None:
        self.present[(job_id, user_id)] = self.now + self.presence_seconds
        self.pushed.pop((job_id, user_id), None)

    async def claim_push(self, job_id: uuid.UUID, user_id: uuid.UUID) -> PushClaim:
        key = (job_id, user_id)
        if self.present.get(key, float("-inf")) > self.now:
            return PushClaim.PRESENT
        if self.pushed.get(key, float("-inf")) > self.now:
            return PushClaim.COOLDOWN
        self.pushed[key] = self.now + self.cooldown_seconds
        return PushClaim.PUSH


class DroppingQueue:
    """Test-only JobQueue that accepts every job and keeps none: the chat's pushes in tests that
    do not look at them."""

    async def enqueue_job(self, function: str, *args: object, _job_id: str | None = None) -> object:
        return object()


def quiet_chat_notifier() -> ChatNotifier:
    """The chat's notifier for tests that do not look at its pushes (make_app's default)."""
    return ChatNotifier(InMemoryChatPresence(), DroppingQueue(), enqueue_timeout_seconds=1.0)


def quiet_support_chat_notifier() -> SupportChatNotifier:
    """The support chat's notifier (#737) for tests that build its services themselves and do
    not look at its email or pushes: no BDC address, nothing queued."""
    return SupportChatNotifier(
        InMemoryChatPresence(),
        DroppingQueue(),
        email=_no_email_account,
        alert=ChatRequestAlert(address=None, locale="en", sender=NO_IDENTITY),
        enqueue_timeout_seconds=1.0,
    )


def _no_email_account() -> EmailSender:
    raise AssertionError("no test without a BDC address builds an email account")


class InMemoryJobLocationStore:
    """Test-only JobLocationStore: RedisJobLocationStore's rules in a dict, with no expiry."""

    def __init__(self) -> None:
        self.positions: dict[uuid.UUID, Position] = {}
        self.trips: dict[uuid.UUID, float] = {}

    async def put(
        self, job_id: uuid.UUID, position: Position, *, min_interval: timedelta, ttl_seconds: int
    ) -> bool:
        stored = self.positions.get(job_id)
        if stored is not None and (
            position.updated_at - stored.updated_at < min_interval
            or position.recorded_at < stored.recorded_at
        ):
            return False
        self.positions[job_id] = position
        return True

    async def get(self, job_id: uuid.UUID) -> Position | None:
        return self.positions.get(job_id)

    async def delete(self, job_id: uuid.UUID) -> None:
        self.positions.pop(job_id, None)
        self.trips.pop(job_id, None)

    async def keep_trip_distance(self, job_id: uuid.UUID, meters: float) -> None:
        if job_id in self.positions:
            self.trips.setdefault(job_id, meters)

    async def trip_distance(self, job_id: uuid.UUID) -> float | None:
        return self.trips.get(job_id)


class InMemoryJobRouteCache:
    """Test-only JobRouteCache: a dict, with no expiry and no tie to the position. A turn is
    ended by the token it was taken with, as in Redis."""

    HELD_OFF = "held-off"

    def __init__(self) -> None:
        self.routes: dict[uuid.UUID, CachedRoute] = {}
        # A job's turn: the token of the request that holds it, or HELD_OFF for nobody's.
        self.claims: dict[uuid.UUID, str] = {}

    async def get(self, job_id: uuid.UUID) -> CachedRoute | None:
        return self.routes.get(job_id)

    async def put(self, job_id: uuid.UUID, entry: CachedRoute, *, ttl_seconds: int) -> bool:
        self.routes[job_id] = entry
        return True

    async def claim(self, job_id: uuid.UUID, *, token: str, seconds: int) -> Turn:
        if job_id not in self.claims:
            self.claims[job_id] = token
            return "mine"
        return "held_off" if self.claims[job_id] == self.HELD_OFF else "taken"

    async def release(self, job_id: uuid.UUID, *, token: str) -> None:
        if self.claims.get(job_id) == token:
            del self.claims[job_id]

    async def hold_off(self, job_id: uuid.UUID, *, token: str, seconds: int) -> None:
        if self.claims.get(job_id, token) == token:
            self.claims[job_id] = self.HELD_OFF


def make_app(settings: Settings) -> FastAPI:
    """create_app with an in-memory rate limiter, location store, route cache and chat
    notifier: the lifespan, which creates Redis, never runs."""
    app = create_app(settings)
    limiter = InMemoryRateLimiter()
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    locations = InMemoryJobLocationStore()
    app.dependency_overrides[get_job_location_store] = lambda: locations
    routes = InMemoryJobRouteCache()
    app.dependency_overrides[get_job_route_cache] = lambda: routes
    # The chat's presence and push queue (#73) are Redis: tests that look at them install
    # their own (tests/test_chat_push.py).
    notifier = quiet_chat_notifier()
    app.dependency_overrides[get_chat_notifier] = lambda: notifier
    # The support chat's presence (#737) is Redis too; its pushes go to the queue below and its
    # email only with a BDC_ALERT_EMAIL (tests/test_support_chat_alerts.py).
    support_presence = InMemoryChatPresence()
    app.dependency_overrides[get_support_chat_presence] = lambda: support_presence
    grants = InMemoryUploadGrants(
        ttl=timedelta(
            seconds=settings.upload_url_ttl_seconds + settings.upload_grant_grace_seconds
        ),
        max_bytes=settings.upload_pending_max_bytes,
    )
    app.dependency_overrides[get_upload_grants] = lambda: grants
    # ARQ's queue is Redis too: every position the pro sends queues a live update's look
    # (#597). Tests that look at the queue install their own (job_world.record_pushes).
    app.dependency_overrides[get_job_queue] = lambda: QUIET_QUEUE
    return app


class QuietJobQueue:
    """Test-only JobQueue that takes every job and keeps none."""

    async def enqueue_job(self, function: str, *args: object, _job_id: str | None = None) -> object:
        return object()


QUIET_QUEUE = QuietJobQueue()


class InMemoryUploadGrants:
    """Test-only UploadGrants: RedisUploadGrants' rules (#529) in a dict, by the caller's
    clock."""

    def __init__(self, *, ttl: timedelta, max_bytes: int) -> None:
        self.ttl = ttl
        self.max_bytes = max_bytes
        # Per user: key -> (size, expires).
        self.grants: dict[uuid.UUID, dict[str, tuple[int, datetime]]] = {}

    async def admit(
        self,
        user_id: uuid.UUID,
        key: str,
        size_bytes: int,
        *,
        stored_bytes: int,
        landed: Sequence[str],
        now: datetime,
    ) -> bool:
        mine = {k: v for k, v in self.grants.get(user_id, {}).items() if v[1] > now}
        pending = stored_bytes + sum(size for k, (size, _) in mine.items() if k not in landed)
        if pending + size_bytes > self.max_bytes:
            self.grants[user_id] = mine
            return False
        mine[key] = (size_bytes, now + self.ttl)
        self.grants[user_id] = mine
        return True


def _reset_sentry() -> None:
    """No Sentry client and empty scopes, as in a fresh process. The SDK keeps its client,
    breadcrumbs, tags and user on scopes that every test of the process shares (the global one,
    and the isolation and current ones of the main context, which async tests inherit), so what
    a test leaves there reaches the next test's events: the queries it ran, as breadcrumbs."""
    sentry_sdk.get_client().close()
    for scope in (
        sentry_sdk.get_global_scope(),
        sentry_sdk.get_isolation_scope(),
        sentry_sdk.get_current_scope(),
    ):
        scope.set_client(None)
        scope.clear()


@pytest.fixture(autouse=True)
def fresh_sentry() -> Iterator[None]:
    """Every test starts and leaves Sentry as a fresh process has it (see _reset_sentry)."""
    _reset_sentry()
    yield
    _reset_sentry()


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return make_app(settings)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    # The lifespan does not run here, so nothing connects to Postgres or Redis;
    # tests that need dependencies override them.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def _create_database_if_missing(url: URL) -> None:
    # CREATE DATABASE cannot run inside a transaction, hence AUTOCOMMIT.
    engine = create_async_engine(
        url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=pool.NullPool
    )
    try:
        async with engine.connect() as connection:
            exists = await connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": url.database}
            )
            name = connection.dialect.identifier_preparer.quote(str(url.database))
            if not exists:
                await connection.execute(text(f"CREATE DATABASE {name}"))
            # The test database alone accepts the fixtures' wildcard status token (#163,
            # tests/helpers.py::as_status_writer); connections opened from now on see it.
            await connection.execute(
                text(f"ALTER DATABASE {name} SET app.status_writer_fixtures = 'on'")
            )
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def test_database_url() -> URL:
    """<dbname>_test next to DATABASE_URL's database, created and migrated to head once.

    Sync on purpose: alembic/env.py runs its own event loop. The dev database is never written.
    """
    url = make_url(Settings().database_url)
    url = url.set(database=f"{url.database}_test")
    asyncio.run(_create_database_if_missing(url))

    # No ini file, so alembic/env.py does not reconfigure logging for the test run.
    config = Config()
    config.set_main_option("script_location", str(API_DIR / "alembic"))
    config.attributes["database_url"] = url.render_as_string(hide_password=False)
    command.upgrade(config, "head")
    return url


async def _rolled_back_session(request: Request) -> AsyncIterator[AsyncSession]:
    """db_client's get_session: the test's session, which the fixture puts on the app's state.
    One function for every test on purpose: FastAPI caches each dependency callable it calls
    (4096 entries), so a closure per test kept each test's session, connection, engine and
    dialect alive long after the test (#196)."""
    session: AsyncSession = request.app.state.rolled_back_session
    yield session


@pytest.fixture
async def db_client(app: FastAPI, db_session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """The HTTP client with get_session replaced by the rolled-back test session."""
    app.state.rolled_back_session = db_session
    app.dependency_overrides[get_session] = _rolled_back_session
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.pop(get_session, None)
    del app.state.rolled_back_session


@pytest.fixture
async def db_session(test_database_url: URL) -> AsyncIterator[AsyncSession]:
    """A session inside an outer transaction that is rolled back after the test.

    Commits inside the test only release a savepoint, so no row outlives the test.
    """
    engine = create_async_engine(test_database_url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            session = AsyncSession(
                bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
            )
            try:
                yield session
            finally:
                await session.close()
                await transaction.rollback()
    finally:
        await engine.dispose()
        # Each flush's compiled INSERT and UPDATE is cached on the mapper, keyed by the
        # engine's dialect. A new engine per test means a new dialect, so the entries can never
        # be hit again, yet each mapper kept ~150 of them with the dialects they hold (#196).
        for mapper in Base.registry.mappers:
            mapper._compiled_cache.clear()


# Real commits on separate connections: the rolled-back db_session cannot show either.


@dataclass(frozen=True)
class Committed:
    client: httpx.AsyncClient
    sessions: async_sessionmaker[AsyncSession]
    email: str


@pytest.fixture
async def committed(app: FastAPI, test_database_url: URL) -> AsyncIterator[Committed]:
    """The app with one real session per request on the test database; rows are committed.

    Uses its own user and deletes it, with its tokens, afterwards.
    """
    engine = create_async_engine(test_database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    app.state.session_factory = sessions
    email = f"refresh-{uuid.uuid4().hex}@example.com"
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield Committed(client=client, sessions=sessions, email=email)
    finally:
        async with sessions() as session:
            user_ids = select(User.id).where(User.email == email).scalar_subquery()
            await session.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(user_ids)))
            await session.execute(delete(User).where(User.email == email))
            await session.commit()
        await engine.dispose()


# How long a test waits for one backend to be seen waiting on another's lock. Generous on
# purpose: it bounds a polled condition, so a pass is as fast as before, and only a machine
# under load (or a real bug) gets near it; 5 s failed under CI load (#448).
LOCK_WAIT_DEADLINE_SECONDS = 30


def _mask_one_contact(text: str) -> RedactionResult:
    """A stand-in for the redactor: one contact a reading."""
    for contact in ("ana@example.com", "305-555-0142"):
        if contact in text:
            return RedactionResult(text.replace(contact, MASK, 1), True)
    return RedactionResult(text, False)


@pytest.fixture(params=[False, True], ids=["the redactor", "one contact a reading"])
def readings(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Text to store is the same however many readings its contacts take (#984)."""
    if request.param:
        monkeypatch.setattr(redaction, "redact_contacts", _mask_one_contact)


async def backend_pid(session: AsyncSession) -> int:
    """The Postgres backend of the session's connection, which runs the request's transaction."""
    pid = await session.scalar(text("SELECT pg_backend_pid()"))
    assert isinstance(pid, int)
    return pid


async def wait_until_blocked(
    sessions: async_sessionmaker[AsyncSession], *, waiter: int, holder: int
) -> None:
    """Returns once Postgres reports backend `waiter` waiting on a lock `holder` holds.

    Each poll is the query itself, on its own connection; fails after the deadline.
    """
    query = text("SELECT CAST(:holder AS integer) = ANY(pg_blocking_pids(:waiter))")
    async with sessions() as monitor:
        try:
            async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
                while not await monitor.scalar(query, {"holder": holder, "waiter": waiter}):
                    pass
        except TimeoutError:
            pytest.fail(
                f"backend {waiter} never waited on a lock of backend {holder} "
                f"within {LOCK_WAIT_DEADLINE_SECONDS} s"
            )


@pytest.fixture
async def silent_redis_url() -> AsyncIterator[str]:
    """A TCP server that accepts connections and never answers: a hung Redis."""
    connections: list[asyncio.StreamWriter] = []

    async def accept(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connections.append(writer)

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"redis://127.0.0.1:{port}/0"
    finally:
        for writer in connections:
            writer.close()
        server.close()
        await server.wait_closed()
