"""The APNs sender of the Live Activities (#597): the request it makes, the provider token, the
topic of each build, and every failure answered without raising.

APNs is a mock transport, or a canned socket under httpx's HTTP/2 transport: never the network.
The key is made for this test run: never Apple's.
Sentry, where a test starts it, sends to memory.
"""

import json
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import hpack
import httpcore
import httpx
import hyperframe.frame
import jwt
import pytest
import sentry_sdk
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.config import Settings
from app.integrations.live_updates import (
    APNS_HOST,
    APNS_SANDBOX_HOST,
    TOKEN_REFRESH_SECONDS,
    ActivityTarget,
    ApnsCredentials,
    ApnsLiveActivitySender,
    AppVariant,
    LiveEnd,
    LiveUpdate,
)
from app.observability import (
    APNS_HOSTS,
    APNS_URL_LABEL,
    before_breadcrumb,
    before_send,
    configure_logging,
    init_sentry,
)
from tests.conftest import make_settings
from tests.test_sentry_scrubbing import TEST_DSN, MemoryTransport, _payloads, sentry_transport

__all__ = ["sentry_transport"]  # a fixture, used by name

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
KEY_ID = "ABC123DEFG"
TEAM_ID = "TEAM123456"
BUNDLE_ID = "com.jackfixit.app"
TOKEN_A = "a1" * 32
TOKEN_B = "b2" * 32
TOKEN_C = "c3" * 32
PRODUCTION = ActivityTarget(TOKEN_A, AppVariant.PRODUCTION)
JOB_ID = uuid.UUID(int=7)
CONTENT_STATE = {"jobPublicCode", "stage", "etaSeconds", "distanceMeters", "progress", "updatedAt"}

_KEY = ec.generate_private_key(ec.SECP256R1())
PEM = _KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()
PUBLIC_KEY = _KEY.public_key()


@pytest.fixture(autouse=True)
def httpx_as_deployed() -> None:
    """LOG_LEVEL=DEBUG as the worker's startup applies it. httpx names every request's URL (an
    activity's token) at INFO: configure_logging keeps that logger at WARNING."""
    configure_logging("DEBUG")
    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING


def apns_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "apns_key_id": KEY_ID,
        "apns_team_id": TEAM_ID,
        "apns_bundle_id": BUNDLE_ID,
        "apns_private_key": PEM,
    }
    values.update(overrides)
    return make_settings(**values)


class FakeApns:
    """APNs on a mock transport: every request kept, each token answered as set (200 when
    not), or the transport fails with `error`."""

    def __init__(
        self,
        answers: dict[str, tuple[int, dict[str, Any] | str]] | None = None,
        error: type[httpx.TransportError] | None = None,
    ) -> None:
        self.requests: list[httpx.Request] = []
        self._answers = answers or {}
        self._error = error
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self._error is not None:
            raise self._error("APNs unreachable", request=request)
        status, body = self._answers.get(request.url.path.rsplit("/", 1)[-1], (200, ""))
        if isinstance(body, dict):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=body)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]


def sender(
    fake: FakeApns,
    settings: Settings | None = None,
    clock: Callable[[], datetime] = lambda: T0,
) -> ApnsLiveActivitySender:
    return ApnsLiveActivitySender(
        ApnsCredentials.from_settings(settings or apns_settings()),
        timeout_seconds=2.0,
        clock=clock,
        transport=fake.transport,
    )


def an_update(at: datetime = T0) -> LiveUpdate:
    return LiveUpdate(
        job_id=JOB_ID,
        job_public_code="JF-000777",
        stage="on_the_way",
        eta_seconds=480,
        distance_meters=3200,
        progress=0.3,
        updated_at=at,
    )


def bearer_of(request: httpx.Request) -> str:
    scheme, token = request.headers["authorization"].split(" ")
    assert scheme == "bearer"
    return token


