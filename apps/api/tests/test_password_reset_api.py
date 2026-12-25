"""Password reset by emailed 6-digit code over HTTP (D4.3 password, #27).

Codes live in the real Redis of REDIS_URL under a unique prefix; email goes to a fake sender.
"""

import asyncio
import hashlib
import itertools
import json
import logging
import re
import secrets
import threading
import uuid
from collections.abc import AsyncIterator, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Message, Receive, Scope, Send

from app.config import Settings
from app.email_layout import BRAND, NO_IDENTITY
from app.integrations.email import EmailUnavailableError, get_email_sender
from app.modules.auth import password_reset, security
from app.modules.auth.email_copy import PASSWORD_RESET_CODE, password_reset_code_email
from app.modules.auth.models import RefreshToken
from app.modules.auth.password_reset import ResetCodeStore, get_reset_code_store
from app.modules.auth.repository import RefreshTokenRepository
from app.modules.staff.models import StaffInvite
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import UserCredentials, UserRole, UserStatus
from app.observability import JsonFormatter
from app.rate_limit import (
    DEVELOPMENT_HMAC_KEY,
    RateLimitResult,
    get_rate_limiter,
    hashed_identifier,
)
from tests.audit_helpers import make_staff
from tests.conftest import (
    LOCK_WAIT_DEADLINE_SECONDS,
    Committed,
    InMemoryRateLimiter,
    backend_pid,
    make_settings,
    wait_until_blocked,
)
from tests.job_world import headers_for
from tests.test_auth_api import PASSWORD, login, me, register

EMAIL = "ana.reset@example.com"
OTHER_EMAIL = "bruno.reset@example.com"
UNKNOWN_EMAIL = "nobody.reset@example.com"
NEW_PASSWORD = "a-brand-new-password"
# Distinct from the defaults, so the tests prove the values come from settings.
TTL_SECONDS = 600
MAX_ATTEMPTS = 3
DAILY_LIMIT = 4  # not the default (5), so the tests prove it comes from settings
DAILY_WINDOW_SECONDS = 7_200
REQUEST_LIMIT = 2
NOW = 1_000.0
OTHER_IP = "203.0.113.7"
STORE_TIMEOUT = 0.5
INVALID_CODE = {
    "error": {"code": "invalid_code", "message": "The code is incorrect or has expired."}
}
VALIDATION_ERROR = {"error": {"code": "validation_error", "message": "The request is invalid."}}


@dataclass
class SentEmail:
    to: str
    subject: str
    text: str
    html: str

    @property
    def code(self) -> str:
        match = re.search(r"\b([0-9]{6})\b", self.text)
        assert match is not None
        return match.group(1)


@dataclass
class FakeSender:
    sent: list[SentEmail] = field(default_factory=list)
    error: Exception | None = None
    on_send: Callable[[], None] | None = None

    keys: list[str | None] = field(default_factory=list)

    async def send(
        self,
        to: str,
        subject: str,
        text: str,
        html: str,
        *,
        idempotency_key: str | None = None,
        reply_to: str | None = None,
    ) -> None:
        if self.on_send:
            self.on_send()
        if self.error:
            raise self.error
        self.sent.append(SentEmail(to, subject, text, html))
        self.keys.append(idempotency_key)


def settings_with(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "password_reset_code_ttl_seconds": TTL_SECONDS,
        "password_reset_max_attempts": MAX_ATTEMPTS,
        # High, so only the rate-limit and daily-cap tests ever reach them.
        "password_reset_request_limit": 50,
        "password_reset_daily_limit": 50,
        # The email footer's sender (#92): no six digits, so the code stays the only ones.
        "receipt_legal_name": "Reset Fixture LLC",
        "receipt_support_email": "help@reset.invalid",
    }
    values.update(overrides)
    return make_settings(**values)


@pytest.fixture
def settings() -> Settings:
    return settings_with()


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    client = Redis.from_url(Settings().redis_url)
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
async def prefix(redis: Redis) -> AsyncIterator[str]:
    prefix = f"pwreset-test-{uuid.uuid4().hex}"
    yield prefix
    keys = [key async for key in redis.scan_iter(match=f"{prefix}:*")]
    if keys:
        await redis.delete(*keys)


@pytest.fixture
def clock() -> list[float]:
    """The rate limiter's time; a test moves it by setting clock[0]."""
    return [NOW]


@pytest.fixture
def sender(app: FastAPI, redis: Redis, prefix: str, clock: list[float]) -> FakeSender:
    fake = FakeSender()
    app.dependency_overrides[get_email_sender] = lambda: fake
    app.dependency_overrides[get_reset_code_store] = lambda: ResetCodeStore(
        redis, timeout_seconds=STORE_TIMEOUT, prefix=prefix
    )
    # A fixed clock, so no test straddles two rate-limit windows unless it moves it.
    limiter = InMemoryRateLimiter(clock=lambda: clock[0])
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    return fake


