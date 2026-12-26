"""The legal documents' acceptances (#97): GET /v1/me/terms, POST /v1/me/terms-acceptance and
UserOut.terms_required. The versions come from the settings; the texts are the apps'."""

import re
import uuid
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import (
    PRIVACY_VERSION_IN_FORCE,
    PRO_AGREEMENT_VERSION_IN_FORCE,
    TERMS_VERSION_IN_FORCE,
    TERMS_VERSION_PATTERN,
    Settings,
    get_app_settings,
)
from app.integrations.sms_verify import get_phone_verifier
from app.modules.terms.models import TermsAcceptance
from app.modules.users.models import User
from app.modules.users.types import UserRole
from tests.conftest import make_settings
from tests.job_world import headers_for
from tests.test_phone_verify_api import CODE as SMS_CODE
from tests.test_phone_verify_api import PHONE, FakeVerifier

TERMS, PRIVACY, PRO_AGREEMENT = "2026-11-20", "privacy-2026.1", "pro_v1"
PASSWORD = "correct horse battery"
VERSION_ENV = ("TERMS_VERSION", "PRIVACY_VERSION", "PRO_AGREEMENT_VERSION")
# For `settings`, indirect: the versions the code publishes, with none of the three variables.
PUBLISHED = "published"


@pytest.fixture
def no_version_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in VERSION_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def settings(request: pytest.FixtureRequest) -> Settings:
    """The fixture versions. PUBLISHED gives the constants instead, in settings made here, once
    the three variables are cleared: when the module is collected the environment may hold them
    (a release pins them, docs/railway.md), and settings made then would keep the pins."""
    if getattr(request, "param", None) == PUBLISHED:
        request.getfixturevalue("no_version_env")
        return make_settings()
    return make_settings(
        terms_version=TERMS, privacy_version=PRIVACY, pro_agreement_version=PRO_AGREEMENT
    )


async def sign_up(client: httpx.AsyncClient, role: str = "customer") -> dict[str, Any]:
    response = await client.post(
        "/v1/auth/register",
        json={
            "email": f"{role}-{uuid.uuid4().hex[:10]}@example.com",
            "password": PASSWORD,
            "role": role,
        },
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def bearer(session: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {session['access_token']}"}


async def accept(
    client: httpx.AsyncClient, session: dict[str, Any], kind: str, version: str, **extra: Any
) -> httpx.Response:
    return await client.post(
        "/v1/me/terms-acceptance",
        json={"kind": kind, "version": version, **extra},
        headers=bearer(session),
    )


async def test_a_new_customer_must_accept_terms_and_privacy(db_client: httpx.AsyncClient) -> None:
    registered = await sign_up(db_client)

    terms = await db_client.get("/v1/me/terms", headers=bearer(registered))

    assert registered["user"]["terms_required"] is True
    assert terms.status_code == 200
    assert terms.json() == {
        "terms_required": True,
        "documents": [
            {"kind": "terms", "version": TERMS, "accepted": False, "accepted_at": None},
            {"kind": "privacy", "version": PRIVACY, "accepted": False, "accepted_at": None},
        ],
    }


async def test_accepting_every_document_lifts_the_requirement_everywhere(
    db_client: httpx.AsyncClient,
) -> None:
    registered = await sign_up(db_client, "pro")
    for kind, version in (("terms", TERMS), ("privacy", PRIVACY)):
        assert (await accept(db_client, registered, kind, version)).status_code == 200
    # A pro also accepts the pro agreement.
    assert (await db_client.get("/v1/auth/me", headers=bearer(registered))).json()[
        "terms_required"
    ] is True

    accepted = await accept(db_client, registered, "pro_agreement", PRO_AGREEMENT)
    me = await db_client.get("/v1/auth/me", headers=bearer(registered))
    login = await db_client.post(
        "/v1/auth/login", json={"email": registered["user"]["email"], "password": PASSWORD}
    )
    terms = await db_client.get("/v1/me/terms", headers=bearer(registered))

    assert accepted.json()["accepted"] is True
    assert me.json()["terms_required"] is False
    assert login.json()["user"]["terms_required"] is False
    assert terms.json()["terms_required"] is False
    assert [d["kind"] for d in terms.json()["documents"]] == ["terms", "privacy", "pro_agreement"]


async def test_accepting_again_answers_the_same_with_the_first_time(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    registered = await sign_up(db_client)

    first = await accept(db_client, registered, "terms", TERMS)
    again = await accept(db_client, registered, "terms", TERMS)

    assert first.status_code == again.status_code == 200
    assert first.json() == again.json()
    rows = await db_session.scalar(
        select(func.count())
        .select_from(TermsAcceptance)
        .where(TermsAcceptance.user_id == uuid.UUID(registered["user"]["id"]))
    )
    assert rows == 1


@pytest.mark.parametrize(
    ("kind", "version"),
    [("terms", "2026-01-01"), ("privacy", TERMS), ("pro_agreement", PRO_AGREEMENT)],
    ids=["an_older_version", "another_kinds_version", "a_kind_the_role_does_not_accept"],
)
async def test_anything_but_a_document_in_force_is_refused(
    db_client: httpx.AsyncClient, db_session: AsyncSession, kind: str, version: str
) -> None:
    registered = await sign_up(db_client)  # a customer: no pro agreement

    response = await accept(db_client, registered, kind, version)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "terms_not_current"
    assert await db_session.scalar(select(func.count()).select_from(TermsAcceptance).where(
        TermsAcceptance.user_id == uuid.UUID(registered["user"]["id"])
    )) == 0  # fmt: skip


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "cookies", "version": TERMS},
        {"kind": "terms", "version": "has spaces"},
        {"kind": "terms", "version": "-leading-dash"},
        {"kind": "terms", "version": "x" * 65},
        {"kind": "terms"},
        {"kind": "terms", "version": TERMS, "text": "I agree"},
    ],
    ids=["unknown_kind", "spaces", "leading_dash", "too_long", "no_version", "extra_field"],
)
async def test_a_body_that_is_not_an_acceptance_is_refused(
    db_client: httpx.AsyncClient, body: dict[str, str]
) -> None:
    registered = await sign_up(db_client)

    response = await db_client.post(
        "/v1/me/terms-acceptance", json=body, headers=bearer(registered)
    )

    assert response.status_code == 422