def logged(caplog: pytest.LogCaptureFixture) -> str:
    return "\n".join(record.getMessage() + str(record.__dict__) for record in caplog.records)


# Acceptance 1: the request, its headers and the provider token


async def test_an_update_goes_out_with_the_liveactivity_headers_and_a_signed_token() -> None:
    fake = FakeApns()

    gone = await sender(fake).send(an_update(), [PRODUCTION])

    assert gone == frozenset()
    [request] = fake.requests
    assert request.method == "POST"
    assert str(request.url) == f"https://api.push.apple.com/3/device/{TOKEN_A}"
    assert request.headers["apns-push-type"] == "liveactivity"
    assert request.headers["apns-topic"] == f"{BUNDLE_ID}.push-type.liveactivity"
    assert request.headers["apns-priority"] == "10"
    assert request.headers["content-type"] == "application/json"
    token = bearer_of(request)
    header = jwt.get_unverified_header(token)
    assert (header["alg"], header["kid"]) == ("ES256", KEY_ID)
    claims = jwt.decode(token, PUBLIC_KEY, algorithms=["ES256"])
    assert claims == {"iss": TEAM_ID, "iat": int(T0.timestamp())}
    assert fake.bodies() == [
        {
            "aps": {
                "timestamp": int(T0.timestamp()),
                "event": "update",
                "content-state": an_update().as_content_state(),
            }
        }
    ]


async def test_each_build_gets_its_own_topic() -> None:
    """The bundle id of the build that started the activity (apps/mobile/app.config.ts)."""
    fake = FakeApns()
    targets = [
        ActivityTarget(TOKEN_A, AppVariant.DEVELOPMENT),
        ActivityTarget(TOKEN_B, AppVariant.PREVIEW),
        ActivityTarget(TOKEN_C, AppVariant.PRODUCTION),
    ]

    await sender(fake).send(an_update(), targets)

    topics = {
        request.url.path.rsplit("/", 1)[-1]: request.headers["apns-topic"]
        for request in fake.requests
    }
    assert topics == {
        TOKEN_A: "com.jackfixit.app.dev.push-type.liveactivity",
        TOKEN_B: "com.jackfixit.app.preview.push-type.liveactivity",
        TOKEN_C: "com.jackfixit.app.push-type.liveactivity",
    }


async def test_the_sandbox_setting_sends_to_the_sandbox_host() -> None:
    fake = FakeApns()

    await sender(fake, apns_settings(apns_use_sandbox=True)).send(an_update(), [PRODUCTION])

    assert fake.requests[0].url.host == "api.sandbox.push.apple.com"


async def test_the_key_may_come_on_one_line() -> None:
    """A key pasted with its line breaks written as \\n signs as the .p8 file does."""
    fake = FakeApns()
    one_line = PEM.strip().replace("\n", "\\n")

    await sender(fake, apns_settings(apns_private_key=one_line)).send(an_update(), [PRODUCTION])

    jwt.decode(bearer_of(fake.requests[0]), PUBLIC_KEY, algorithms=["ES256"])


async def test_the_provider_token_is_cached_and_renewed_before_it_expires() -> None:
    """Signed once, reused for TOKEN_REFRESH_SECONDS (under APNs's hour, over its 20 minutes),
    then signed again; a clock that went back signs again too."""
    now = [T0]
    fake = FakeApns()
    apns = sender(fake, clock=lambda: now[0])
    renewed = T0 + timedelta(seconds=TOKEN_REFRESH_SECONDS)

    for at in (
        T0,
        T0 + timedelta(minutes=20),
        renewed - timedelta(seconds=1),
        renewed,
        renewed - timedelta(minutes=5),
    ):
        now[0] = at
        await apns.send(an_update(at), [PRODUCTION])

    bearers = [bearer_of(request) for request in fake.requests]
    issued = [jwt.decode(b, PUBLIC_KEY, algorithms=["ES256"])["iat"] for b in bearers]
    assert bearers[0] == bearers[1] == bearers[2]
    assert issued[3] == int(renewed.timestamp())
    assert issued[4] == int((renewed - timedelta(minutes=5)).timestamp())
    assert 20 * 60 <= TOKEN_REFRESH_SECONDS < 60 * 60


