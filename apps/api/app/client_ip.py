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

The trust boundary, said plainly: any caller that connects from an address in
FORWARDED_ALLOW_IPS can name its own client address in the header. That is the proxy's job
(it overwrites the header); a service that reaches the API directly over the private network
(railway.internal) connects from outside that range and is therefore ignored. Keep
FORWARDED_ALLOW_IPS to the edge's range, never `*` on a public deployment.
"""

import ipaddress
from collections.abc import Sequence

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.rate_limit import normalized_ip

IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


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
    """Puts the edge header's address in `scope["client"]` for trusted peers (see the module)."""

    def __init__(self, app: ASGIApp, *, header: str, forwarded_allow_ips: str) -> None:
        self.app = app
        self.header = header.lower()
        self.peers = TrustedPeers(forwarded_allow_ips)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            if client is not None and self.peers.trusts(client[0]):
                address = header_address(Headers(scope=scope), self.header)
                if address is not None:
                    scope["client"] = (address, 0)  # as uvicorn's own proxy headers set it
        await self.app(scope, receive, send)