@pytest.fixture
def codes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Makes new_code deterministic: 100001, 100002, ... in order; yields the codes issued."""
    issued: list[str] = []
    counter = itertools.count(100_001)

    def next_code() -> str:
        issued.append(str(next(counter)))
        return issued[-1]

    monkeypatch.setattr(password_reset, "new_code", next_code)
    return issued


def key(prefix: str, email: str) -> str:
    # These settings set no RATE_LIMIT_KEY_SECRET, so the development key applies.
    return f"{prefix}:{hashed_identifier(email, DEVELOPMENT_HMAC_KEY)}"


def code_digest(code: str) -> str:
    return hashed_identifier(f"password_reset_code:{code}", DEVELOPMENT_HMAC_KEY)


async def forgot(client: httpx.AsyncClient, email: str = EMAIL) -> httpx.Response:
    return await client.post("/v1/auth/password/forgot", json={"email": email})


async def reset(
    client: httpx.AsyncClient,
    code: str,
    email: str = EMAIL,
    new_password: str = NEW_PASSWORD,
) -> httpx.Response:
    return await client.post(
        "/v1/auth/password/reset",
        json={"email": email, "code": code, "new_password": new_password},
    )


async def stored(redis: Redis, prefix: str, email: str = EMAIL) -> dict[str, str]:
    # redis-py types hgetall as `Awaitable | dict` for its sync and async clients alike;
    # on redis.asyncio it is always awaitable.
    raw = await redis.hgetall(key(prefix, email))  # type: ignore[misc]
    return {k.decode(): v.decode() for k, v in raw.items()}


async def refresh(client: httpx.AsyncClient, token: str) -> httpx.Response:
    return await client.post("/v1/auth/refresh", json={"refresh_token": token})


# Forgot


async def test_forgot_is_202_for_known_and_unknown_email_and_sends_only_for_known(
    db_client: httpx.AsyncClient, sender: FakeSender
) -> None:
    await register(db_client, email=EMAIL)

    known = await forgot(db_client, EMAIL)
    unknown = await forgot(db_client, UNKNOWN_EMAIL)

    for response in (known, unknown):
        assert response.status_code == 202
        assert response.content == b""
    assert known.headers.keys() == unknown.headers.keys()
    assert [email.to for email in sender.sent] == [EMAIL]


async def test_the_code_email_is_in_the_branded_layout_with_the_settings_footer(
    db_client: httpx.AsyncClient, sender: FakeSender
) -> None:
    """#92: the reset code goes out in the shared layout, its footer from the settings."""
    await register(db_client, email=EMAIL)

    await forgot(db_client, EMAIL)

    [email] = sender.sent
    assert email.text.startswith(f"{BRAND}\n\n")
    assert email.html.startswith("<!doctype html>")
    for part in (email.text, email.html):
        assert "Questions? Write to help@reset.invalid or open Help in the app." in part
        assert "Reset Fixture LLC" in part
    assert f"<strong>{email.code}</strong>" in email.html