async def test_the_client_speaks_http2(monkeypatch: pytest.MonkeyPatch) -> None:
    """APNs takes HTTP/2 only: the client asks for it (httpx's http2 extra, the h2 package)."""
    seen: list[dict[str, Any]] = []
    real = httpx.AsyncClient

    def recording(**kwargs: Any) -> httpx.AsyncClient:
        seen.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", recording)
    __import__("h2")  # installed: without it httpx refuses http2=True

    await sender(FakeApns()).send(an_update(), [PRODUCTION])

    assert [kwargs["http2"] for kwargs in seen] == [True]


# Acceptance 1: what the payload carries


async def test_the_end_dismisses_at_once_with_a_content_state_activitykit_decodes() -> None:
    fake = FakeApns()
    ended = LiveEnd(job_id=JOB_ID, job_public_code="JF-000777", ended_at=T0)

    done = await sender(fake).end(ended, [PRODUCTION])

    assert done == frozenset({TOKEN_A})
    [body] = fake.bodies()
    at = int(T0.timestamp())
    assert body["aps"]["event"] == "end"
    assert body["aps"]["timestamp"] == body["aps"]["dismissal-date"] == at
    assert set(body["aps"]["content-state"]) == CONTENT_STATE
    assert body["aps"]["content-state"]["jobPublicCode"] == "JF-000777"


async def test_the_payload_carries_the_live_view_only() -> None:
    """Exactly the keys ActivityKit's ContentState has: no name, address, arrival code or
    amount can ride along (tests/test_live_updates.py scans a real job's payloads too)."""
    fake = FakeApns()

    await sender(fake).send(an_update(), [PRODUCTION])

    [body] = fake.bodies()
    assert set(body) == {"aps"}
    assert set(body["aps"]) == {"timestamp", "event", "content-state"}
    assert set(body["aps"]["content-state"]) == CONTENT_STATE


# Acceptance 3: a 410 is answered back; other failures are logged, never raised


async def test_a_410_is_answered_back_for_that_token_only() -> None:
    fake = FakeApns({TOKEN_A: (410, {"reason": "Unregistered", "timestamp": 1})})
    targets = [PRODUCTION, ActivityTarget(TOKEN_B, AppVariant.PRODUCTION)]

    gone = await sender(fake).send(an_update(), targets)

    assert gone == frozenset({TOKEN_A})
    assert len(fake.requests) == 2


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (400, {"reason": "BadDeviceToken"}, "BadDeviceToken"),
        (403, {"reason": "InvalidProviderToken"}, "InvalidProviderToken"),
        (429, {"reason": "TooManyRequests"}, "TooManyRequests"),
        (500, "<html>oops</html>", "unreadable"),
        (503, {"reason": f"{TOKEN_B} leaked"}, "unknown"),
    ],
    ids=["bad_token", "bad_provider_token", "throttled", "unreadable", "odd_reason"],
)
async def test_a_refusal_is_logged_and_never_raised(
    caplog: pytest.LogCaptureFixture, status: int, body: dict[str, Any] | str, reason: str
) -> None:
    fake = FakeApns({TOKEN_A: (status, body)})

    with caplog.at_level(logging.INFO):
        gone = await sender(fake).send(
            an_update(), [PRODUCTION, ActivityTarget(TOKEN_B, AppVariant.PRODUCTION)]
        )

    assert gone == frozenset()
    assert len(fake.requests) == 2  # the next token still goes
    [refused] = [r for r in caplog.records if r.getMessage() == "live_update_apns_refused"]
    assert (refused.__dict__["status"], refused.__dict__["reason"]) == (status, reason)
    output = logged(caplog)
    for secret in (TOKEN_A, TOKEN_B, bearer_of(fake.requests[0]), PEM.splitlines()[1]):
        assert secret not in output


