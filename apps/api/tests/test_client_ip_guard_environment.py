"""The startup guard of CLIENT_IP_HEADER (#762), driven by the ENVIRONMENT, not by arguments.

The guard refuses an everyone-allowlist where the api is public. It must not depend on APP_ENV
alone: an absent APP_ENV selects `development`, and a Railway deployment would then skip it. These
tests set real environment variables (monkeypatch) and build `Settings` from them.
"""

import ipaddress

import pytest
from pydantic import ValidationError

from app.config import RAILWAY_MARKERS, Settings, running_on_railway

# Spelled out here, not read from the code: removing a marker from the code must fail a test.
DOCUMENTED_MARKERS = (
    "RAILWAY_ENVIRONMENT_NAME",
    "RAILWAY_ENVIRONMENT_ID",
    "RAILWAY_PROJECT_ID",
    "RAILWAY_SERVICE_ID",
    "RAILWAY_DEPLOYMENT_ID",
)
ALL = "*"
EDGE = "100.64.0.0/10"
REFUSED = "FORWARDED_ALLOW_IPS must list the proxy"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing of the developer's or CI's environment leaks in: only what a test sets."""
    for name in (
        "APP_ENV",
        "CLIENT_IP_HEADER",
        "FORWARDED_ALLOW_IPS",
        "JWT_SECRET",
        "ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY",
        *DOCUMENTED_MARKERS,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://test:test@localhost:5432/test")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")


def settings_from_env() -> Settings:
    return Settings(_env_file=None)  # the fields come from the environment


def set_header(monkeypatch: pytest.MonkeyPatch, allowed: str) -> None:
    monkeypatch.setenv("CLIENT_IP_HEADER", "x-real-ip")
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", allowed)


@pytest.mark.parametrize("marker", DOCUMENTED_MARKERS)
def test_an_absent_app_env_on_railway_with_an_everyone_allowlist_is_refused(
    monkeypatch: pytest.MonkeyPatch, marker: str
) -> None:
    """APP_ENV absent selects `development`: on a Railway process that is refused at once (#812,
    tests/test_app_env_on_railway.py), before the allowlist is looked at."""
    set_header(monkeypatch, ALL)
    monkeypatch.setenv(marker, "set-by-railway")

    with pytest.raises(ValidationError, match="APP_ENV must be set on a Railway deployment"):
        settings_from_env()


@pytest.mark.parametrize("marker", DOCUMENTED_MARKERS)
def test_an_explicit_development_on_railway_is_refused_too(
    monkeypatch: pytest.MonkeyPatch, marker: str
) -> None:
    set_header(monkeypatch, "0.0.0.0/0")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv(
        "ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY", "true"
    )  # isolates the allowlist guard
    monkeypatch.setenv(marker, "set-by-railway")

    with pytest.raises(ValidationError, match=REFUSED):
        settings_from_env()


@pytest.mark.parametrize("typo", ["prodution", "Production ", "prod", "stagin", "local", ""])
def test_a_misspelled_app_env_is_a_startup_error_not_development(
    monkeypatch: pytest.MonkeyPatch, typo: str
) -> None:
    """The field is a Literal: a typo never selects `development`."""
    set_header(monkeypatch, ALL)
    monkeypatch.setenv("APP_ENV", typo)

    with pytest.raises(ValidationError, match="app_env"):
        settings_from_env()


def test_development_without_railway_may_trust_everyone_locally(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_header(monkeypatch, ALL)
    monkeypatch.setenv("APP_ENV", "development")

    settings = settings_from_env()

    assert (settings.app_env, settings.forwarded_allow_ips) == ("development", ALL)


def test_an_absent_app_env_without_railway_is_the_local_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_header(monkeypatch, ALL)

    assert settings_from_env().app_env == "development"


@pytest.mark.parametrize("marker", DOCUMENTED_MARKERS)
def test_the_edge_range_is_accepted_on_railway(
    monkeypatch: pytest.MonkeyPatch, marker: str
) -> None:
    set_header(monkeypatch, EDGE)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv(
        "ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY", "true"
    )  # isolates the allowlist guard
    monkeypatch.setenv(marker, "set-by-railway")

    assert settings_from_env().forwarded_allow_ips == EDGE


@pytest.mark.parametrize("marker", DOCUMENTED_MARKERS)
def test_without_the_header_nothing_changes_on_railway(
    monkeypatch: pytest.MonkeyPatch, marker: str
) -> None:
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", ALL)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv(
        "ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY", "true"
    )  # isolates the allowlist guard
    monkeypatch.setenv(marker, "set-by-railway")

    assert settings_from_env().client_ip_header is None


@pytest.mark.parametrize("blank", ["", "   "])
def test_an_empty_railway_variable_is_not_railway(
    monkeypatch: pytest.MonkeyPatch, blank: str
) -> None:
    set_header(monkeypatch, ALL)
    for marker in DOCUMENTED_MARKERS:
        monkeypatch.setenv(marker, blank)

    assert not running_on_railway()
    assert settings_from_env().app_env == "development"


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_staging_and_production_stay_refused_without_any_railway_variable(
    monkeypatch: pytest.MonkeyPatch, app_env: str
) -> None:
    set_header(monkeypatch, ALL)
    monkeypatch.setenv("APP_ENV", app_env)

    with pytest.raises(ValidationError):
        settings_from_env()  # refused by this guard, or by the secrets a public env requires


def test_the_markers_are_exactly_the_documented_railway_system_variables() -> None:
    """docs.railway.com/reference/variables, "Railway-provided variables": these exist."""
    assert set(RAILWAY_MARKERS) == set(DOCUMENTED_MARKERS)


# --- #817: a union that covers a whole family is an everyone-allowlist, with or without a /0 ---


def _without_v4(
    network: ipaddress.IPv4Network, gone: ipaddress.IPv4Network
) -> list[ipaddress.IPv4Network]:
    return list(network.address_exclude(gone)) if gone.subnet_of(network) else [network]


def _without_v6(
    network: ipaddress.IPv6Network, gone: ipaddress.IPv6Network
) -> list[ipaddress.IPv6Network]:
    return list(network.address_exclude(gone)) if gone.subnet_of(network) else [network]


def all_but(whole: str, *left_out: str) -> str:
    """The networks of `whole` that remain after `left_out`, as a FORWARDED_ALLOW_IPS list."""
    remaining: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = [ipaddress.ip_network(whole)]
    for entry in left_out:
        gone = ipaddress.ip_network(entry)
        kept: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for network in remaining:
            if isinstance(network, ipaddress.IPv4Network) and isinstance(
                gone, ipaddress.IPv4Network
            ):
                kept.extend(_without_v4(network, gone))
            elif isinstance(network, ipaddress.IPv6Network) and isinstance(
                gone, ipaddress.IPv6Network
            ):
                kept.extend(_without_v6(network, gone))
            else:
                kept.append(network)
        remaining = kept
    return ",".join(str(network) for network in remaining)


COVERING_EVERYTHING = [
    "0.0.0.0/1,128.0.0.0/1",  # the two halves of IPv4
    "128.0.0.0/1, 0.0.0.0/1",  # in the other order, with a space
    "::/1,8000::/1",  # the two halves of IPv6
    "0.0.0.0/2,64.0.0.0/2,128.0.0.0/1",  # three networks, two sizes
    "0.0.0.0/2,64.0.0.0/2,128.0.0.0/2,192.0.0.0/2",  # four quarters
    "0.0.0.0/1,128.0.0.0/2,192.0.0.0/2",  # overlapping in size, adjacent
    "0.0.0.0/1,0.0.0.0/2,64.0.0.0/2,128.0.0.0/1",  # one inside another
    "100.64.0.0/10,0.0.0.0/1,128.0.0.0/1",  # the edge's range among them
    "::1,::/1,8000::/1",  # a host among them
    "0.0.0.0/1,::/0",  # one family whole, the other not
    "0.0.0.0/1,128.0.0.0/1,::1",  # IPv4 whole and an IPv6 host
    # #822: leaving out only space no peer connects from is still every peer that can exist.
    "0.0.0.0/1,128.0.0.0/2,192.0.0.0/3",  # IPv4 but 224.0.0.0/3 (multicast and reserved)
    all_but("0.0.0.0/0", "224.0.0.0/3"),
    all_but("::/0", "::ffff:0:0/96"),  # IPv6 but the IPv4-mapped range
    all_but("::/0", "ff00::/8"),  # IPv6 but multicast
    all_but("::/0", "::ffff:0:0/96", "ff00::/8"),  # IPv6 but both
    f"{all_but('::/0', '::ffff:0:0/96', 'ff00::/8')},0.0.0.0/1,128.0.0.0/1",
    # A zone id names a local interface: it is dropped, so zoned halves still cover (the safe
    # direction of an over-refusal, documented on `_trusts_every_peer`).
    "::%eth0/1,8000::%eth1/1",
]
# Large, but not a whole family: the operator's to judge (the edge's own range may be public).
NOT_A_WHOLE_FAMILY = [
    "0.0.0.0/1",
    "0.0.0.0/1,128.0.0.0/2",  # three quarters
    "0.0.0.0/1,128.0.0.0/2,192.0.0.0/4",  # misses 208.0.0.0/4 too: a routable range
    all_but("0.0.0.0/0", "224.0.0.0/3", "203.0.113.0/24"),  # a routable /24 left out
    all_but("::/0", "::ffff:0:0/96", "ff00::/8", "2001:db8::/32"),  # a routable /32 left out
    "::/1,8000::/2,c000::/3",  # a large part of IPv6, not the whole
    "::/1",
    "0.0.0.0/1,::/1",  # a half of each family is not a whole family
    EDGE,
    f"{EDGE},fd12:3456::/32",
]


@pytest.mark.parametrize("allowed", COVERING_EVERYTHING)
@pytest.mark.parametrize("marker", ["RAILWAY_ENVIRONMENT_NAME", "RAILWAY_SERVICE_ID"])
def test_a_union_that_covers_a_whole_family_is_refused_on_railway(
    monkeypatch: pytest.MonkeyPatch, marker: str, allowed: str
) -> None:
    """An explicit `development` on Railway: the guard collapses the networks first, whatever
    APP_ENV says (an absent APP_ENV on Railway is a startup error of its own, #812)."""
    set_header(monkeypatch, allowed)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv(
        "ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY", "true"
    )  # isolates the allowlist guard
    monkeypatch.setenv(marker, "set-by-railway")

    with pytest.raises(ValidationError, match=REFUSED):
        settings_from_env()


@pytest.mark.parametrize("allowed", COVERING_EVERYTHING)
@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_a_union_that_covers_a_whole_family_is_refused_in_staging_and_production(
    monkeypatch: pytest.MonkeyPatch, app_env: str, allowed: str
) -> None:
    set_header(monkeypatch, allowed)
    monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", app_env)

    with pytest.raises(ValidationError, match=REFUSED):
        settings_from_env()


@pytest.mark.parametrize("allowed", NOT_A_WHOLE_FAMILY)
def test_a_list_that_covers_less_than_a_whole_family_is_accepted_on_railway(
    monkeypatch: pytest.MonkeyPatch, allowed: str
) -> None:
    set_header(monkeypatch, allowed)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv(
        "ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY", "true"
    )  # isolates the allowlist guard
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "production")

    assert settings_from_env().forwarded_allow_ips == allowed


@pytest.mark.parametrize("allowed", COVERING_EVERYTHING)
def test_a_covering_union_stays_allowed_locally(
    monkeypatch: pytest.MonkeyPatch, allowed: str
) -> None:
    """No Railway variable, development or test: a developer may trust every local peer."""
    set_header(monkeypatch, allowed)
    monkeypatch.setenv("APP_ENV", "development")

    assert settings_from_env().forwarded_allow_ips == allowed
