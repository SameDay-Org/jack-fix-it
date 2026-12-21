"""The key a per-IP limit counts a caller by (#817): an IPv4 address is its own key, an IPv6
address is its /64, so a client holding a /64 cannot take a new bucket per address."""

import ipaddress

import pytest
from starlette.requests import Request

from app.rate_limit import bucket_ip, client_ip
from app.web_service import VISITOR_IP_HEADER, visitor_ip


def request_from(host: str | None, *headers: tuple[str, str]) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers],
            "client": None if host is None else (host, 1),
        }
    )


@pytest.mark.parametrize(
    ("address", "key"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),  # IPv4 on the dual-stack socket: its IPv4 bucket
        ("2001:db8:1:2::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),  # same /64, same key
        ("2001:0DB8:0001:0002:0000:0000:0000:0001", "2001:db8:1:2::/64"),  # any spelling
        ("2001:db8:1:3::1", "2001:db8:1:3::/64"),  # the next /64 is another bucket
        ("fe80::1%eth0", "fe80::/64"),  # the zone id is dropped
        ("::1", "::/64"),
    ],
)
def test_bucket_key(address: str, key: str) -> None:
    assert bucket_ip(address) == key


# #822: every IPv6 address is bucketed by its /64, global or not. Railway's private network
# (fd12::/16), link-local, loopback and documentation addresses reach the same limits.
NON_GLOBAL_V6 = [
    ("fd12:3456:789a:1::5", "fd12:3456:789a:1::/64"),  # unique-local (Railway's private network)
    ("fe80::1234:5678:9abc:def0", "fe80::/64"),  # link-local
    ("::1", "::/64"),  # loopback
    ("::", "::/64"),  # unspecified
    ("2001:db8:1:2::7", "2001:db8:1:2::/64"),  # documentation
    ("ff02::1", "ff02::/64"),  # multicast
]
GLOBAL_V6 = [
    ("2606:4700:4700::1111", "2606:4700:4700::/64"),
    ("2a00:1450:4001:81b::200e", "2a00:1450:4001:81b::/64"),
]


@pytest.mark.parametrize(("address", "key"), NON_GLOBAL_V6 + GLOBAL_V6)
def test_every_ipv6_address_is_bucketed_by_its_64_global_or_not(address: str, key: str) -> None:
    assert bucket_ip(address) == key
    # Another address of the same /64 is the same bucket, wherever the /64 is.
    other = ipaddress.IPv6Address(int(ipaddress.ip_network(key).network_address) + 0xCAFE)
    assert bucket_ip(str(other)) == key


@pytest.mark.parametrize(("address", "key"), NON_GLOBAL_V6 + GLOBAL_V6)
def test_every_entry_point_buckets_an_ipv6_address_by_its_64(address: str, key: str) -> None:
    assert client_ip(request_from(address)) == key
    assert visitor_ip(request_from("10.0.0.1", (VISITOR_IP_HEADER, address))) == key


@pytest.mark.parametrize("value", ["", "unknown", "203.0.113.7%eth0", "2001:db8::1/64", "1.2.3"])
def test_a_value_that_is_not_an_address_has_no_key(value: str) -> None:
    assert bucket_ip(value) is None


def test_one_64_is_one_bucket_across_many_addresses() -> None:
    keys = {bucket_ip(f"2001:db8:aaaa:bbbb:{n:x}:{n * 7:x}::{n:x}") for n in range(1, 2_000)}

    assert keys == {"2001:db8:aaaa:bbbb::/64"}


@pytest.mark.parametrize(
    ("host", "key"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2::9", "2001:db8:1:2::/64"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("not-an-address", "not-an-address"),  # kept as given, as before
    ],
)
def test_the_callers_own_address_is_counted_by_its_key(host: str, key: str) -> None:
    assert client_ip(request_from(host)) == key


def test_a_request_without_a_client_is_unknown() -> None:
    assert client_ip(request_from(None)) == "unknown"


@pytest.mark.parametrize(
    ("value", "key"),
    [
        ("198.51.100.4", "198.51.100.4"),
        ("2001:db8:7:8::5", "2001:db8:7:8::/64"),
        (" 2001:db8:7:8:1::5 ", "2001:db8:7:8::/64"),
    ],
)
def test_the_web_services_forwarded_visitor_is_counted_by_its_key(value: str, key: str) -> None:
    assert visitor_ip(request_from("10.0.0.1", (VISITOR_IP_HEADER, value))) == key


def test_a_forwarded_visitor_that_is_not_an_address_is_none() -> None:
    assert visitor_ip(request_from("10.0.0.1", (VISITOR_IP_HEADER, "nope"))) is None
