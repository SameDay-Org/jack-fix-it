"""The client address from CLIENT_IP_HEADER, behind Railway's edge (#762).

A trusted proxy (FORWARDED_ALLOW_IPS) overwrites the header; a value from anywhere else is
ignored, whatever it says. The per-IP limits key on the resolved address.
"""

import asyncio
import logging

import httpx
import pytest
import uvicorn
from fastapi import Depends, FastAPI, Request
from pydantic import ValidationError
from starlette.types import Receive, Scope, Send

from app import serve
from app.client_ip import ClientIpHeaderMiddleware, TrustedPeers
from app.errors import register_error_handlers
from app.main import create_app
from app.rate_limit import client_ip, get_rate_limiter, limit_per_ip, normalized_ip
from tests.conftest import (
    TEST_EMAIL_SETTINGS,
    TEST_RATE_LIMIT_SETTINGS,
    TEST_REFRESH_SETTINGS,
    TEST_STORAGE_SETTINGS,
    TEST_STRIPE_SETTINGS,
    TEST_TWILIO_SETTINGS,
    TEST_WEB_SERVICE_SETTINGS,
    InMemoryRateLimiter,
    make_settings,
)

# Documentation addresses (RFC 5737, RFC 3849) standing in for real ones.
EDGE = "100.64.3.9"  # inside Railway's 100.64.0.0/10
EDGE_RANGE = "100.64.0.0/10"
VISITOR = "203.0.113.7"
OTHER_VISITOR = "198.51.100.23"
VISITOR_V6 = "2001:db8::7"
VISITOR_V6_KEY = "2001:db8::/64"  # an IPv6 client is counted by its /64 (#817)
ELSEWHERE = "192.0.2.50"  # a peer outside the edge's range, e.g. a direct caller
HEADER = "x-real-ip"


def probe_app(*, forwarded_allow_ips: str = EDGE_RANGE) -> FastAPI:
    """One route answering with the client address the rest of the API would use."""
    app = FastAPI()

    @app.get("/ip")
    async def ip(request: Request) -> dict[str, str]:
        return {"ip": client_ip(request)}

    app.add_middleware(
        ClientIpHeaderMiddleware, header=HEADER, forwarded_allow_ips=forwarded_allow_ips
    )
    return app


