"""Fixed-window rate limiting on Redis, for routes that do expensive work before any auth.

A limit is checked in a FastAPI dependency, so a limited request never reaches the service.
Keys are `rl:<scope>:<identifier>:<window index>`. Identifiers that are PII (an email, a phone)
arrive as an HMAC-SHA-256 under RATE_LIMIT_KEY_SECRET (#137): emails and phone numbers are few
enough that a plain hash could be reversed by enumeration if Redis contents leaked.

Where the same thing may ask again and must count once (an event that its sender delivers again
after a 503), a counter is the wrong tool: `admit` keeps who was let in, in one sorted set at
`rl:<scope>:<identifier>`, over a rolling window (#878).
"""

import asyncio
import hashlib
import hmac
import ipaddress
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Final, Protocol

from fastapi import Depends
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.requests import Request

from app.config import RATE_LIMIT_KEY_SECRET_REQUIRED_IN, Settings, get_app_settings
from app.errors import AppError

logger = logging.getLogger(__name__)

KEY_PREFIX: Final = "rl"
# An IPv6 client counts as one bucket per /64, the smallest network an ISP or a host is given.
IPV6_BUCKET_PREFIX_LENGTH: Final = 64
# Not a secret: the key development and test runs use when RATE_LIMIT_KEY_SECRET is unset.
# Settings refuses to start staging or production without the real one.
DEVELOPMENT_HMAC_KEY: Final = "jack-fix-it-development-rate-limit-key-not-secret"

# INCR, and EXPIRE only on the first hit of the window, as one atomic step.
_INCREMENT_SCRIPT: Final = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""

# KEYS[1]: who has a place, a sorted set scored by when each place ends (ms). ARGV: now (ms), a
# place's lifetime (ms), how many places there are, who asks. Returns 1 with a place from now on,
# the one it had or a free one; 0, with nothing written, when there is none.
_ADMIT_SCRIPT: Final = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
if not redis.call('ZSCORE', KEYS[1], ARGV[4])
    and redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then
  return 0
