"""The caller's address from the one edge header a proxy overwrites (CLIENT_IP_HEADER, #762).

Without CLIENT_IP_HEADER, uvicorn reads X-Forwarded-For for peers in FORWARDED_ALLOW_IPS and
this module is not used. On Railway the edge REBUILDS X-Forwarded-For (how many entries, and in
what order, is not guaranteed), while it overwrites X-Real-IP with the address it saw. So there
CLIENT_IP_HEADER=x-real-ip, uvicorn's own reading is turned off (`proxy_headers=False`) and
`ClientIpHeaderMiddleware` does the one thing it needs:

- the peer is in FORWARDED_ALLOW_IPS (the edge): the header's address replaces the socket peer
  in `scope["client"]`, which is what `rate_limit.client_ip` and everything else reads;
- the peer is anywhere else, the header is missing, or its value is not an address: the socket
  peer stays. A value a client sent itself never counts for a peer that is not a trusted proxy.

The trust boundary, said plainly. FORWARDED_ALLOW_IPS is a DEPLOYMENT ASSUMPTION, not proof of
the edge's identity: this module cannot tell that a peer in the list is Railway's edge, only that
the operator said so. Any caller that connects from an address in the list can name its own client
address in the header; it is the proxy's job to overwrite it. A caller outside the list (a direct
caller, and a service on railway.internal only for as long as its addresses stay outside the list:
Railway publishes no range for them, so check it on staging, docs/railway.md) keeps its socket
address and its header is ignored. The list must be the edge's range: a list that trusts every
address (`*`, a /0, or networks that together cover a whole family, config.py `_trusts_every_peer`)
is refused at startup in staging, in production and on any Railway deployment.
X-Forwarded-For is not used here: its entry count and order are unsupported and not guaranteed
by Railway.
"""

import ipaddress
import logging
import time
from collections.abc import Callable, Sequence

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.rate_limit import normalized_ip

logger = logging.getLogger(__name__)

IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
# Health checks come from Railway itself, with no client in front of them: never a misconfiguration.
HEALTH_PATH_PREFIX = "/health"


class TrustedPeers:
    """FORWARDED_ALLOW_IPS as uvicorn reads it (CSV of addresses and networks, or `*`)."""

    def __init__(self, forwarded_allow_ips: str) -> None:
        entries = [entry.strip() for entry in forwarded_allow_ips.split(",") if entry.strip()]
        self.everyone = entries == ["*"]
        self.networks: list[IpNetwork] = []
        for entry in entries:
            try:
                self.networks.append(ipaddress.ip_network(entry))  # strict, as uvicorn parses it
            except ValueError:
                continue  # `*` among others, or a unix socket path: never an address

    def trusts(self, peer: str) -> bool:
        if self.everyone:
            return True
        host = normalized_ip(peer)  # an IPv4 peer on the dual-stack socket is ::ffff:a.b.c.d
        if host is None:
            return False
        address = ipaddress.ip_address(host)
        return any(
            address.version == network.version and address in network for network in self.networks
        )


def header_address(headers: Headers, name: str) -> str | None:
    """The address in the header's last value (its last comma entry), normalized; None when the
    header is missing or that value is not an address."""
    values: Sequence[str] = headers.getlist(name)
    if not values:
        return None
    last = values[-1].rsplit(",", 1)[-1].strip()
    return normalized_ip(last)


class ClientIpHeaderMiddleware:
    """Puts the edge header's address in `scope["client"]` for trusted peers (see the module).

    The two ways this silently stops working, each one shared bucket for every visitor, are
    logged as a WARNING at most once per `warn_interval` seconds each, never with an address:
    the header missing (or not an address) from a trusted peer (a typo in CLIENT_IP_HEADER, an
    edge that no longer sets it), and the header sent by a peer that is not trusted (the proxy's
    address is not in FORWARDED_ALLOW_IPS, the default 127.0.0.1 for one)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        header: str,
        forwarded_allow_ips: str,
        warn_interval: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.header = header.lower()
        self.peers = TrustedPeers(forwarded_allow_ips)
        self._warn_interval = warn_interval
        self._clock = clock
        self._last_warned: dict[str, float] = {}

    def _warn(self, event: str) -> None:
        now = self._clock()
        last = self._last_warned.get(event)
        if last is not None and now - last < self._warn_interval:
            return
        self._last_warned[event] = now
        logger.warning(event, extra={"header": self.header})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            if client is not None:
                self._resolve(scope, client[0])
        await self.app(scope, receive, send)

    def _resolve(self, scope: Scope, peer: str) -> None:
        headers = Headers(scope=scope)
        # A health check comes from Railway itself, with no visitor in front of it: it is no sign
        # of a misconfiguration, so it never warns.
        quiet = str(scope.get("path", "")).startswith(HEALTH_PATH_PREFIX)
        if self.peers.trusts(peer):
            address = header_address(headers, self.header)
            if address is not None:
                scope["client"] = (address, 0)  # as uvicorn's own proxy headers set it
            elif not quiet:
                self._warn("client_ip_header_missing_from_trusted_peer")
        elif self.header in headers and not quiet:
            self._warn("client_ip_header_from_untrusted_peer")