async def test_forgot_sends_after_response(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Known and unknown emails answer at the same speed: the lookup and the email come after.
    await register(db_client, email=EMAIL)
    response_sent = asyncio.Event()
    looked_up_after: list[bool] = []
    sent_after: list[bool] = []
    original = password_reset.PasswordResetService.send_code

    async def tracked(self: password_reset.PasswordResetService, email: str) -> None:
        looked_up_after.append(response_sent.is_set())
        await original(self, email)

    monkeypatch.setattr(password_reset.PasswordResetService, "send_code", tracked)
    sender.on_send = lambda: sent_after.append(response_sent.is_set())

    async def wrapped(scope: Scope, receive: Receive, send_message: Send) -> None:
        async def tracking_send(message: Message) -> None:
            await send_message(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                response_sent.set()

        response_sent.clear()
        await app(scope, receive, tracking_send)

    transport = httpx.ASGITransport(app=wrapped, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await forgot(client, EMAIL)).status_code == 202
        assert (await forgot(client, UNKNOWN_EMAIL)).status_code == 202

    assert looked_up_after == [True, True]
    assert sent_after == [True]


async def test_code_is_six_digits_and_stored_hashed_with_ttl(
    db_client: httpx.AsyncClient, sender: FakeSender, redis: Redis, prefix: str
) -> None:
    await register(db_client, email=EMAIL)

    await forgot(db_client)

    [email] = sender.sent
    assert re.fullmatch(r"[0-9]{6}", email.code)
    assert await stored(redis, prefix) == {"code": code_digest(email.code), "tries": "0"}
    ttl = await redis.ttl(key(prefix, EMAIL))
    assert TTL_SECONDS - 5 < ttl <= TTL_SECONDS
    # Neither the code nor the address in any key or value: the one key is the address's HMAC,
    # whose hex digits can spell a 6-digit code by chance (#387).
    found = [k.decode() async for k in redis.scan_iter(match=f"{prefix}:*")]
    assert found == [key(prefix, EMAIL)]
    assert EMAIL not in found[0]
    assert email.code not in (await stored(redis, prefix)).values()


def test_new_code_is_zero_padded_six_digits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secrets, "randbelow", lambda bound: 42)

    assert password_reset.new_code() == "000042"


async def test_new_request_replaces_previous_code(
    db_client: httpx.AsyncClient,
    sender: FakeSender,
    redis: Redis,
    prefix: str,
    codes: list[str],
) -> None:
    await register(db_client, email=EMAIL)
    await forgot(db_client)
    assert (await reset(db_client, "999999")).status_code == 400  # one try spent

    await forgot(db_client)

    first, second = codes
    assert [email.code for email in sender.sent] == [first, second]
    assert await stored(redis, prefix) == {"code": code_digest(second), "tries": "0"}
    assert (await reset(db_client, first)).json() == INVALID_CODE
    assert (await reset(db_client, second)).status_code == 204


@pytest.mark.parametrize(("locale", "subject"), [("en", "Your"), ("es", "Tu")])
async def test_email_is_in_the_users_locale(
    db_client: httpx.AsyncClient, sender: FakeSender, locale: str, subject: str
) -> None:
    await register(db_client, email=EMAIL, locale=locale)

    await forgot(db_client)

    [email] = sender.sent
    assert email.subject == PASSWORD_RESET_CODE[locale].subject
    assert email.subject.startswith(subject)
    assert f"{TTL_SECONDS // 60}" in email.text


async def test_suspended_user_gets_no_email(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    redis: Redis,
    prefix: str,
) -> None:
    await register(db_client, email=EMAIL)
    await db_session.execute(
        update(User).where(User.email == EMAIL).values(status=UserStatus.SUSPENDED)
    )

    response = await forgot(db_client)

    assert response.status_code == 202
    assert sender.sent == []
    assert await stored(redis, prefix) == {}


@pytest.mark.parametrize("error", [EmailUnavailableError(), None], ids=["email_down", "redis_down"])
async def test_send_failures_are_202_and_logged(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
    error: Exception | None,
) -> None:
    await register(db_client, email=EMAIL)
    if error is None:
        dead = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
        app.dependency_overrides[get_reset_code_store] = lambda: ResetCodeStore(
            dead, timeout_seconds=STORE_TIMEOUT
        )
    else:
        sender.error = error

    with caplog.at_level(logging.INFO):
        response = await forgot(db_client)

    assert response.status_code == 202
    assert response.content == b""
    names = {"password_reset_email_unavailable", "password_reset_store_unavailable"}
    [record] = [r for r in caplog.records if r.message in names]
    assert record.levelno == logging.ERROR


# Reset


async def test_reset_success_changes_password_and_revokes_all_sessions(
    db_client: httpx.AsyncClient, sender: FakeSender
) -> None:
    first_session = (await register(db_client, email=EMAIL)).json()
    second_session = (await login(db_client, email=EMAIL)).json()
    others = (await register(db_client, email=OTHER_EMAIL)).json()
    await forgot(db_client)
    [email] = sender.sent

    response = await reset(db_client, email.code)

    assert response.status_code == 204
    assert response.content == b""
    for session in (first_session, second_session):
        rejected = await refresh(db_client, session["refresh_token"])
        assert rejected.status_code == 401
        assert rejected.json()["error"]["code"] == "invalid_refresh_token"
    assert (await login(db_client, email=EMAIL, password=PASSWORD)).status_code == 401
    assert (await login(db_client, email=EMAIL, password=NEW_PASSWORD)).status_code == 200
    # Another user's session is untouched.
    assert (await refresh(db_client, others["refresh_token"])).status_code == 200


async def test_reset_refuses_every_session_s_access_tokens_at_the_next_request(
    committed: Committed, sender: FakeSender
) -> None:
    # The access tokens too, not only the refresh tokens: each names its session (#161).
    client = committed.client
    sessions = [
        (await register(client, email=committed.email)).json(),
        (await login(client, email=committed.email)).json(),
    ]
    await forgot(client, committed.email)
    [email] = sender.sent
    for session in sessions:
        assert (await me(client, session["access_token"])).status_code == 200

    assert (await reset(client, email.code, email=committed.email)).status_code == 204

    for session in sessions:
        refused = await me(client, session["access_token"])
        assert refused.status_code == 401
        assert refused.json()["error"]["code"] == "invalid_token"
    new_session = (await login(client, email=committed.email, password=NEW_PASSWORD)).json()
    assert (await me(client, new_session["access_token"])).status_code == 200


async def test_reset_code_is_single_use(
    db_client: httpx.AsyncClient, sender: FakeSender, redis: Redis, prefix: str
) -> None:
    await register(db_client, email=EMAIL)
    await forgot(db_client)
    [email] = sender.sent

    first = await reset(db_client, email.code)
    again = await reset(db_client, email.code, new_password="yet-another-password")

    assert first.status_code == 204
    assert again.status_code == 400
    assert again.json() == INVALID_CODE
    assert await stored(redis, prefix) == {}
    assert (await login(db_client, email=EMAIL, password=NEW_PASSWORD)).status_code == 200


async def test_concurrent_resets_with_the_code_succeed_once(
    db_client: httpx.AsyncClient, sender: FakeSender
) -> None:
    await register(db_client, email=EMAIL)
    await forgot(db_client)
    [email] = sender.sent

    responses = await asyncio.gather(*(reset(db_client, email.code) for _ in range(3)))

    assert sorted(response.status_code for response in responses) == [204, 400, 400]


async def test_wrong_code_increments_and_locks_after_max_attempts(
    db_client: httpx.AsyncClient, sender: FakeSender, redis: Redis, prefix: str
) -> None:
    await register(db_client, email=EMAIL)
    await forgot(db_client)
    [email] = sender.sent
    wrong = "000000" if email.code != "000000" else "111111"

    for tries in range(1, MAX_ATTEMPTS):
        response = await reset(db_client, wrong)
        assert response.json() == INVALID_CODE
        assert (await stored(redis, prefix))["tries"] == str(tries)
    assert (await reset(db_client, wrong)).json() == INVALID_CODE  # the last try

    assert await stored(redis, prefix) == {}
    locked = await reset(db_client, email.code)
    assert locked.status_code == 400
    assert locked.json() == INVALID_CODE


async def test_store_caps_tries_even_when_concurrent(redis: Redis, prefix: str) -> None:
    # Guesses in flight together each count before any comparison: past the limit the store
    # deletes the code and answers nothing, whatever the service does with earlier answers.
    store = ResetCodeStore(redis, timeout_seconds=STORE_TIMEOUT, prefix=prefix)
    await store.put("id", "digest", TTL_SECONDS)

    claims = await asyncio.gather(*(store.claim_try("id", MAX_ATTEMPTS) for _ in range(5)))

    assert sorted(c.tries for c in claims if c is not None) == list(range(1, MAX_ATTEMPTS + 1))
    assert [c for c in claims if c is None] == [None] * (5 - MAX_ATTEMPTS)
    assert await redis.exists(f"{prefix}:id") == 0
    assert await store.claim_try("id", MAX_ATTEMPTS) is None


async def test_right_code_on_the_last_try_works(
    db_client: httpx.AsyncClient, sender: FakeSender
) -> None:
    await register(db_client, email=EMAIL)
    await forgot(db_client)
    [email] = sender.sent
    wrong = "000000" if email.code != "000000" else "111111"
    for _ in range(MAX_ATTEMPTS - 1):
        await reset(db_client, wrong)

    assert (await reset(db_client, email.code)).status_code == 204


async def test_expired_code_is_400(
    db_client: httpx.AsyncClient, sender: FakeSender, redis: Redis, prefix: str
) -> None:
    await register(db_client, email=EMAIL)
    await forgot(db_client)
    [email] = sender.sent
    # An expiry time already past: Redis drops the key at once, no waiting.
    assert await redis.pexpireat(key(prefix, EMAIL), 1)
    assert await redis.exists(key(prefix, EMAIL)) == 0

    response = await reset(db_client, email.code)

    assert response.status_code == 400
    assert response.json() == INVALID_CODE


async def test_unknown_email_reset_is_400_same_body(
    db_client: httpx.AsyncClient, sender: FakeSender
) -> None:
    await register(db_client, email=EMAIL)
    await forgot(db_client)

    unknown = await reset(db_client, "123456", email=UNKNOWN_EMAIL)
    no_code = await reset(db_client, "123456", email=OTHER_EMAIL)
    wrong = await reset(db_client, "000000" if sender.sent[0].code != "000000" else "111111")

    for response in (unknown, no_code, wrong):
        assert response.status_code == 400
        assert response.json() == INVALID_CODE


async def test_suspended_after_forgot_cannot_reset(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    await register(db_client, email=EMAIL)
    await forgot(db_client)
    [email] = sender.sent
    await db_session.execute(
        update(User).where(User.email == EMAIL).values(status=UserStatus.SUSPENDED)
    )

    response = await reset(db_client, email.code)

    assert response.status_code == 400
    assert response.json() == INVALID_CODE


async def test_reset_rejects_short_password(
    db_client: httpx.AsyncClient, sender: FakeSender, redis: Redis, prefix: str
) -> None:
    await register(db_client, email=EMAIL)
    await forgot(db_client)
    [email] = sender.sent
    short = "x" * (make_settings().password_min_length - 1)

    response = await reset(db_client, email.code, new_password=short)

    assert response.status_code == 422
    assert response.json() == VALIDATION_ERROR
    # Checked before the code: no try spent, the code still works.
    assert (await stored(redis, prefix))["tries"] == "0"
    assert (await reset(db_client, email.code)).status_code == 204


@pytest.mark.parametrize(
    "body",
    [
        {"email": EMAIL, "code": "12345", "new_password": NEW_PASSWORD},
        {"email": EMAIL, "code": "1234567", "new_password": NEW_PASSWORD},
        {"email": EMAIL, "code": "12345a", "new_password": NEW_PASSWORD},
        {"email": EMAIL, "code": "".join(chr(0xFF10 + d) for d in range(6)), "new_password": "x"},
        {"email": "not-an-email", "code": "123456", "new_password": NEW_PASSWORD},
        {"email": EMAIL, "code": "123456", "new_password": "x" * 129},
    ],
    ids=["short_code", "long_code", "letter", "fullwidth_digits", "bad_email", "long_password"],
)
async def test_reset_validates_body(
    db_client: httpx.AsyncClient, sender: FakeSender, body: dict[str, str]
) -> None:
    response = await db_client.post("/v1/auth/password/reset", json=body)

    assert response.status_code == 422
    assert response.json() == VALIDATION_ERROR


# Rate limits


@pytest.mark.parametrize("settings", [settings_with(password_reset_request_limit=REQUEST_LIMIT)])
@pytest.mark.parametrize("route", ["forgot", "reset"])
async def test_rate_limited_429(
    app: FastAPI, db_client: httpx.AsyncClient, sender: FakeSender, route: str
) -> None:
    async def call(client: httpx.AsyncClient, email: str) -> httpx.Response:
        if route == "forgot":
            return await forgot(client, email)
        return await reset(client, "123456", email=email)

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False, client=(OTHER_IP, 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as other_ip:
        # Per email: the limit holds across IPs.
        for _ in range(REQUEST_LIMIT):
            assert (await call(db_client, EMAIL)).status_code != 429
        per_email = await call(other_ip, EMAIL)
        # Per IP: the limit holds across emails.
        for n in range(REQUEST_LIMIT - 1):
            assert (await call(other_ip, f"user{n}@example.com")).status_code != 429
        per_ip = await call(other_ip, OTHER_EMAIL)

    for response in (per_email, per_ip):
        assert response.status_code == 429
        assert response.json()["error"]["code"] == "rate_limited"
        assert int(response.headers["Retry-After"]) >= 1


# Logs and copy


async def test_no_email_or_code_in_logs(
    db_client: httpx.AsyncClient,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await register(db_client, email=EMAIL)

    with caplog.at_level(logging.DEBUG):
        await forgot(db_client, EMAIL)
        await forgot(db_client, UNKNOWN_EMAIL)
        [email] = sender.sent
        await reset(db_client, "000000" if email.code != "000000" else "111111")
        await reset(db_client, email.code)

    formatter = JsonFormatter()
    output = "\n".join(formatter.format(record) for record in caplog.records)
    hashed = [hashed_identifier(e, DEVELOPMENT_HMAC_KEY) for e in (EMAIL, UNKNOWN_EMAIL)]
    for secret in (EMAIL, UNKNOWN_EMAIL, "ana.reset", email.code, code_digest(email.code)):
        assert secret not in output
    for secret in (*hashed, NEW_PASSWORD, PASSWORD):
        assert secret not in output
    messages = {record.message for record in caplog.records}
    assert {"password_reset_code_sent", "password_reset_not_sent", "password_reset"} <= messages


def test_email_copy_has_en_and_es_and_no_links() -> None:
    assert set(PASSWORD_RESET_CODE) == {"en", "es"}
    en = password_reset_code_email("en", "042917", 900, sender=NO_IDENTITY)
    es = password_reset_code_email("es", "042917", 900, sender=NO_IDENTITY)

    assert en.subject != es.subject
    assert en.text != es.text
    for content in (en, es):
        assert "042917" in content.text
        assert "<strong>042917</strong>" in content.html
        assert "15" in content.text
        for part in (content.subject, content.text, content.html):
            lowered = part.lower()
            for link in ("http", "www.", "href", "<a", ".com"):
                assert link not in lowered
    # A locale without copy falls back to English; never less than one minute.
    assert password_reset_code_email("fr", "042917", 900, sender=NO_IDENTITY) == en
    assert "1 " in password_reset_code_email("en", "042917", 59, sender=NO_IDENTITY).text


def test_openapi_documents_password_routes(app: FastAPI) -> None:
    paths = app.openapi()["paths"]

    forgot_responses = paths["/v1/auth/password/forgot"]["post"]["responses"]
    reset_responses = paths["/v1/auth/password/reset"]["post"]["responses"]
    assert {"202", "422", "429"} <= set(forgot_responses)
    assert {"204", "400", "422", "429"} <= set(reset_responses)


# Review fixes: connection use, Redis timeouts, login racing a reset


async def test_forgot_ends_the_read_transaction_before_sending(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    # No pooled connection may sit idle in a transaction while Resend answers.
    await register(db_client, email=EMAIL)
    in_transaction: list[bool] = []
    sender.on_send = lambda: in_transaction.append(db_session.in_transaction())

    await forgot(db_client)

    assert in_transaction == [False]


async def test_store_calls_time_out(silent_redis_url: str) -> None:
    hung = Redis.from_url(silent_redis_url)
    store = ResetCodeStore(hung, timeout_seconds=STORE_TIMEOUT, prefix="pwreset-test")
    try:
        async with asyncio.timeout(10):  # without the store's own timeout: fail, not hang
            for call in (
                store.put("id", "digest", TTL_SECONDS),
                store.claim_try("id", MAX_ATTEMPTS),
                store.delete_if("id", "digest"),
            ):
                with pytest.raises(TimeoutError):
                    await call
    finally:
        await hung.aclose()


async def test_hung_redis_fails_forgot_quietly_and_reset_with_500(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    sender: FakeSender,
    silent_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await register(db_client, email=EMAIL)
    hung = Redis.from_url(silent_redis_url)
    app.dependency_overrides[get_reset_code_store] = lambda: ResetCodeStore(
        hung, timeout_seconds=STORE_TIMEOUT
    )
    try:
        async with asyncio.timeout(10):
            with caplog.at_level(logging.INFO):
                forgotten = await forgot(db_client)
            reset_response = await reset(db_client, "123456")
    finally:
        await hung.aclose()

    assert forgotten.status_code == 202
    assert sender.sent == []
    assert [r for r in caplog.records if r.message == "password_reset_store_unavailable"]
    assert reset_response.status_code == 500
    assert reset_response.json()["error"]["code"] == "internal_error"


async def test_login_racing_reset_cannot_keep_a_session(
    committed: Committed,
    sender: FakeSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A login whose password matched holds the user row until it commits; the reset waits for
    # it (Postgres reports the wait), then revokes the session that login created.
    client = committed.client
    await register(client, email=committed.email)
    await forgot(client, committed.email)
    [email] = sender.sent
    original = UserService.get_credentials_by_email
    login_locked = asyncio.Event()
    reset_waiting = asyncio.Event()
    pids: dict[str, int] = {}
    # ASGITransport runs the app in the calling task, and gather gives each call its own
    # context: the lookup knows which request it serves.
    is_login: ContextVar[bool] = ContextVar("is_login", default=False)

    async def interleaved(
        self: UserService, email_address: str, *, lock: bool = False
    ) -> UserCredentials | None:
        if is_login.get():
            if not lock:  # the verify's read; the lock comes once the password matched
                return await original(self, email_address)
            credentials = await original(self, email_address, lock=lock)
            pids["login"] = await backend_pid(self._session)
            login_locked.set()
            async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
                await reset_waiting.wait()
            await wait_until_blocked(committed.sessions, waiter=pids["reset"], holder=pids["login"])
            return credentials
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await login_locked.wait()
        pids["reset"] = await backend_pid(self._session)
        reset_waiting.set()
        return await original(self, email_address, lock=lock)

    async def log_in() -> httpx.Response:
        is_login.set(True)
        return await login(client, email=committed.email)

    monkeypatch.setattr(UserService, "get_credentials_by_email", interleaved)

    logged_in, reset_response = await asyncio.gather(
        log_in(), reset(client, email.code, email=committed.email)
    )

    assert logged_in.status_code == 200
    assert reset_response.status_code == 204
    monkeypatch.undo()
    revoked = await refresh(client, logged_in.json()["refresh_token"])
    assert revoked.status_code == 401
    assert (await login(client, email=committed.email, password=NEW_PASSWORD)).status_code == 200


# Daily cap on new codes (Cesar, 2026-10-21)


@pytest.mark.parametrize(
    "settings",
    [
        settings_with(
            password_reset_daily_limit=DAILY_LIMIT,
            password_reset_daily_window_seconds=DAILY_WINDOW_SECONDS,
        )
    ],
)
async def test_daily_cap_stops_new_codes_and_answer_stays_identical(
    db_client: httpx.AsyncClient,
    sender: FakeSender,
    redis: Redis,
    prefix: str,
    codes: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await register(db_client, email=EMAIL)
    allowed = [await forgot(db_client) for _ in range(DAILY_LIMIT)]

    with caplog.at_level(logging.INFO):
        capped = await forgot(db_client)

    assert len(sender.sent) == DAILY_LIMIT
    assert codes == [email.code for email in sender.sent]
    for response in allowed:
        assert (response.status_code, response.content) == (capped.status_code, capped.content)
        assert response.headers.keys() == capped.headers.keys()
    assert capped.status_code == 202
    # No new code: the last one sent is still the stored one, and still works.
    assert (await stored(redis, prefix))["code"] == code_digest(codes[-1])
    [record] = [r for r in caplog.records if r.message == "password_reset_daily_cap_reached"]
    payload = json.loads(JsonFormatter().format(record))
    assert payload["email_id"] == hashed_identifier(EMAIL, DEVELOPMENT_HMAC_KEY)
    assert set(payload) - {"timestamp", "level", "logger", "message", "request_id"} == {"email_id"}
    assert EMAIL not in json.dumps(payload)
    assert (await reset(db_client, codes[-1])).status_code == 204


@pytest.mark.parametrize(
    "settings",
    [
        settings_with(
            password_reset_daily_limit=DAILY_LIMIT,
            password_reset_daily_window_seconds=DAILY_WINDOW_SECONDS,
        )
    ],
)
async def test_daily_cap_resets_in_a_new_window(
    db_client: httpx.AsyncClient, sender: FakeSender, clock: list[float]
) -> None:
    await register(db_client, email=EMAIL)
    await register(db_client, email=OTHER_EMAIL)
    for _ in range(DAILY_LIMIT + 1):
        await forgot(db_client)
    assert len(sender.sent) == DAILY_LIMIT
    # Per account: another account is not capped.
    await forgot(db_client, OTHER_EMAIL)
    assert sender.sent[-1].to == OTHER_EMAIL

    clock[0] = NOW + DAILY_WINDOW_SECONDS
    await forgot(db_client)

    assert len(sender.sent) == DAILY_LIMIT + 2
    assert sender.sent[-1].to == EMAIL


class FailingLimiter:
    async def hit(
        self, scope: str, identifier: str, *, limit: int, window_seconds: int
    ) -> RateLimitResult:
        raise RedisConnectionError("Error connecting to redis:6379")


async def test_daily_cap_fails_closed(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    sender: FakeSender,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Unlike the request limits, the cap is checked after the response: when the count cannot
    # be taken, no code is issued (the answer was already the same 202).
    await register(db_client, email=EMAIL)
    app.dependency_overrides[get_rate_limiter] = FailingLimiter

    with caplog.at_level(logging.INFO):
        response = await forgot(db_client)

    assert response.status_code == 202
    assert sender.sent == []
    assert [r for r in caplog.records if r.message == "password_reset_store_unavailable"]


# #146 round 1: login takes the user lock only after a correct password; rotation vs reset


async def test_wrong_logins_neither_wait_nor_lock_while_a_verify_is_held(
    committed: Committed, sender: FakeSender, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A login whose Argon2 verify is still running holds no lock on the user row, so wrong
    # passwords for a known and an unknown email both answer 401 at once: concurrency cannot
    # tell them apart.
    client = committed.client
    await register(client, email=committed.email)
    verify = security.verify_password
    held = threading.Event()
    release = threading.Event()
    calls = itertools.count()

    def held_first_verify(password_hash: str, password: str) -> bool:
        if next(calls) == 0:
            held.set()
            release.wait(LOCK_WAIT_DEADLINE_SECONDS)
        return verify(password_hash, password)

    lookup = UserService.get_credentials_by_email
    first_pid: list[int] = []

    async def recording_lookup(
        self: UserService, email_address: str, *, lock: bool = False
    ) -> UserCredentials | None:
        if not first_pid:
            first_pid.append(await backend_pid(self._session))
        return await lookup(self, email_address, lock=lock)

    monkeypatch.setattr(security, "verify_password", held_first_verify)
    monkeypatch.setattr(UserService, "get_credentials_by_email", recording_lookup)

    first = asyncio.create_task(login(client, email=committed.email))
    try:
        assert await asyncio.to_thread(held.wait, LOCK_WAIT_DEADLINE_SECONDS)
        async with committed.sessions() as monitor:
            modes = await monitor.scalars(
                text("SELECT mode FROM pg_locks WHERE pid = :pid AND relation = 'users'::regclass"),
                {"pid": first_pid[0]},
            )
            # A plain read only: no row lock (FOR NO KEY UPDATE takes RowShareLock).
            assert "RowShareLock" not in modes.all()
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            known = await login(client, email=committed.email, password="a-wrong-password")
            unknown = await login(
                client, email=f"nobody-{uuid.uuid4().hex}@example.com", password="a-wrong-password"
            )
        assert not first.done()
    finally:
        release.set()

    assert known.status_code == unknown.status_code == 401
    assert known.json() == unknown.json()
    assert (await first).status_code == 200


async def test_login_fails_if_the_password_changed_after_its_verify(
    committed: Committed, sender: FakeSender, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A reset that commits between the verify and the lock: the re-read under the lock sees the
    # new hash, so the old password does not start a session.
    client = committed.client
    await register(client, email=committed.email)
    lookup = UserService.get_credentials_by_email
    new_hash = security.hash_password(NEW_PASSWORD)

    async def reset_before_the_lock(
        self: UserService, email_address: str, *, lock: bool = False
    ) -> UserCredentials | None:
        if lock:
            async with committed.sessions() as other:
                await other.execute(
                    update(User).where(User.email == email_address).values(password_hash=new_hash)
                )
                await other.commit()
        return await lookup(self, email_address, lock=lock)

    monkeypatch.setattr(UserService, "get_credentials_by_email", reset_before_the_lock)

    response = await login(client, email=committed.email)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


async def test_reset_revokes_the_replacement_of_a_refresh_in_flight(
    committed: Committed, sender: FakeSender, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A refresh has flushed its replacement token but not committed when the reset revokes
    # everything. The reset must wait on the family lock the refresh holds, then see and revoke
    # the replacement. Without the family locks in revoke_all_for_user, the reset's UPDATE
    # misses the uncommitted replacement, which keeps refreshing after the reset: this test
    # then fails (the reset never waits).
    client = committed.client
    token = (await register(client, email=committed.email)).json()["refresh_token"]
    await forgot(client, committed.email)
    [email] = sender.sent
    add = RefreshTokenRepository.add
    revoke_all = RefreshTokenRepository.revoke_all_for_user
    pids: dict[str, int] = {}
    replacement_flushed = asyncio.Event()
    reset_revoking = asyncio.Event()
    is_refresh: ContextVar[bool] = ContextVar("is_refresh", default=False)

    async def add_then_hold(self: RefreshTokenRepository, row: RefreshToken) -> RefreshToken:
        added = await add(self, row)
        if is_refresh.get():
            pids["refresh"] = await backend_pid(self._session)
            replacement_flushed.set()
            async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
                await reset_revoking.wait()
            await wait_until_blocked(
                committed.sessions, waiter=pids["reset"], holder=pids["refresh"]
            )
        return added

    async def recording_revoke_all(
        self: RefreshTokenRepository, user_id: uuid.UUID, now: datetime
    ) -> None:
        pids["reset"] = await backend_pid(self._session)
        reset_revoking.set()
        await revoke_all(self, user_id, now)

    async def refresh_in_flight() -> httpx.Response:
        is_refresh.set(True)
        return await refresh(client, token)

    async def reset_after_the_flush() -> httpx.Response:
        async with asyncio.timeout(LOCK_WAIT_DEADLINE_SECONDS):
            await replacement_flushed.wait()
        return await reset(client, email.code, email=committed.email)

    monkeypatch.setattr(RefreshTokenRepository, "add", add_then_hold)
    monkeypatch.setattr(RefreshTokenRepository, "revoke_all_for_user", recording_revoke_all)

    rotated, reset_response = await asyncio.gather(refresh_in_flight(), reset_after_the_flush())

    assert rotated.status_code == 200
    assert reset_response.status_code == 204
    monkeypatch.undo()
    replacement = await refresh(client, rotated.json()["refresh_token"])
    assert replacement.status_code == 401
    assert replacement.json()["error"]["code"] == "invalid_refresh_token"


# Staff accounts (#722): an invited agent who never accepted the invite is not served


AGENT_EMAIL = "agent.reset.722@example.com"
INVITE_TOKEN = "T" * 43


async def invited_agent(
    session: AsyncSession, state: str = "pending", email: str = AGENT_EMAIL
) -> uuid.UUID:
    """An agent made by an invite (#721), with a password nobody knows, and one invite in
    `state`: pending, expired, revoked or accepted."""
    now = datetime.now(UTC)
    agent = User(
        email=email,
        password_hash=security.hash_password(secrets.token_urlsafe(32)),
        role=UserRole.AGENT,
    )
    session.add(agent)
    await session.flush()
    expired = state == "expired"
    session.add(
        StaffInvite(
            user_id=agent.id,
            created_by=agent.id,
            token_hash=hashlib.sha256(INVITE_TOKEN.encode()).hexdigest(),
            created_at=now - timedelta(days=5 if expired else 0),
            expires_at=now - timedelta(days=2) if expired else now + timedelta(hours=72),
            accepted_at=now if state == "accepted" else None,
            revoked_at=now if state == "revoked" else None,
        )
    )
    await session.commit()
    return agent.id


@pytest.mark.parametrize("state", ["pending", "expired", "revoked"])
async def test_an_agent_who_never_accepted_the_invite_is_answered_like_an_unknown_email(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    redis: Redis,
    prefix: str,
    state: str,
) -> None:
    await invited_agent(db_session, state)

    invited = await forgot(db_client, AGENT_EMAIL)
    unknown = await forgot(db_client, UNKNOWN_EMAIL)

    assert (invited.status_code, invited.content) == (unknown.status_code, unknown.content)
    assert invited.headers.keys() == unknown.headers.keys()
    assert sender.sent == []
    assert await stored(redis, prefix, AGENT_EMAIL) == {}


async def test_the_reset_does_not_let_a_pending_agent_in_without_the_link(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """The measured hole: an invite 30 days old, the link dead, and the reset set a password."""
    await invited_agent(db_session, "expired")

    await forgot(db_client, AGENT_EMAIL)
    blocked = await login(db_client, AGENT_EMAIL, NEW_PASSWORD)

    assert sender.sent == []
    assert blocked.status_code == 401


async def test_a_code_issued_before_an_invite_cannot_be_spent_by_a_pending_agent(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    codes: list[str],
) -> None:
    agent_id = await invited_agent(db_session, "accepted")
    await forgot(db_client, AGENT_EMAIL)
    [email] = sender.sent
    # The account is invited again, say, and no invite of it was accepted any more.
    await db_session.execute(
        update(StaffInvite).where(StaffInvite.user_id == agent_id).values(accepted_at=None)
    )
    await db_session.commit()

    response = await reset(db_client, email.code, email=AGENT_EMAIL)

    assert response.status_code == 400
    assert response.json() == INVALID_CODE
    assert (await login(db_client, AGENT_EMAIL, NEW_PASSWORD)).status_code == 401


async def test_after_the_invite_is_accepted_the_reset_works(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    await invited_agent(db_session, "pending")
    await forgot(db_client, AGENT_EMAIL)
    assert sender.sent == []
    accepted = await db_client.post(
        "/v1/staff-invites/accept",
        json={"token": INVITE_TOKEN, "new_password": "the password the agent chose"},
    )
    assert accepted.status_code == 204

    await forgot(db_client, AGENT_EMAIL)
    [email] = sender.sent
    response = await reset(db_client, email.code, email=AGENT_EMAIL)

    assert response.status_code == 204
    assert (await login(db_client, AGENT_EMAIL, NEW_PASSWORD)).status_code == 200


async def test_an_agent_made_by_the_cli_resets_normally(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    db_session.add(
        User(email=AGENT_EMAIL, password_hash=security.hash_password("old"), role=UserRole.AGENT)
    )
    await db_session.commit()

    await forgot(db_client, AGENT_EMAIL)
    [email] = sender.sent
    response = await reset(db_client, email.code, email=AGENT_EMAIL)

    assert response.status_code == 204
    assert (await login(db_client, AGENT_EMAIL, NEW_PASSWORD)).status_code == 200


async def test_a_deactivated_agent_is_still_refused(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    agent_id = await invited_agent(db_session, "accepted")
    await db_session.execute(
        update(User).where(User.id == agent_id).values(status=UserStatus.SUSPENDED)
    )
    await db_session.commit()

    response = await forgot(db_client, AGENT_EMAIL)

    assert response.status_code == 202
    assert sender.sent == []


# A temporary password (#856): the emailed reset is not served until its holder chose their own


TEMPORARY_EMAIL = "agent.reset.856@example.com"
# Fixture values only.
TEMPORARY_PASSWORD = "temporary phrase 856"
CHOSEN_PASSWORD = "the agent chose this 856"


async def temporary_agent(
    session: AsyncSession, expires_in: timedelta = timedelta(days=7)
) -> uuid.UUID:
    """An agent whose password an admin typed (#856), still to be changed: it runs out in
    `expires_in` (already, when negative)."""
    agent = User(
        email=TEMPORARY_EMAIL,
        password_hash=security.hash_password(TEMPORARY_PASSWORD),
        role=UserRole.AGENT,
        must_change_password=True,
        temp_password_expires_at=datetime.now(UTC) + expires_in,
    )
    session.add(agent)
    await session.commit()
    return agent.id


async def stored_user(session: AsyncSession, user_id: uuid.UUID) -> User:
    user = await session.scalar(
        select(User).where(User.id == user_id).execution_options(populate_existing=True)
    )
    assert user is not None
    return user


@pytest.mark.parametrize(
    "expires_in", [timedelta(days=7), timedelta(seconds=-1)], ids=["in_time", "expired"]
)
async def test_an_account_with_a_temporary_password_is_answered_like_an_unknown_email(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    sender: FakeSender,
    redis: Redis,
    prefix: str,
    caplog: pytest.LogCaptureFixture,
    expires_in: timedelta,
) -> None:
    await temporary_agent(db_session, expires_in)

    with caplog.at_level(logging.INFO):
        temporary = await forgot(db_client, TEMPORARY_EMAIL)
    unknown = await forgot(db_client, UNKNOWN_EMAIL)

    assert (temporary.status_code, temporary.content) == (unknown.status_code, unknown.content)
    assert temporary.headers.keys() == unknown.headers.keys()
    assert sender.sent == []
    assert await stored(redis, prefix, TEMPORARY_EMAIL) == {}
    # What the server keeps for itself says which it was; the caller is told nothing.
    reasons = [
        getattr(record, "reason", None)
        for record in caplog.records
        if record.message == "password_reset_not_sent"
    ]
    assert reasons == ["temporary_password", "unknown_email"]


async def test_the_reset_does_not_let_a_mailbox_in_past_an_expired_temporary_password(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """The hole it closes: the temporary password ran out, and whoever reads the mailbox would
    set a password without it. Only the admin's next temporary password lets the agent in."""
    agent_id = await temporary_agent(db_session, timedelta(seconds=-1))

    await forgot(db_client, TEMPORARY_EMAIL)

    assert sender.sent == []
    assert (await login(db_client, TEMPORARY_EMAIL, NEW_PASSWORD)).status_code == 401
    assert (await login(db_client, TEMPORARY_EMAIL, TEMPORARY_PASSWORD)).status_code == 401
    agent = await stored_user(db_session, agent_id)
    assert agent.must_change_password is True
    assert security.verify_password(agent.password_hash, TEMPORARY_PASSWORD)


async def test_a_code_sent_before_an_admins_temporary_password_does_not_replace_it(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """The agent asked for a code while their password was their own; the admin then set a
    temporary one. The code is refused, read under the row's lock, and the admin's password
    stands, still to be changed."""
    admin_id = await make_staff(db_session, email="admin.reset.856@example.com")
    agent = User(
        email=TEMPORARY_EMAIL, password_hash=security.hash_password("old"), role=UserRole.AGENT
    )
    db_session.add(agent)
    await db_session.commit()
    agent_id = agent.id
    await forgot(db_client, TEMPORARY_EMAIL)
    [email] = sender.sent
    set_by_admin = await db_client.put(
        f"/v1/admin/agents/{agent_id}/temporary-password",
        json={"temporary_password": TEMPORARY_PASSWORD},
        headers=headers_for(admin_id, UserRole.ADMIN),
    )
    assert set_by_admin.status_code == 204, set_by_admin.text

    response = await reset(db_client, email.code, email=TEMPORARY_EMAIL)

    assert response.status_code == 400
    assert response.json() == INVALID_CODE
    stored_agent = await stored_user(db_session, agent_id)
    assert security.verify_password(stored_agent.password_hash, TEMPORARY_PASSWORD)
    assert stored_agent.must_change_password is True
    assert stored_agent.temp_password_expires_at is not None
    assert (await login(db_client, TEMPORARY_EMAIL, NEW_PASSWORD)).status_code == 401
    signed_in = await login(db_client, TEMPORARY_EMAIL, TEMPORARY_PASSWORD)
    assert signed_in.status_code == 200
    assert signed_in.json()["user"]["password_change_required"] is True


async def test_neither_a_code_from_before_a_deactivation_nor_a_new_one_opens_a_reactivated_account(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    """Whoever reads the mailbox asked for a code before the agent was turned off. Turned on
    again (#885), the agent has a temporary password: the code is refused, another is not sent, and
    only the password the admin typed signs in."""
    admin_id = await make_staff(db_session, email="admin.reset.885@example.com")
    agent = User(
        email=TEMPORARY_EMAIL, password_hash=security.hash_password("old"), role=UserRole.AGENT
    )
    db_session.add(agent)
    await db_session.commit()
    agent_id = agent.id
    headers = headers_for(admin_id, UserRole.ADMIN)
    await forgot(db_client, TEMPORARY_EMAIL)
    [email] = sender.sent
    off = await db_client.post(f"/v1/admin/agents/{agent_id}/deactivate", headers=headers)
    assert off.status_code == 200, off.text
    on = await db_client.post(
        f"/v1/admin/agents/{agent_id}/reactivate",
        json={"temporary_password": TEMPORARY_PASSWORD},
        headers=headers,
    )
    assert on.status_code == 200, on.text

    response = await reset(db_client, email.code, email=TEMPORARY_EMAIL)
    await forgot(db_client, TEMPORARY_EMAIL)

    assert (response.status_code, response.json()) == (400, INVALID_CODE)
    assert sender.sent == [email]
    assert (await login(db_client, TEMPORARY_EMAIL, NEW_PASSWORD)).status_code == 401
    assert (await login(db_client, TEMPORARY_EMAIL, TEMPORARY_PASSWORD)).status_code == 200


async def test_once_the_agent_chose_a_password_the_reset_serves_them(
    db_client: httpx.AsyncClient, db_session: AsyncSession, sender: FakeSender
) -> None:
    agent_id = await temporary_agent(db_session)
    session = (await login(db_client, TEMPORARY_EMAIL, TEMPORARY_PASSWORD)).json()
    changed = await db_client.post(
        "/v1/auth/password/change",
        json={"current_password": TEMPORARY_PASSWORD, "new_password": CHOSEN_PASSWORD},
        headers={"Authorization": f"Bearer {session['access_token']}"},
    )
    assert changed.status_code == 200, changed.text

    await forgot(db_client, TEMPORARY_EMAIL)
    [email] = sender.sent
    response = await reset(db_client, email.code, email=TEMPORARY_EMAIL)

    assert response.status_code == 204
    signed_in = await login(db_client, TEMPORARY_EMAIL, NEW_PASSWORD)
    assert signed_in.status_code == 200
    assert signed_in.json()["user"]["password_change_required"] is False
    agent = await stored_user(db_session, agent_id)
    assert (agent.must_change_password, agent.temp_password_expires_at) == (False, None)