end
redis.call('ZADD', KEYS[1], tonumber(ARGV[1]) + tonumber(ARGV[2]), ARGV[4])
redis.call('PEXPIRE', KEYS[1], ARGV[2])
return 1
"""


class RateLimitedError(AppError):
    """One body for every limit, so a 429 never tells which limit (or whose email) was hit."""

    status_code = 429
    code = "rate_limited"
    message = "Too many requests. Try again later."

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__()
        self.headers = {"Retry-After": str(retry_after_seconds)}


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    retry_after_seconds: int


class RateLimiter(Protocol):
    async def hit(
        self, scope: str, identifier: str, *, limit: int, window_seconds: int
    ) -> RateLimitResult:
        """Counts one request and says whether it is within `limit` for the current window."""
        ...


class AdmittingRateLimiter(RateLimiter, Protocol):
    """A RateLimiter for what may come again: it counts who asks, not how often."""

    async def admit(
        self, scope: str, identifier: str, member: str, *, limit: int, window_seconds: int
    ) -> bool:
        """Whether `member` is one of the `limit` members `identifier` admits in a rolling window.
        One admitted keeps its place, for `window_seconds` from the last time it asked, however
        full it is by then. One refused leaves no trace: it is new again the next time."""
        ...


def window_position(now: float, window_seconds: int) -> tuple[int, int]:
    """The fixed window `now` falls in, and the seconds left in it (at least 1)."""
    index = int(now // window_seconds)
    return index, max(1, math.ceil((index + 1) * window_seconds - now))


class RedisRateLimiter:
    def __init__(
        self, redis: Redis, *, prefix: str = KEY_PREFIX, clock: Callable[[], float] = time.time
    ) -> None:
        self._increment = redis.register_script(_INCREMENT_SCRIPT)
        self._admit = redis.register_script(_ADMIT_SCRIPT)
        self._prefix = prefix
        self._clock = clock

    async def hit(
        self, scope: str, identifier: str, *, limit: int, window_seconds: int
    ) -> RateLimitResult:
        index, retry_after = window_position(self._clock(), window_seconds)
        key = f"{self._prefix}:{scope}:{identifier}:{index}"
        count = int(await self._increment(keys=[key], args=[window_seconds]))
        return RateLimitResult(allowed=count <= limit, retry_after_seconds=retry_after)

    async def admit(
        self, scope: str, identifier: str, member: str, *, limit: int, window_seconds: int
    ) -> bool:
        now = int(self._clock() * 1000)
        return bool(
            await self._admit(
                keys=[f"{self._prefix}:{scope}:{identifier}"],
                args=[now, window_seconds * 1000, limit, member],
            )
        )


def hashed_identifier(value: str, secret: str) -> str:
    """For identifiers that are PII, such as an email: the key carries only the keyed digest."""
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class IdentifierHasher:
    """hashed_identifier under the configured secret; build it with `from_settings`."""

    secret: str = field(repr=False)

    @classmethod
    def from_settings(cls, settings: Settings) -> "IdentifierHasher":
        if settings.rate_limit_key_secret is not None:
            return cls(settings.rate_limit_key_secret.get_secret_value())
        # Settings already refuses this; a hand-built Settings must not reach the fallback.
        if settings.app_env in RATE_LIMIT_KEY_SECRET_REQUIRED_IN:
            raise RuntimeError("RATE_LIMIT_KEY_SECRET is not set")
        return cls(DEVELOPMENT_HMAC_KEY)

    def __call__(self, value: str) -> str:
        return hashed_identifier(value, self.secret)


def get_identifier_hasher(
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> IdentifierHasher:
    return IdentifierHasher.from_settings(settings)


def get_rate_limiter(request: Request) -> AdmittingRateLimiter:
    redis: Redis = request.app.state.redis
    return RedisRateLimiter(redis)


class RateLimitUnavailableError(Exception):
    """A count could not be taken (Redis down, erroring or too slow): the caller refuses."""


async def hit_closed(
    limiter: RateLimiter,
    scope: str,
    identifier: str,
    *,
    limit: int,
    window_seconds: int,
    timeout_seconds: float,
) -> RateLimitResult:
    """Counts one request like enforce_limit, but fails CLOSED: when Redis is down, errors or
    does not answer within `timeout_seconds`, raises RateLimitUnavailableError (logged at
    ERROR) instead of letting the request through. For the routes whose limit is the only thing
    between a flood and a cost (an email, an SMS): the caller refuses, storing and sending
    nothing. Never logs the identifier."""
    try:
        async with asyncio.timeout(timeout_seconds):
            return await limiter.hit(scope, identifier, limit=limit, window_seconds=window_seconds)
    except (RedisError, OSError):  # OSError includes TimeoutError
        logger.error("rate_limit_unavailable", extra={"scope": scope, "fail": "closed"})
        raise RateLimitUnavailableError from None


async def admit_closed(
    limiter: AdmittingRateLimiter,
    scope: str,
    identifier: str,
    member: str,
    *,
    limit: int,
    window_seconds: int,
    timeout_seconds: float,
) -> bool:
    """`limiter.admit`, failing CLOSED as hit_closed does. Never logs the identifier or the
    member."""
    try:
        async with asyncio.timeout(timeout_seconds):
            return await limiter.admit(
                scope, identifier, member, limit=limit, window_seconds=window_seconds
            )
    except (RedisError, OSError):  # OSError includes TimeoutError
        logger.error("rate_limit_unavailable", extra={"scope": scope, "fail": "closed"})
        raise RateLimitUnavailableError from None


async def enforce_limit_closed(
    limiter: RateLimiter,
    scope: str,
    identifier: str,
    *,
    limit: int,
    window_seconds: int,
    timeout_seconds: float,
) -> None:
    """Raises RateLimitedError above the limit, and RateLimitUnavailableError when the count
    cannot be taken (see hit_closed)."""
    result = await hit_closed(
        limiter,
        scope,
        identifier,
        limit=limit,
        window_seconds=window_seconds,
        timeout_seconds=timeout_seconds,
    )
    if not result.allowed:
        raise RateLimitedError(result.retry_after_seconds)


async def enforce_limit(
    limiter: RateLimiter,
    scope: str,
    identifier: str,
    *,
    limit: int,
    window_seconds: int,
    timeout_seconds: float,
) -> None:
    """Raises RateLimitedError above the limit.

    Fails open: when Redis is down, errors or does not answer within `timeout_seconds`, the
    request goes through and the outage is logged at ERROR (Sentry sees it). Availability wins
    over protection here; /health/ready already reports Redis as unavailable.
    """
    try:
        async with asyncio.timeout(timeout_seconds):
            result = await limiter.hit(
                scope, identifier, limit=limit, window_seconds=window_seconds
            )
    except (RedisError, OSError):  # OSError includes TimeoutError
        logger.error("rate_limit_unavailable", extra={"scope": scope})
        return
    if not result.allowed:
        raise RateLimitedError(result.retry_after_seconds)


def client_ip(request: Request) -> str:
    """The key a per-IP limit counts the caller by: their address (an IPv6 one as its /64, see
    `bucket_ip`).

    Behind a proxy, uvicorn takes it from X-Forwarded-For, only for proxies in FORWARDED_ALLOW_IPS.
    """
    if request.client is None:
        return "unknown"
    host = request.client.host
    return bucket_ip(host) or host


def normalized_ip(value: str) -> str | None:
    """`value` as an address, the one form a bucket is keyed by; None when it is not one. An IPv6
    zone id (`fe80::1%eth0`) is dropped: it is a local interface name, not part of the address,
    and an unbounded string a caller could make each key different with."""
    try:
        # Only an IPv6 address has a zone id; an IPv4 one with `%` stays no address.
        address = ipaddress.ip_address(value.split("%", 1)[0] if ":" in value else value)
    except ValueError:
        return None
    # An IPv4 client on the dual-stack socket arrives as ::ffff:a.b.c.d: one client, one bucket.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(address)


def bucket_ip(value: str) -> str | None:
    """The key a per-IP limit counts `value` by, None when it is not an address (#817). An IPv4
    address is its own key. An IPv6 address is keyed by its /64 (`2001:db8:1:2::/64`): the
    network a household or a host is given, so one client with a /64 cannot take a fresh bucket
    per address (2^64 of them) and never meet its limit."""
    address = normalized_ip(value)
    if address is None:
        return None
    parsed = ipaddress.ip_address(address)
    if isinstance(parsed, ipaddress.IPv6Address):
        return str(ipaddress.ip_network((parsed, IPV6_BUCKET_PREFIX_LENGTH), strict=False))
    return address


def limit_per_ip(scope: str) -> Callable[..., Awaitable[None]]:
    """A dependency allowing AUTH_RATE_LIMIT_REQUESTS per client IP per window on one route."""

    async def dependency(
        request: Request,
        limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
        settings: Annotated[Settings, Depends(get_app_settings)],
    ) -> None:
        await enforce_limit(
            limiter,
            scope,
            client_ip(request),
            limit=settings.auth_rate_limit_requests,
            window_seconds=settings.auth_rate_limit_window_seconds,
            timeout_seconds=settings.rate_limit_timeout_seconds,
        )

    return dependency