async def seen(
    peer: str, headers: dict[str, str] | None = None, *, forwarded_allow_ips: str = EDGE_RANGE
) -> str:
    transport = httpx.ASGITransport(
        app=probe_app(forwarded_allow_ips=forwarded_allow_ips), client=(peer, 40_000)
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        body = (await client.get("/ip", headers=headers)).json()
    assert isinstance(body, dict)
    return str(body["ip"])


async def test_a_trusted_proxy_names_the_client_in_the_header() -> None:
    assert await seen(EDGE, {HEADER: VISITOR}) == VISITOR


async def test_a_forged_header_from_a_peer_that_is_no_proxy_is_ignored() -> None:
    assert await seen(ELSEWHERE, {HEADER: VISITOR}) == ELSEWHERE


async def test_a_missing_header_falls_back_to_the_peer() -> None:
    assert await seen(EDGE) == EDGE
    assert await seen(ELSEWHERE) == ELSEWHERE


@pytest.mark.parametrize("value", ["", "   ", "not-an-address", "203.0.113.7.9", "999.1.1.1"])
async def test_a_value_that_is_no_address_falls_back_to_the_peer(value: str) -> None:
    assert await seen(EDGE, {HEADER: value}) == EDGE


async def test_ipv6_and_ipv4_mapped_forms_normalize_to_one_address() -> None:
    assert await seen(EDGE, {HEADER: VISITOR_V6}) == VISITOR_V6_KEY
    assert await seen(EDGE, {HEADER: "2001:0DB8:0:0:0:0:0:7"}) == VISITOR_V6_KEY
    assert await seen(EDGE, {HEADER: "2001:db8::ffff:1:2"}) == VISITOR_V6_KEY  # the same /64
    assert await seen(EDGE, {HEADER: f"::ffff:{VISITOR}"}) == VISITOR


async def test_an_ipv4_proxy_on_the_dual_stack_socket_is_still_trusted() -> None:
    # The peer of an IPv4 connection to the "::" listener is ::ffff:a.b.c.d.
    assert await seen(f"::ffff:{EDGE}", {HEADER: VISITOR}) == VISITOR
    assert await seen(f"::ffff:{ELSEWHERE}", {HEADER: VISITOR}) == ELSEWHERE


async def test_the_last_value_counts_not_a_client_prefix() -> None:
    # A comma list or a repeated header: the entry nearest the proxy, never the first.
    assert await seen(EDGE, {HEADER: f"{OTHER_VISITOR}, {VISITOR}"}) == VISITOR
    transport = httpx.ASGITransport(app=probe_app(), client=(EDGE, 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/ip", headers=[(HEADER, OTHER_VISITOR), (HEADER, VISITOR)])
    assert response.json() == {"ip": VISITOR}


async def test_x_forwarded_for_is_never_read_with_the_header_setting() -> None:
    assert await seen(EDGE, {"X-Forwarded-For": OTHER_VISITOR}) == EDGE
    assert await seen(EDGE, {"X-Forwarded-For": OTHER_VISITOR, HEADER: VISITOR}) == VISITOR


async def test_every_peer_is_trusted_with_a_star() -> None:
    assert await seen(ELSEWHERE, {HEADER: VISITOR}, forwarded_allow_ips="*") == VISITOR


def test_trusted_peers_read_the_list_as_uvicorn_does() -> None:
    peers = TrustedPeers(" 127.0.0.1 ,fd00::/8, 100.64.0.0/10, /run/proxy.sock")
    assert peers.trusts("127.0.0.1")
    assert peers.trusts("::ffff:127.0.0.1")
    assert peers.trusts("fd12::1")
    assert peers.trusts("100.127.255.255")
    assert not peers.trusts("100.128.0.0")
    assert not peers.trusts("127.0.0.2")
    assert not peers.trusts("not-an-address")
    assert not TrustedPeers("").trusts("127.0.0.1")


async def test_the_per_ip_limits_key_on_the_address_in_the_header() -> None:
    app = FastAPI()
    register_error_handlers(app)  # the limit is an exception: this turns it into the 429
    limiter = InMemoryRateLimiter(clock=lambda: 1_000.0)
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    app.state.settings = make_settings(
        auth_rate_limit_requests=2, auth_rate_limit_window_seconds=60
    )

    @app.get("/limited", dependencies=[Depends(limit_per_ip("probe"))])
    async def limited() -> dict[str, str]:
        return {}

    app.add_middleware(ClientIpHeaderMiddleware, header=HEADER, forwarded_allow_ips=EDGE_RANGE)

    async def status(peer: str, headers: dict[str, str]) -> int:
        transport = httpx.ASGITransport(app=app, client=(peer, 40_000))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return (await client.get("/limited", headers=headers)).status_code

    # One visitor behind the one edge address: two allowed, then limited, whatever else it sends.
    assert [await status(EDGE, {HEADER: VISITOR}) for _ in range(2)] == [200, 200]
    assert await status(EDGE, {HEADER: VISITOR}) == 429
    assert await status(EDGE, {HEADER: VISITOR, "X-Forwarded-For": OTHER_VISITOR}) == 429
    # Another visitor through the same edge address has a limit of their own.
    assert await status(EDGE, {HEADER: OTHER_VISITOR}) == 200
    # A direct caller cannot borrow or dodge a visitor's limit by forging the header.
    assert [await status(ELSEWHERE, {HEADER: f"{n}.0.0.1"}) for n in (1, 2)] == [200, 200]
    assert await status(ELSEWHERE, {HEADER: "9.9.9.9"}) == 429


async def test_create_app_adds_the_middleware_only_when_the_header_is_set() -> None:
    async def resolved(**settings: object) -> str:
        app = create_app(make_settings(forwarded_allow_ips=EDGE_RANGE, **settings))

        @app.get("/ip")
        async def ip(request: Request) -> dict[str, str]:
            return {"ip": client_ip(request)}

        transport = httpx.ASGITransport(app=app, client=(EDGE, 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            body = (await client.get("/ip", headers={HEADER: VISITOR})).json()
        return str(body["ip"])

    assert await resolved(client_ip_header=HEADER) == VISITOR
    # Unset: no middleware here (uvicorn's own reading of X-Forwarded-For stays as it was).
    assert await resolved() == EDGE


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("  ", None),
        (" X-Real-IP ", "x-real-ip"),
        ("CF-Connecting-IP", "cf-connecting-ip"),
    ],
)
def test_the_header_setting_is_one_lowercase_name(raw: str | None, expected: str | None) -> None:
    assert make_settings(client_ip_header=raw).client_ip_header == expected


@pytest.mark.parametrize(
    "raw",
    ["x-forwarded-for", "X-Forwarded-For", "x-jfi-client-ip", "x real ip", "x-real-ip, x-b", "a:b"],
)
def test_a_header_that_is_not_one_plain_edge_header_is_refused(raw: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(client_ip_header=raw)


def test_uvicorn_reads_x_forwarded_for_only_without_the_header_setting() -> None:
    assert serve.build_config(make_settings()).proxy_headers is True
    assert serve.build_config(make_settings(client_ip_header=HEADER)).proxy_headers is False


async def echo_client(scope: Scope, receive: Receive, send: Send) -> None:
    """Answers with the client address of the request, after the middleware."""
    assert scope["type"] == "http"
    host = scope["client"][0] if scope["client"] else ""
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": host.encode()})


async def test_over_a_real_socket_the_header_wins_and_x_forwarded_for_does_not() -> None:
    # The default dual-stack listener with the proxy connecting over IPv4 (127.0.0.1 is the
    # proxy here), through uvicorn's real config: its own proxy-header handling must be off.
    settings = make_settings(host="::", forwarded_allow_ips="127.0.0.1", client_ip_header=HEADER)
    config = serve.build_config(settings)
    config.app = ClientIpHeaderMiddleware(
        echo_client, header=HEADER, forwarded_allow_ips=settings.forwarded_allow_ips
    )
    config.factory = False
    config.lifespan = "off"
    server = uvicorn.Server(config)
    sock = serve.dual_stack_socket(0)
    port = sock.getsockname()[1]
    sock.listen()
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            url = f"http://127.0.0.1:{port}/"
            through_edge = await client.get(url, headers={HEADER: VISITOR})
            only_forwarded = await client.get(url, headers={"X-Forwarded-For": OTHER_VISITOR})
            both = await client.get(
                url, headers={"X-Forwarded-For": OTHER_VISITOR, HEADER: VISITOR}
            )
    finally:
        server.should_exit = True
        await task
        sock.close()

    assert through_edge.text == VISITOR
    assert only_forwarded.text == "::ffff:127.0.0.1"  # the peer, untouched
    assert both.text == VISITOR


# ---- The Vault's follow-ups on #803 (N2, N3, N4) ----


def public_settings(app_env: str, **overrides: object) -> object:
    """Settings complete for staging or production, so only the one rule under test can fail."""
    complete: dict[str, object] = {
        "app_env": app_env,
        "jwt_secret": "s" * 32,
        **TEST_STORAGE_SETTINGS,
        **TEST_TWILIO_SETTINGS,
        **TEST_RATE_LIMIT_SETTINGS,
        **TEST_REFRESH_SETTINGS,
        **TEST_WEB_SERVICE_SETTINGS,
        **TEST_EMAIL_SETTINGS,
        **TEST_STRIPE_SETTINGS,
    }
    return make_settings(**{**complete, **overrides})


@pytest.mark.parametrize("app_env", ["staging", "production"])
@pytest.mark.parametrize(
    "allowed", ["*", "0.0.0.0/0", "::/0", "100.64.0.0/10, 0.0.0.0/0", " * ", "::ffff:0:0/0, ::/0"]
)
def test_the_header_with_an_everyone_allowlist_is_refused_where_it_is_public(
    app_env: str, allowed: str
) -> None:
    """N2: with the header set, every peer trusted means a direct caller is never limited and can
    fill a victim's bucket: refused at startup in staging and production."""
    with pytest.raises(ValidationError, match="FORWARDED_ALLOW_IPS must list the proxy"):
        public_settings(app_env, client_ip_header=HEADER, forwarded_allow_ips=allowed)


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_a_proxy_list_is_accepted_and_so_is_everyone_without_the_header(app_env: str) -> None:
    public_settings(app_env, client_ip_header=HEADER, forwarded_allow_ips=EDGE_RANGE)
    public_settings(app_env, client_ip_header=HEADER, forwarded_allow_ips="100.64.0.0/10,::1")
    # Without the header nothing here changes: uvicorn's own X-Forwarded-For handling, as before.
    public_settings(app_env, forwarded_allow_ips="*")


@pytest.mark.parametrize("app_env", ["development", "test"])
def test_the_everyone_allowlist_stays_allowed_locally(app_env: str) -> None:
    settings = make_settings(app_env=app_env, client_ip_header=HEADER, forwarded_allow_ips="*")

    assert settings.client_ip_header == HEADER


def test_an_ipv6_zone_id_is_dropped_and_no_key_is_made_of_it() -> None:
    """N4: `fe80::1%eth0` is one address, and a 4 KB zone id cannot make a 4 KB bucket key."""
    assert normalized_ip("fe80::1%eth0") == "fe80::1"
    assert normalized_ip("fe80::1%" + "z" * 4000) == "fe80::1"
    assert normalized_ip("203.0.113.7%eth0") is None  # a zone id belongs to IPv6 only
    assert normalized_ip("%eth0") is None


async def test_a_zone_id_in_the_header_of_the_edge_is_one_bucket_not_a_new_key() -> None:
    assert await seen(EDGE, {HEADER: "fe80::1%one"}) == "fe80::/64"
    assert await seen(EDGE, {HEADER: "fe80::1%" + "z" * 4000}) == "fe80::/64"


# ---- #822: what the middleware writes to the scope, and who counts as a trusted peer ----


async def scope_client_of(
    peer: str, headers: dict[str, str] | None = None, *, forwarded_allow_ips: str = EDGE_RANGE
) -> str:
    """The `scope["client"]` host the application behind the middleware sees (not a bucket key)."""
    wrapped = ClientIpHeaderMiddleware(
        echo_client, header=HEADER, forwarded_allow_ips=forwarded_allow_ips
    )
    transport = httpx.ASGITransport(app=wrapped, client=(peer, 40_000))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return (await client.get("/ip", headers=headers)).text


@pytest.mark.parametrize(
    ("value", "address"),
    [
        ("2001:db8:1:2::ffff", "2001:db8:1:2::ffff"),
        ("2001:0DB8:0:0:0:0:0:7", "2001:db8::7"),
        ("fe80::1%eth0", "fe80::1"),
        (f"::ffff:{VISITOR}", VISITOR),
        (VISITOR, VISITOR),
    ],
)
async def test_the_scope_keeps_the_exact_address_never_its_64_bucket(
    value: str, address: str
) -> None:
    """The bucket is made where the limit reads the address (`rate_limit.bucket_ip`): the scope
    holds the client's address, which logs and every other reader may need exactly."""
    assert await scope_client_of(EDGE, {HEADER: value}) == address


async def test_a_trusted_peer_is_matched_exactly_not_by_its_64() -> None:
    """One host in the list does not make its whole /64 trusted: a neighbour in that /64 is a
    direct caller, so its header is ignored and its own address stays."""
    allowed = "2001:db8:1:2::1"
    assert (
        await scope_client_of("2001:db8:1:2::1", {HEADER: VISITOR}, forwarded_allow_ips=allowed)
        == VISITOR
    )
    assert (
        await scope_client_of("2001:db8:1:2::2", {HEADER: VISITOR}, forwarded_allow_ips=allowed)
        == "2001:db8:1:2::2"
    )
    assert (
        await scope_client_of(
            "2001:db8:1:2:ffff::1", {HEADER: VISITOR}, forwarded_allow_ips=allowed
        )
        == "2001:db8:1:2:ffff::1"
    )


def test_trusted_peers_match_an_address_or_a_network_exactly() -> None:
    peers = TrustedPeers("2001:db8:1:2::1, 2001:db8:5::/48, 100.64.3.9")
    assert peers.trusts("2001:db8:1:2::1")
    assert not peers.trusts("2001:db8:1:2::2")  # same /64, not in the list
    assert not peers.trusts("2001:db8:1:3::1")  # the next /64
    assert peers.trusts("2001:db8:5:ffff::1")  # inside the listed /48
    assert not peers.trusts("2001:db8:6::1")
    assert peers.trusts("100.64.3.9")
    assert not peers.trusts("100.64.3.10")
    assert peers.trusts("::ffff:100.64.3.9")  # IPv4 on the dual-stack socket


class Ticking:
    """A clock the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def warned(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


THROTTLED: dict[tuple[int, str, str], ClientIpHeaderMiddleware] = {}


def throttled_middleware(clock: Ticking, header: str, allowed: str) -> ClientIpHeaderMiddleware:
    app = FastAPI()

    @app.get("/{rest:path}")
    async def anything(rest: str) -> dict[str, str]:
        return {}

    return ClientIpHeaderMiddleware(
        app, header=header, forwarded_allow_ips=allowed, warn_interval=60, clock=clock
    )


async def call_through(
    clock: Ticking,
    peer: str,
    headers: dict[str, str] | None = None,
    *,
    header: str = HEADER,
    path: str = "/ip",
    allowed: str = EDGE_RANGE,
) -> None:
    # One middleware per clock and configuration: its throttle is what the tests watch.
    wrapped = THROTTLED.setdefault(
        (id(clock), header, allowed), throttled_middleware(clock, header, allowed)
    )
    transport = httpx.ASGITransport(app=wrapped, client=(peer, 40_000))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.get(path, headers=headers)


async def test_a_missing_or_invalid_header_from_the_edge_warns_once_a_minute(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """N3, case 1: the edge is trusted but the header is not there (a typo in the setting, an
    edge that stopped setting it) or is no address: every visitor falls into one bucket."""
    caplog.set_level(logging.WARNING)
    clock = Ticking()

    await call_through(clock, EDGE)  # missing
    await call_through(clock, EDGE, {HEADER: "not-an-address"})  # invalid, same minute
    first = warned(caplog)
    clock.now += 59
    await call_through(clock, EDGE)
    within = warned(caplog)
    clock.now += 2  # 61 seconds after the first
    await call_through(clock, EDGE)

    assert first == ["client_ip_header_missing_from_trusted_peer"]
    assert within == first
    assert warned(caplog) == first * 2


async def test_a_typo_in_the_header_name_shows_up_as_the_edge_header_missing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)

    await call_through(Ticking(), EDGE, {"x-real-ip": VISITOR}, header="x-real-ip2")

    assert warned(caplog) == ["client_ip_header_missing_from_trusted_peer"]


async def test_the_header_from_a_peer_that_is_not_trusted_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """N3, case 2: the proxy is not in FORWARDED_ALLOW_IPS (the default 127.0.0.1, say): its
    header is ignored and every visitor shares the proxy's bucket."""
    caplog.set_level(logging.WARNING)
    clock = Ticking()

    await call_through(clock, EDGE, {HEADER: VISITOR}, allowed="127.0.0.1")
    await call_through(clock, EDGE, {HEADER: VISITOR}, allowed="127.0.0.1")

    assert warned(caplog) == ["client_ip_header_from_untrusted_peer"]


async def test_the_two_warnings_are_throttled_separately() -> None:
    clock = Ticking()
    middleware = ClientIpHeaderMiddleware(
        probe_app(), header=HEADER, forwarded_allow_ips=EDGE_RANGE, warn_interval=60, clock=clock
    )

    middleware._warn("one")
    middleware._warn("two")
    assert set(middleware._last_warned) == {"one", "two"}


@pytest.mark.parametrize(
    ("peer", "headers", "path"),
    [
        (EDGE, {HEADER: VISITOR}, "/ip"),  # the normal case
        (ELSEWHERE, None, "/ip"),  # a direct caller, no header: nothing to say
        (EDGE, None, "/health/ready"),  # Railway's own health check has no visitor
        (EDGE, None, "/health"),
        (ELSEWHERE, {HEADER: VISITOR}, "/health/ready"),
    ],
)
async def test_the_normal_cases_and_health_checks_never_warn(
    caplog: pytest.LogCaptureFixture, peer: str, headers: dict[str, str] | None, path: str
) -> None:
    caplog.set_level(logging.WARNING)

    await call_through(Ticking(), peer, headers, path=path)

    assert warned(caplog) == []


async def test_a_warning_carries_no_address(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    await call_through(Ticking(), EDGE, {HEADER: "not-an-address-198.51.100.99"})
    await call_through(Ticking(), ELSEWHERE, {HEADER: VISITOR}, allowed="127.0.0.1")

    text = " ".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
    for address in (EDGE, ELSEWHERE, VISITOR, "198.51.100.99"):
        assert address not in text


def test_the_warning_interval_is_a_setting() -> None:
    assert make_settings().client_ip_warn_interval_seconds == 60
    assert make_settings(client_ip_warn_interval_seconds=5).client_ip_warn_interval_seconds == 5
    with pytest.raises(ValidationError):
        make_settings(client_ip_warn_interval_seconds=0)