@pytest.mark.parametrize(
    "error", [httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError]
)
async def test_apns_unreachable_is_logged_and_never_raised(
    caplog: pytest.LogCaptureFixture, error: type[httpx.TransportError]
) -> None:
    """The connection is gone for the rest too: one try, never a timeout per token."""
    fake = FakeApns(error=error)

    with caplog.at_level(logging.INFO):
        gone = await sender(fake).send(
            an_update(), [PRODUCTION, ActivityTarget(TOKEN_B, AppVariant.PRODUCTION)]
        )

    assert gone == frozenset()
    assert len(fake.requests) == 1
    [record] = [r for r in caplog.records if r.getMessage() == "live_update_apns_unavailable"]
    assert (record.__dict__["error_class"], record.__dict__["not_sent"]) == (error.__name__, 2)
    assert TOKEN_A not in logged(caplog)


async def test_a_token_without_its_build_or_not_in_hex_gets_nothing() -> None:
    """No known topic, or a token that would reach the URL's path: skipped, counted."""
    fake = FakeApns()
    targets = [
        ActivityTarget(TOKEN_A, None),
        ActivityTarget("../../3/device/" + TOKEN_B, AppVariant.PRODUCTION),
        ActivityTarget(TOKEN_C, AppVariant.PRODUCTION),
    ]

    await sender(fake).send(an_update(), targets)

    assert [request.url.path for request in fake.requests] == [f"/3/device/{TOKEN_C}"]


@pytest.mark.parametrize(
    ("error", "done"),
    [(None, {TOKEN_A, TOKEN_B}), (httpx.ConnectError, set())],
    ids=["answered", "unreachable"],
)
async def test_an_end_answers_back_the_tokens_it_is_done_with(
    error: type[httpx.TransportError] | None, done: set[str]
) -> None:
    """Accepted or gone: done. A refusal, a token without its build, and every token after
    the connection failed are worth another try (the job service keeps them)."""
    fake = FakeApns(
        {
            TOKEN_B: (410, {"reason": "ExpiredToken", "timestamp": 1}),
            TOKEN_C: (503, {"reason": "ServiceUnavailable"}),
        },
        error,
    )
    targets = [
        PRODUCTION,
        ActivityTarget(TOKEN_B, AppVariant.PRODUCTION),
        ActivityTarget(TOKEN_C, AppVariant.PRODUCTION),
        ActivityTarget("d4" * 32, None),
    ]

    answered = await sender(fake).end(LiveEnd(JOB_ID, "JF-000777", T0), targets)

    assert answered == frozenset(done)


# Acceptance 4: no key, nothing sent, and the log says so


async def test_without_a_key_nothing_is_sent_and_the_log_says_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeApns()

    with caplog.at_level(logging.INFO):
        apns = sender(fake, make_settings())
        gone = await apns.send(an_update(), [PRODUCTION])
        ended = await apns.end(LiveEnd(an_update().job_id, "JF-000777", T0), [PRODUCTION])

    assert (gone, ended) == (frozenset(), frozenset())
    assert fake.requests == []
    assert caplog.messages.count("live_update_apns_not_configured") == 2
    assert "apns_partially_configured" not in caplog.messages