async def test_the_routes_need_a_signed_in_caller(db_client: httpx.AsyncClient) -> None:
    assert (await db_client.get("/v1/me/terms")).status_code == 401
    assert (
        await db_client.post("/v1/me/terms-acceptance", json={"kind": "terms", "version": TERMS})
    ).status_code == 401


@pytest.mark.parametrize(
    "settings",
    [make_settings(terms_version=None, privacy_version=None, pro_agreement_version=None)],
)
async def test_with_no_version_published_nothing_is_required(
    db_client: httpx.AsyncClient,
) -> None:
    registered = await sign_up(db_client, "pro")

    terms = await db_client.get("/v1/me/terms", headers=bearer(registered))
    refused = await accept(db_client, registered, "terms", TERMS)

    assert registered["user"]["terms_required"] is False
    assert terms.json() == {"terms_required": False, "documents": []}
    assert refused.status_code == 409


# The ids in force before the constants' (#967): what a release pins the API to until the site
# shows the new texts. Never the constants: a variable that is not read would pass for one.
PINS = {
    "TERMS_VERSION": "terms-v2",
    "PRIVACY_VERSION": "privacy-v2",
    "PRO_AGREEMENT_VERSION": "pro-agreement-v2",
}


def versions(settings: Settings) -> dict[str, str | None]:
    """The three versions in force, each under the name of its variable."""
    return {
        "TERMS_VERSION": settings.terms_version,
        "PRIVACY_VERSION": settings.privacy_version,
        "PRO_AGREEMENT_VERSION": settings.pro_agreement_version,
    }


def test_terms_versions_default_to_the_published_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in VERSION_ENV:
        monkeypatch.delenv(name, raising=False)

    settings = make_settings()

    assert settings.terms_version == TERMS_VERSION_IN_FORCE == "terms-v3"
    assert settings.privacy_version == PRIVACY_VERSION_IN_FORCE == "privacy-v3"
    assert settings.pro_agreement_version == PRO_AGREEMENT_VERSION_IN_FORCE == "pro-agreement-v3"
    for version in (
        settings.terms_version,
        settings.privacy_version,
        settings.pro_agreement_version,
    ):
        assert re.fullmatch(TERMS_VERSION_PATTERN, version)


@pytest.mark.parametrize("settings", [PUBLISHED], indirect=True)
async def test_me_terms_lists_documents_without_env(db_client: httpx.AsyncClient) -> None:
    customer = await sign_up(db_client)
    pro = await sign_up(db_client, "pro")

    customer_terms = await db_client.get("/v1/me/terms", headers=bearer(customer))
    pro_terms = await db_client.get("/v1/me/terms", headers=bearer(pro))

    assert customer["user"]["terms_required"] is True
    assert pro["user"]["terms_required"] is True
    assert customer_terms.json() == {
        "terms_required": True,
        "documents": [
            {"kind": "terms", "version": "terms-v3", "accepted": False, "accepted_at": None},
            {"kind": "privacy", "version": "privacy-v3", "accepted": False, "accepted_at": None},
        ],
    }
    assert [(d["kind"], d["version"]) for d in pro_terms.json()["documents"]] == [
        ("terms", "terms-v3"),
        ("privacy", "privacy-v3"),
        ("pro_agreement", "pro-agreement-v3"),
    ]