async def test_some_credentials_only_send_nothing_and_name_the_missing_ones(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeApns()

    with caplog.at_level(logging.INFO):
        apns = sender(fake, apns_settings(apns_team_id="", apns_private_key=""))
        await apns.send(an_update(), [PRODUCTION])

    assert fake.requests == []
    [warning] = [r for r in caplog.records if r.getMessage() == "apns_partially_configured"]
    assert warning.__dict__["missing"] == ["APNS_TEAM_ID", "APNS_PRIVATE_KEY"]
    assert "live_update_apns_not_configured" in caplog.messages


@pytest.mark.parametrize(
    "key",
    [
        "not a key",
        ec.generate_private_key(ec.SECP384R1())
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode(),
    ],
    ids=["not_pem", "not_p256"],
)
async def test_a_key_that_cannot_sign_sends_nothing_and_never_logs_it(
    caplog: pytest.LogCaptureFixture, key: str
) -> None:
    fake = FakeApns()

    with caplog.at_level(logging.INFO):
        apns = sender(fake, apns_settings(apns_private_key=key))
        await apns.send(an_update(), [PRODUCTION])

    assert fake.requests == []
    assert "apns_key_invalid" in caplog.messages
    output = logged(caplog)
    assert key not in output
    assert "PRIVATE KEY" not in output
    assert PEM.splitlines()[1] not in output


# Sentry: the token never reaches a breadcrumb or an event (#662 review)


def test_the_sender_calls_the_hosts_the_breadcrumbs_know() -> None:
    assert {APNS_HOST, APNS_SANDBOX_HOST} == APNS_HOSTS


def test_the_sentry_hooks_drop_an_apns_token_wherever_it_is() -> None:
    url = f"https://{APNS_SANDBOX_HOST}:443/3/device/{TOKEN_A}"
    call: Any = {
        "type": "http",
        "category": "httplib",
        "data": {"url": url, "http.method": "POST", "http.response.status_code": 410},
    }
    line: Any = {
        "type": "log",
        "category": "httpx",
        "message": f'HTTP Request: POST {url} "HTTP/2 410 Gone"',
        "data": {"target": f"/3/device/{TOKEN_B}"},
    }
    event: Any = {
        "message": f"push to {url}",
        "logentry": {"message": "push to %s", "formatted": f"push to {url}", "params": [url]},
        "exception": {"values": [{"type": "Error", "value": f"'{url}' failed"}]},
    }

    assert before_breadcrumb(call, {})["data"] == {
        "url": APNS_URL_LABEL,
        "http.method": "POST",
        "http.response.status_code": 410,
    }
    scrubbed = json.dumps([before_breadcrumb(line, {}), before_send(event, {})])
    for token in (TOKEN_A, TOKEN_B):
        assert token not in scrubbed
    assert scrubbed.count("/3/device/[Filtered]") == 6


async def test_sentry_never_gets_an_activity_token(
    sentry_transport: MemoryTransport, caplog: pytest.LogCaptureFixture
) -> None:
    """As the worker runs: Sentry's httpx integration records a breadcrumb of each push, and
    httpx logs each request's URL (at INFO here, the worse case: deployed, its logger is at
    WARNING). An event captured after an update and an end carries neither token, nor the
    provider token or the key."""
    caplog.set_level(logging.INFO, logger="httpx")
    init_sentry(make_settings(sentry_dsn=TEST_DSN))
    fake = FakeApns({TOKEN_B: (503, {"reason": "ServiceUnavailable"})})
    targets = [PRODUCTION, ActivityTarget(TOKEN_B, AppVariant.PREVIEW)]
    apns = sender(fake)

    await apns.send(an_update(), targets)
    await apns.end(LiveEnd(JOB_ID, "JF-000777", T0), targets)
    sentry_sdk.capture_message("apns_probe")
    sentry_sdk.flush()

    payloads = _payloads(sentry_transport)
    [event] = [json.loads(p) for p in payloads if "apns_probe" in p]
    wire = "\n".join(payloads)
    # Neither activity's token, nor the provider token, nor the key's text.
    for secret in (TOKEN_A, TOKEN_B, bearer_of(fake.requests[0]), PEM.splitlines()[1]):
        assert secret not in wire
    assert len({bearer_of(request) for request in fake.requests}) == 1
    crumbs = event["breadcrumbs"]["values"]
    # Earlier tests' breadcrumbs share the scope: the last four calls are this test's.
    calls = [c["data"]["url"] for c in crumbs if c.get("type") == "http"]
    assert calls[-4:] == [APNS_URL_LABEL] * 4
    lines = [c["message"] for c in crumbs if c.get("category") == "httpx"]
    assert len(lines) >= 4
    assert all("/3/device/[Filtered]" in line for line in lines[-4:])


# What APNs answers on each connection: its settings, then a 200 to the one stream a call opens.
APNS_ACCEPTS = [
    hyperframe.frame.SettingsFrame().serialize(),
    hyperframe.frame.HeadersFrame(
        stream_id=1,
        data=hpack.Encoder().encode([(b":status", b"200")]),
        flags=["END_HEADERS", "END_STREAM"],
    ).serialize(),
]


class Http2OverCannedSocket(httpx.AsyncBaseTransport):
    """httpx's own HTTP/2 transport, as the sender uses it in production: httpcore's HTTP/2
    connection, h2, and hpack encoding each request's headers. Only the socket is canned
    (httpcore's mock backend answers APNS_ACCEPTS). Every request is kept."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self._http2 = httpx.AsyncHTTPTransport(http2=True)
        self._http2._pool = httpcore.AsyncConnectionPool(
            http1=False,
            http2=True,
            network_backend=httpcore.AsyncMockBackend(APNS_ACCEPTS, http2=True),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return await self._http2.handle_async_request(request)

    async def aclose(self) -> None:
        await self._http2.aclose()


def secrets_logged(records: list[logging.LogRecord], secrets: set[str]) -> set[str]:
    """The secrets found in the records: in a line as logged, or in a header block a line
    holds, decoded as anyone reading the logs could."""
    found: set[str] = set()
    # A snapshot: with hpack at DEBUG, its decoder below logs too, into the same records.
    for record in tuple(records):
        texts = [record.getMessage(), str(record.__dict__)]
        for arg in record.args if isinstance(record.args, tuple) else ():
            if isinstance(arg, bytes):
                try:
                    texts.append(str(hpack.Decoder().decode(arg)))
                except hpack.HPACKError:
                    continue
        found |= {secret for secret in secrets if any(secret in text for text in texts)}
    return found


async def test_http2_debug_logs_carry_no_activity_token_or_provider_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The Vault's probe (#662): with LOG_LEVEL=DEBUG (the autouse fixture applies it as the
    worker does), an update and an end through the real HTTP/2 path log neither the activity
    token (hpack logs each header, the :path too) nor the provider token (hpack logs each
    encoded block, which decodes back to `authorization`). The control run, hpack let down to
    DEBUG, shows the requests went through hpack: both secrets are then in the logs."""
    caplog.set_level(logging.DEBUG)

    async def push(transport: Http2OverCannedSocket) -> set[str]:
        caplog.clear()
        apns = ApnsLiveActivitySender(
            ApnsCredentials.from_settings(apns_settings()),
            timeout_seconds=2.0,
            clock=lambda: T0,
            transport=transport,
        )
        assert await apns.send(an_update(), [PRODUCTION]) == frozenset()
        ended = await apns.end(LiveEnd(JOB_ID, "JF-000777", T0), [PRODUCTION])
        assert ended == frozenset({TOKEN_A})  # APNs's 200 came back over HTTP/2
        assert len(transport.requests) == 2
        return {TOKEN_A, *(bearer_of(request) for request in transport.requests)}

    secrets = await push(Http2OverCannedSocket())
    assert secrets_logged(caplog.records, secrets) == set()

    hpack_logger = logging.getLogger("hpack")
    level = hpack_logger.level
    hpack_logger.setLevel(logging.DEBUG)
    try:
        secrets = await push(Http2OverCannedSocket())
    finally:
        hpack_logger.setLevel(level)
    assert secrets_logged(caplog.records, secrets) == secrets