@pytest.mark.usefixtures("no_version_env")
def test_env_still_overrides_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each of the three variables replaces its own constant, and no other: the emergency
    override, and a release's pins (docs/railway.md, Deploys)."""
    published = versions(make_settings())
    assert published == {
        "TERMS_VERSION": TERMS_VERSION_IN_FORCE,
        "PRIVACY_VERSION": PRIVACY_VERSION_IN_FORCE,
        "PRO_AGREEMENT_VERSION": PRO_AGREEMENT_VERSION_IN_FORCE,
    }
    assert not set(PINS.values()) & set(published.values())

    for name, pin in PINS.items():
        monkeypatch.setenv(name, pin)
        assert versions(make_settings()) == {**published, name: pin}
        monkeypatch.delenv(name)

    for name, pin in PINS.items():
        monkeypatch.setenv(name, pin)
    assert versions(make_settings()) == PINS


def test_a_version_setting_must_be_an_id() -> None:
    with pytest.raises(ValueError, match="terms_version"):
        make_settings(terms_version="not an id")


# #590 round 1: each rule of the requirement, one test each.


async def test_another_accounts_acceptance_never_counts_for_the_caller(
    db_client: httpx.AsyncClient,
) -> None:
    other, caller = await sign_up(db_client), await sign_up(db_client)
    for kind, version in (("terms", TERMS), ("privacy", PRIVACY)):
        assert (await accept(db_client, other, kind, version)).status_code == 200

    me = await db_client.get("/v1/auth/me", headers=bearer(caller))
    terms = await db_client.get("/v1/me/terms", headers=bearer(caller))

    assert me.json()["terms_required"] is True
    assert [d["accepted"] for d in terms.json()["documents"]] == [False, False]


async def test_a_new_version_asks_the_account_again(
    db_client: httpx.AsyncClient, app: FastAPI
) -> None:
    registered = await sign_up(db_client)
    for kind, version in (("terms", TERMS), ("privacy", PRIVACY)):
        assert (await accept(db_client, registered, kind, version)).status_code == 200
    assert (await db_client.get("/v1/auth/me", headers=bearer(registered))).json()[
        "terms_required"
    ] is False
    # Cesar publishes new terms; the privacy policy stays.
    app.dependency_overrides[get_app_settings] = lambda: make_settings(
        terms_version="2027-01-01", privacy_version=PRIVACY, pro_agreement_version=PRO_AGREEMENT
    )

    me = await db_client.get("/v1/auth/me", headers=bearer(registered))
    terms = await db_client.get("/v1/me/terms", headers=bearer(registered))

    assert me.json()["terms_required"] is True
    assert [(d["kind"], d["version"], d["accepted"]) for d in terms.json()["documents"]] == [
        ("terms", "2027-01-01", False),
        ("privacy", PRIVACY, True),
    ]


async def test_staff_have_nothing_to_accept(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    agent = User(email=f"agent-{uuid.uuid4().hex[:10]}@example.com", password_hash="x")
    agent.role = UserRole.AGENT
    db_session.add(agent)
    await db_session.flush()
    headers = headers_for(agent.id, UserRole.AGENT)

    me = await db_client.get("/v1/auth/me", headers=headers)
    terms = await db_client.get("/v1/me/terms", headers=headers)

    assert me.status_code == 200, me.text
    assert me.json()["terms_required"] is False
    assert terms.json() == {"terms_required": False, "documents": []}


async def test_a_profile_edit_and_a_phone_check_say_what_is_still_required(
    db_client: httpx.AsyncClient, app: FastAPI
) -> None:
    registered = await sign_up(db_client)
    app.dependency_overrides[get_phone_verifier] = lambda: FakeVerifier()

    edited = await db_client.patch("/v1/auth/me", json={"locale": "es"}, headers=bearer(registered))
    verified = await db_client.post(
        "/v1/auth/phone/verify", json={"phone": PHONE, "code": SMS_CODE}, headers=bearer(registered)
    )

    assert edited.status_code == verified.status_code == 200, (edited.text, verified.text)
    assert edited.json()["terms_required"] is True
    assert verified.json()["terms_required"] is True
