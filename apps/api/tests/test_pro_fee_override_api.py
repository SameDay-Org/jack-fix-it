"""Staff set, change or clear a pro's fee override (#716, fee override part 2):
POST /v1/admin/pros/{pro_id}/fee-override. What a quote and a payment do with the override is
in test_quote_notes_payout.py and test_payments_api.py."""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.middleware import NoStoreRoute
from app.modules.audit.repository import AuditRepository
from app.modules.audit.service import AuditService
from app.modules.audit.types import ActorNotStaffError
from app.modules.pros.errors import FeeOverrideNotAllowedError
from app.modules.pros.fee_override import (
    ADMIN_FEE_OVERRIDE,
    AGENT_FEE_OVERRIDE,
    FEE_OVERRIDE_MAX_BPS,
    FEE_OVERRIDE_MIN_BPS,
    FeeOverrideLimits,
    limits_for,
    may_change,
)
from app.modules.pros.fee_override_service import ProFeeOverrideService
from app.modules.pros.models import ProProfile
from app.modules.pros.repository import ProProfileRepository
from app.modules.pros.schemas import ProFeeOverrideIn
from app.modules.staff.types import Permission
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import UserRole
from app.observability import JsonFormatter
from tests.audit_helpers import AuditRow, audit_rows
from tests.conftest import Committed, backend_pid, wait_until_blocked
from tests.job_world import JobWorld, Party, Pro, build_world, headers_for
from tests.staff_helpers import grant, revoke_all
from tests.test_pro_review_api import delete_pro, make_pro

STAFF: Final = "/v1/admin/pros"
ACTION: Final = "pro_profile.set_fee_override"
REASON: Final = "Launch partner rate zqxj-fee-716."
# A reason in which staff pasted contacts: only its masked text is kept (app.redaction).
LEAKY_REASON: Final = (
    "Partner rate. Email partner716@example.invalid or call +1 305 555 0146 to confirm"
)
MASKED_REASON: Final = "Partner rate. Email ••• or call ••• to confirm"
REASON_CONTACTS: Final = ("partner716@example", "555 0146", "5550146")
FORBIDDEN = {"error": {"code": "forbidden", "message": "You do not have access to this resource."}}
NOT_ALLOWED = {
    "error": {
        "code": "fee_override_not_allowed",
        "message": "Your role cannot make this change to the platform fee.",
    }
}
OWN_PROFILE = {
    "error": {
        "code": "own_pro_profile_not_allowed",
        "message": "This is your own pro profile: someone else on the team has to do this.",
    }
}
VALIDATION_ERROR = {"error": {"code": "validation_error", "message": "The request is invalid."}}
PRO_NOT_FOUND = {"error": {"code": "pro_not_found", "message": "Pro not found."}}
PRO_DELETED = {
    "error": {
        "code": "pro_deleted",
        "message": "This pro deleted their account: their platform fee cannot be changed.",
    }
}


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    world = await build_world(db_session)
    # A refusal rolls the request's transaction back: it must not take the fixtures with it.
    await db_session.commit()
    return world


async def a_pro(session: AsyncSession) -> Pro:
    pro = await make_pro(session)
    await session.commit()
    return pro


def path(pro_id: object) -> str:
    return f"{STAFF}/{pro_id}/fee-override"


async def post(
    client: httpx.AsyncClient, who: Party, pro: Pro, bps: object, reason: object = REASON
) -> httpx.Response:
    return await client.post(
        path(pro.profile_id),
        json={"fee_override_bps": bps, "reason": reason},
        headers=who.headers,
    )


async def stored(session: AsyncSession, pro: Pro) -> int | None:
    """The override as the column holds it, never the session's copy of the profile. The
    row must be there: a missing profile is not "no override"."""
    statement = select(ProProfile.fee_override_bps).where(ProProfile.id == pro.profile_id)
    return (await session.execute(statement)).scalar_one()


async def put(session: AsyncSession, pro: Pro, bps: int | None) -> None:
    """An override already there: what an earlier change left, or SQL outside the policy."""
    await session.execute(
        update(ProProfile)
        .where(ProProfile.id == pro.profile_id)
        .values(fee_override_bps=bps)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


def unordered(rows: list[AuditRow]) -> list[AuditRow]:
    """For comparing several rows: those of one test share the test transaction's clock, so
    their order says nothing. Each row's old and new value still chain the changes."""
    return sorted(rows, key=repr)


def row(actor: Party, pro: Pro, old: int | None, new: int | None, reason: str = REASON) -> AuditRow:
    return AuditRow(
        actor_user_id=actor.id,
        action=ACTION,
        entity_type="pro_profile",
        entity_id=pro.profile_id,
        before={"fee_override_bps": old},
        after={"fee_override_bps": new},
        reason=reason,
    )


# --- The policy (pros/fee_override.py) -------------------------------------------------------


def test_the_ranges_are_the_ones_decided() -> None:
    """Pinned on purpose: a wider range is a legal and a money decision (the module's doc),
    so changing a constant must also change this test."""
    assert FeeOverrideLimits(min_bps=500, max_bps=1500, changes_any=False) == AGENT_FEE_OVERRIDE
    assert FeeOverrideLimits(min_bps=0, max_bps=2500, changes_any=True) == ADMIN_FEE_OVERRIDE
    assert (FEE_OVERRIDE_MIN_BPS, FEE_OVERRIDE_MAX_BPS) == (0, 2500)
    assert limits_for(UserRole.AGENT) is AGENT_FEE_OVERRIDE
    assert limits_for(UserRole.ADMIN) is ADMIN_FEE_OVERRIDE
    assert limits_for(UserRole.PRO) is limits_for(UserRole.CUSTOMER) is None


@pytest.mark.parametrize(
    ("role", "current", "new", "allowed"),
    [
        (UserRole.AGENT, None, 500, True),
        (UserRole.AGENT, None, 1500, True),
        (UserRole.AGENT, 500, 1500, True),
        (UserRole.AGENT, 1500, None, True),
        (UserRole.AGENT, None, None, True),
        (UserRole.AGENT, None, 499, False),
        (UserRole.AGENT, None, 1501, False),
        (UserRole.AGENT, 499, 1000, False),
        (UserRole.AGENT, 1501, 1000, False),
        (UserRole.AGENT, 0, None, False),
        (UserRole.AGENT, 2000, 2000, False),
        (UserRole.ADMIN, None, 0, True),
        (UserRole.ADMIN, None, 2500, True),
        (UserRole.ADMIN, 10_000, None, True),
        (UserRole.ADMIN, 10_000, 2500, True),
        (UserRole.ADMIN, None, -1, False),
        (UserRole.ADMIN, None, 2501, False),
        (UserRole.ADMIN, 1000, 10_000, False),
        (UserRole.PRO, None, 1000, False),
        (UserRole.CUSTOMER, 1000, None, False),
    ],
)
def test_what_each_role_may_change(
    role: UserRole, current: int | None, new: int | None, allowed: bool
) -> None:
    assert may_change(role, current, new) is allowed


# --- Who may call ----------------------------------------------------------------------------


async def test_no_token_is_401(db_client: httpx.AsyncClient) -> None:
    response = await db_client.post(
        path(uuid.uuid4()), json={"fee_override_bps": 1000, "reason": REASON}
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("who", ["customer", "pro", "the_pro_themselves"])
async def test_the_apps_users_are_refused_even_the_pro_themselves(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, who: str
) -> None:
    pro = await a_pro(db_session)
    await put(db_session, pro, 1500)
    caller: Party = pro if who == "the_pro_themselves" else getattr(world, who)

    responses = [
        await post(db_client, caller, pro, 0),
        await post(db_client, caller, pro, None),
        # The role is refused before the pro is looked up: no 404 says which ids exist.
        await db_client.post(
            path(uuid.uuid4()),
            json={"fee_override_bps": 1000, "reason": REASON},
            headers=caller.headers,
        ),
    ]

    assert [(r.status_code, r.json()) for r in responses] == [(403, FORBIDDEN)] * 3
    assert all(r.headers["cache-control"] == "no-store" for r in responses)
    assert await stored(db_session, pro) == 1500
    assert await audit_rows(db_session) == []


def test_the_route_is_a_no_store_staff_route_and_says_what_it_refuses(app: FastAPI) -> None:
    key = ("POST", "/v1/admin/pros/{pro_id}/fee-override")
    served = {
        (method, context.path): isinstance(context.original_route, NoStoreRoute)
        for context in iter_route_contexts(app.routes)
        if isinstance(context.original_route, APIRoute)
        for method in context.methods or ()
    }
    schema = app.openapi()
    operation = schema["paths"][key[1]]["post"]
    body = schema["components"]["schemas"]["ProFeeOverrideIn"]

    assert served[key] is True
    assert {"200", "401", "403", "404", "409", "422"} <= set(operation["responses"])
    assert "fee_override_not_allowed" in operation["responses"]["403"]["description"]
    assert "pro_deleted" in operation["responses"]["409"]["description"]
    # Both always sent: a body without the rate never clears one.
    assert (sorted(body["required"]), body["additionalProperties"]) == (
        ["fee_override_bps", "reason"],
        False,
    )
    assert set(schema["components"]["schemas"]["ProFeeOverrideOut"]["properties"]) == {
        "pro_id",
        "fee_override_bps",
    }


# --- What each role sets -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("staff", "bps", "allowed"),
    [
        ("agent", 500, True),
        ("agent", 1000, True),
        ("agent", 1500, True),
        ("agent", 490, False),
        ("agent", 1510, False),
        ("agent", 0, False),
        ("agent", 2500, False),
        ("admin", 0, True),
        ("admin", 490, True),
        ("admin", 1510, True),
        ("admin", 2500, True),
    ],
)
async def test_each_role_sets_only_its_own_range(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    staff: str,
    bps: int,
    allowed: bool,
) -> None:
    actor: Party = getattr(world, staff)
    pro = await a_pro(db_session)

    response = await post(db_client, actor, pro, bps)

    assert response.headers["cache-control"] == "no-store"
    if allowed:
        assert (response.status_code, response.json()) == (
            200,
            {"pro_id": str(pro.profile_id), "fee_override_bps": bps},
        )
        assert await stored(db_session, pro) == bps
        assert await audit_rows(db_session) == [row(actor, pro, None, bps)]
    else:
        assert (response.status_code, response.json()) == (403, NOT_ALLOWED)
        assert await stored(db_session, pro) is None
        assert await audit_rows(db_session) == []


@pytest.mark.parametrize("current", [0, 490, 1510, 2000, 2500])
@pytest.mark.parametrize("new", [1000, None, "the_same"])
async def test_an_agent_never_touches_an_override_outside_their_range(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    current: int,
    new: int | str | None,
) -> None:
    """One outside 500..1500 is an admin's: the agent neither replaces it, clears it, nor gets
    a 200 for repeating it. The admin does all three."""
    pro = await a_pro(db_session)
    await put(db_session, pro, current)
    value = current if new == "the_same" else new

    refused = await post(db_client, world.agent, pro, value)

    assert (refused.status_code, refused.json()) == (403, NOT_ALLOWED)
    assert await stored(db_session, pro) == current
    assert await audit_rows(db_session) == []

    by_admin = await post(db_client, world.admin, pro, value)

    assert by_admin.status_code == 200, by_admin.text
    assert await stored(db_session, pro) == value
    changed = [] if value == current else [row(world.admin, pro, current, value)]
    assert await audit_rows(db_session) == changed


@pytest.mark.parametrize("current", [500, 1200, 1500])
@pytest.mark.parametrize("new", [1000, None])
async def test_an_agent_changes_or_clears_an_override_in_their_range_whoever_set_it(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    current: int,
    new: int | None,
) -> None:
    pro = await a_pro(db_session)
    assert (await post(db_client, world.admin, pro, current)).status_code == 200

    response = await post(db_client, world.agent, pro, new)

    assert (response.status_code, response.json()["fee_override_bps"]) == (200, new)
    assert await stored(db_session, pro) == new
    assert unordered(await audit_rows(db_session)) == unordered(
        [row(world.admin, pro, None, current), row(world.agent, pro, current, new)]
    )


@pytest.mark.parametrize("new", [None, 2500, 0])
async def test_an_admin_replaces_or_clears_a_value_outside_the_policy(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, new: int | None
) -> None:
    """The column takes 0..10000; only this route's policy stops at 2500. A value SQL left
    above it is the admin's to bring back."""
    pro = await a_pro(db_session)
    await put(db_session, pro, 10_000)

    response = await post(db_client, world.admin, pro, new)

    assert (response.status_code, response.json()["fee_override_bps"]) == (200, new)
    assert await stored(db_session, pro) == new
    assert await audit_rows(db_session) == [row(world.admin, pro, 10_000, new)]


@pytest.mark.parametrize("bps", [2510, 5000, 10_000])
async def test_the_service_refuses_a_rate_above_the_maximum_whatever_the_body_let_through(
    db_session: AsyncSession, world: JobWorld, bps: int
) -> None:
    """The 2500 maximum is the service's own rule, not only the body's (#837 Vault N3): at
    10000 a payout is 0. A body built without validation stands for a schema that lost it."""
    pro = await a_pro(db_session)
    admin = await UserService(db_session).get_by_id(world.admin.id)
    assert admin is not None
    unchecked = ProFeeOverrideIn.model_construct(fee_override_bps=bps, reason=REASON)

    with pytest.raises(FeeOverrideNotAllowedError):
        await ProFeeOverrideService(db_session).set(admin, pro.profile_id, unchecked)

    assert await stored(db_session, pro) is None
    assert await audit_rows(db_session) == []


# --- Their own pro profile (#724) --------------------------------------------------------------


async def pro_on_the_team(session: AsyncSession, role: UserRole) -> Pro:
    """A pro made staff since: scripts/create_staff_user.py --promote leaves the account its pro
    profile. An agent here holds edit_pro_fee and nothing else."""
    pro = await make_pro(session)
    await session.execute(
        update(User)
        .where(User.id == pro.id)
        .values(role=role)
        .execution_options(synchronize_session=False)
    )
    if role is UserRole.AGENT:
        await grant(session, pro.id, permissions=[Permission.EDIT_PRO_FEE])
    await session.commit()
    return replace(pro, headers=headers_for(pro.id, role))


@pytest.mark.parametrize(
    "value",
    [1000, None, 1200, 2000],
    ids=["another", "clear", "the_same_again", "above_an_agents_range"],
)
@pytest.mark.parametrize("role", [UserRole.AGENT, UserRole.ADMIN])
async def test_nobody_changes_the_fee_of_their_own_pro_profile(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    role: UserRole,
    value: int | None,
) -> None:
    """Whatever the value and whatever the role: nothing is written, the audit log included."""
    own = await pro_on_the_team(db_session, role)
    await put(db_session, own, 1200)

    with caplog.at_level(logging.INFO):
        response = await post(db_client, own, own, value)

    assert (response.status_code, response.json()) == (403, OWN_PROFILE)
    assert await stored(db_session, own) == 1200
    assert await audit_rows(db_session) == []
    [line] = [r for r in caplog.records if r.getMessage() == "pro_fee_override_refused"]
    assert {key: line.__dict__[key] for key in ("pro_id", "staff_id", "why")} == {
        "pro_id": str(own.profile_id),
        "staff_id": str(own.id),
        "why": "own_profile",
    }


async def test_an_agent_with_a_pro_profile_still_changes_another_pros_fee(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """From 5% to 15% and no further, with edit_pro_fee alone."""
    agent, other = await pro_on_the_team(db_session, UserRole.AGENT), await a_pro(db_session)

    responses = [
        await post(db_client, agent, other, value) for value in (500, 1500, 490, 1510, None)
    ]

    assert [response.status_code for response in responses] == [200, 200, 403, 403, 200]
    assert [response.json() for response in responses[2:4]] == [NOT_ALLOWED] * 2
    assert await stored(db_session, other) is None
    assert unordered(await audit_rows(db_session)) == unordered(
        [
            row(agent, other, None, 500),
            row(agent, other, 500, 1500),
            row(agent, other, 1500, None),
        ]
    )


async def test_staff_members_with_a_pro_profile_change_each_others_fee(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """The refusal is for the owner alone: someone else on the team sets the rate."""
    agent = await pro_on_the_team(db_session, UserRole.AGENT)
    admin = await pro_on_the_team(db_session, UserRole.ADMIN)

    responses = [
        await post(db_client, agent, admin, 1000),
        await post(db_client, admin, agent, 1200),
    ]

    assert [response.status_code for response in responses] == [200, 200]
    assert (await stored(db_session, admin), await stored(db_session, agent)) == (1000, 1200)
    assert unordered(await audit_rows(db_session)) == unordered(
        [row(agent, admin, None, 1000), row(admin, agent, None, 1200)]
    )


# --- The body ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"reason": REASON},  # no rate is not "clear"
        {"fee_override_bps": 1000},
        {"fee_override_bps": 1000, "reason": None},
        {"fee_override_bps": 1000, "reason": 716},
        {"fee_override_bps": "1000", "reason": REASON},
        {"fee_override_bps": 1000.0, "reason": REASON},
        {"fee_override_bps": 1000.5, "reason": REASON},
        {"fee_override_bps": True, "reason": REASON},
        {"fee_override_bps": [1000], "reason": REASON},
        {"fee_override_bps": -10, "reason": REASON},
        {"fee_override_bps": 2510, "reason": REASON},
        {"fee_override_bps": 10_000, "reason": REASON},
        {"fee_override_bps": 1005, "reason": REASON},
        {"fee_override_bps": 1000, "reason": REASON, "take_rate_bps": 1000},
        {"fee_override_bps": 1000, "reason": REASON, "pro_id": str(uuid.uuid4())},
        [1000, REASON],
    ],
    ids=str,
)
async def test_an_invalid_body_is_422_and_changes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, body: Any
) -> None:
    pro = await a_pro(db_session)
    await put(db_session, pro, 1200)

    response = await db_client.post(path(pro.profile_id), json=body, headers=world.admin.headers)

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
    assert await stored(db_session, pro) == 1200
    assert await audit_rows(db_session) == []


def words(length: int) -> str:
    """A plain reason of exactly `length` characters, no contact in it."""
    return ("fee review " * 30)[: length - 1] + "."


@pytest.mark.parametrize(
    ("reason", "kept"),
    [
        (words(9), None),
        (words(10), words(10)),
        (words(300), words(300)),
        (words(301), None),
        (f"  \n{words(10)}\t ", words(10)),  # trimmed, then counted
        (" " * 20, None),
        ("fee review\x00 for a partner", None),
        # Counted once masked: 15 characters typed, 8 kept.
        ("call 3055550146", None),
        ("+1 305 555 0146", None),
        (LEAKY_REASON, MASKED_REASON),
        # The cap comes before the masking, so the redactor never reads more than the cap.
        (f"{words(280)} partner716@example.invalid", None),
    ],
    ids=[
        "9",
        "10",
        "300",
        "301",
        "trimmed",
        "blank",
        "nul",
        "short_once_masked",
        "only_a_contact",
        "contacts_masked",
        "longer_before_masking",
    ],
)
async def test_the_reason_is_bounded_and_kept_with_its_contacts_masked(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    caplog: pytest.LogCaptureFixture,
    reason: str,
    kept: str | None,
) -> None:
    pro = await a_pro(db_session)

    with caplog.at_level(logging.DEBUG):
        response = await post(db_client, world.agent, pro, 1000, reason)

    rows = await audit_rows(db_session)
    if kept is None:
        assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
        assert await stored(db_session, pro) is None
        assert rows == []
    else:
        assert response.status_code == 200, response.text
        assert rows == [row(world.agent, pro, None, 1000, kept)]
    # No contact staff pasted goes anywhere: the audit row, the answer or a log.
    logs = "\n".join(JsonFormatter().format(r) + r.getMessage() for r in caplog.records)
    for contact in REASON_CONTACTS:
        assert contact not in f"{rows}{response.text}{logs}"


# --- The same value again ----------------------------------------------------------------------


@pytest.mark.parametrize("value", [1000, None])
async def test_the_same_value_again_is_200_and_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, value: int | None
) -> None:
    pro = await a_pro(db_session)
    first = await post(db_client, world.agent, pro, value)
    before = await audit_rows(db_session)
    # A stamp no write leaves: the test's transaction freezes now(), so the first write's
    # own updated_at would equal a second write's.
    stamp = datetime(2000, 1, 1, tzinfo=UTC)
    await db_session.execute(
        update(ProProfile)
        .where(ProProfile.id == pro.profile_id)
        .values(updated_at=stamp)
        .execution_options(synchronize_session=False)
    )
    await db_session.commit()

    again = [
        await post(db_client, world.agent, pro, value, "Another reason, the same rate."),
        await post(db_client, world.admin, pro, value),
    ]

    expected = (200, {"pro_id": str(pro.profile_id), "fee_override_bps": value})
    assert [(r.status_code, r.json()) for r in (first, *again)] == [expected] * 3
    assert before == ([] if value is None else [row(world.agent, pro, None, 1000)])
    assert await audit_rows(db_session) == before
    assert await stored(db_session, pro) == value
    assert stamp == await db_session.scalar(
        select(ProProfile.updated_at).where(ProProfile.id == pro.profile_id)
    )


# --- The audit row -----------------------------------------------------------------------------


async def test_every_change_writes_its_exact_audit_row(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    pro, other = await a_pro(db_session), await a_pro(db_session)
    await put(db_session, other, 700)

    responses = [
        await post(db_client, world.agent, pro, 1000),
        await post(db_client, world.agent, pro, 1250, "Second reason for the partner."),
        await post(db_client, world.admin, pro, 2000),
        await post(db_client, world.admin, pro, 0),
        await post(db_client, world.admin, pro, None, "Back to the default rate."),
    ]

    assert [r.status_code for r in responses] == [200] * 5, [r.text for r in responses]
    assert [r.json()["fee_override_bps"] for r in responses] == [1000, 1250, 2000, 0, None]
    assert unordered(await audit_rows(db_session)) == unordered(
        [
            row(world.agent, pro, None, 1000),
            row(world.agent, pro, 1000, 1250, "Second reason for the partner."),
            row(world.admin, pro, 1250, 2000),
            row(world.admin, pro, 2000, 0),
            row(world.admin, pro, 0, None, "Back to the default rate."),
        ]
    )
    # Only this pro's: every write above would have shown on the other.
    assert (await stored(db_session, pro), await stored(db_session, other)) == (None, 700)


@pytest.mark.parametrize("failure", ["audit_write_fails", "audit_refuses_the_actor"])
async def test_a_change_that_cannot_be_audited_does_not_happen(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    pro = await a_pro(db_session)
    await put(db_session, pro, 1200)

    if failure == "audit_write_fails":

        async def fail(self: AuditRepository, **fields: Any) -> None:
            raise RuntimeError("probe failure")

        monkeypatch.setattr(AuditRepository, "add", fail)
    else:

        async def refuse(self: AuditService, *args: Any, **kwargs: Any) -> None:
            raise ActorNotStaffError

        monkeypatch.setattr(AuditService, "record_staff_action", refuse)

    response = await post(db_client, world.agent, pro, 1000)
    # What the request's own session does when it closes without a commit.
    await db_session.rollback()

    assert response.status_code == (500 if failure == "audit_write_fails" else 403)
    assert await stored(db_session, pro) == 1200
    assert await audit_rows(db_session) == []


# --- 404, 409 ----------------------------------------------------------------------------------


async def test_an_unknown_pro_is_404_and_a_bad_id_422(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    pro = await a_pro(db_session)
    body = {"fee_override_bps": 1000, "reason": REASON}
    staff = world.agent.headers

    unknown = await db_client.post(path(uuid.uuid4()), json=body, headers=staff)
    # The profile's id addresses a pro here, never the account's.
    by_user_id = await db_client.post(path(pro.id), json=body, headers=staff)
    bad_id = await db_client.post(path("not-a-uuid"), json=body, headers=staff)

    assert [(r.status_code, r.json()) for r in (unknown, by_user_id)] == [(404, PRO_NOT_FOUND)] * 2
    assert (bad_id.status_code, bad_id.json()) == (422, VALIDATION_ERROR)
    assert await stored(db_session, pro) is None
    assert await audit_rows(db_session) == []


@pytest.mark.parametrize("value", [1000, None, 1200], ids=["set", "clear", "the_same_again"])
@pytest.mark.parametrize("staff", ["agent", "admin"])
async def test_a_deleted_pros_override_is_never_changed_again(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    staff: str,
    value: int | None,
) -> None:
    pro = await a_pro(db_session)
    await put(db_session, pro, 1200)
    await delete_pro(db_session, pro)
    await db_session.commit()

    response = await post(db_client, getattr(world, staff), pro, value)

    assert (response.status_code, response.json()) == (409, PRO_DELETED)
    assert await stored(db_session, pro) == 1200  # it stays, as the erasure left it
    assert await audit_rows(db_session) == []


async def test_the_role_rule_is_answered_before_the_deleted_pro(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """An agent's value outside their range is 403 whatever the pro's account is: the 409 is
    for a change the role could otherwise make."""
    pro = await a_pro(db_session)
    await put(db_session, pro, 1200)
    await delete_pro(db_session, pro)
    await db_session.commit()

    response = await post(db_client, world.agent, pro, 2000)

    assert (response.status_code, response.json()) == (403, NOT_ALLOWED)
    assert await stored(db_session, pro) == 1200


# --- The caller's account as it is now ---------------------------------------------------------


def change_after_authentication(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, who: Party, values: dict[str, str]
) -> None:
    """Changes the caller's account once the request is authenticated and before the service
    reads it again: the token's role is stale from then on."""
    original = ProProfileRepository.get_by_id

    async def change_then_lock(
        self: ProProfileRepository, pro_id: uuid.UUID, *, lock: bool = False
    ) -> ProProfile | None:
        await session.execute(
            update(User)
            .where(User.id == who.id)
            .values(**values)
            .execution_options(synchronize_session=False)  # as another connection's commit
        )
        return await original(self, pro_id, lock=lock)

    monkeypatch.setattr(ProProfileRepository, "get_by_id", change_then_lock)


@pytest.mark.parametrize(
    ("who", "values", "bps", "expected"),
    [
        ("agent", {"role": "customer"}, 1000, (403, FORBIDDEN)),
        ("agent", {"role": "pro"}, 1000, (403, FORBIDDEN)),
        ("agent", {"status": "suspended"}, 1000, (403, FORBIDDEN)),
        ("admin", {"status": "suspended"}, 1000, (403, FORBIDDEN)),
        # An admin demoted to agent since is an agent: the token's role decides nothing.
        ("admin", {"role": "agent"}, 2000, (403, NOT_ALLOWED)),
        ("admin", {"role": "agent"}, None, (403, NOT_ALLOWED)),
    ],
    ids=[
        "agent_to_customer",
        "agent_to_pro",
        "agent_suspended",
        "admin_suspended",
        "admin_to_agent_sets_2000",
        "admin_to_agent_clears_2000",
    ],
)
async def test_a_caller_demoted_or_suspended_since_authentication_writes_nothing(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    values: dict[str, str],
    bps: int | None,
    expected: tuple[int, dict[str, Any]],
) -> None:
    pro = await a_pro(db_session)
    await put(db_session, pro, 2000 if bps is None else None)
    # Demoted, the admin is an agent with edit_pro_fee: what refuses them is their role.
    await grant(db_session, world.admin.id)
    before = await stored(db_session, pro)
    caller: Party = getattr(world, who)
    change_after_authentication(db_session, monkeypatch, caller, values)

    response = await post(db_client, caller, pro, bps)

    assert (response.status_code, response.json()) == expected
    assert await stored(db_session, pro) == before
    assert await audit_rows(db_session) == []


async def test_an_admin_demoted_to_agent_still_sets_what_an_agent_may(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pro = await a_pro(db_session)
    await grant(db_session, world.admin.id)
    change_after_authentication(db_session, monkeypatch, world.admin, {"role": "agent"})

    response = await post(db_client, world.admin, pro, 1000)

    assert response.status_code == 200, response.text
    assert await audit_rows(db_session) == [row(world.admin, pro, None, 1000)]


# --- Logs --------------------------------------------------------------------------------------


async def test_logs_carry_ids_only_never_a_rate_or_the_reason(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pro, deleted = await a_pro(db_session), await a_pro(db_session)
    await delete_pro(db_session, deleted)
    await db_session.commit()
    # What every record has, and what formatting one adds.
    plain = {*logging.makeLogRecord({}).__dict__, "message", "asctime"}

    with caplog.at_level(logging.DEBUG):
        await post(db_client, world.agent, pro, 1250, LEAKY_REASON)
        await post(db_client, world.agent, pro, 2000)
        await post(db_client, world.admin, deleted, 1250)

    own = [r for r in caplog.records if r.getMessage().startswith("pro_fee_override")]
    ids = {"pro_id": str(pro.profile_id), "staff_id": str(world.agent.id)}
    gone = {"pro_id": str(deleted.profile_id), "staff_id": str(world.admin.id)}
    assert [
        (r.getMessage(), {k: r.__dict__[k] for k in r.__dict__ if k in {*ids, "why"}}) for r in own
    ] == [
        ("pro_fee_override_set", ids),
        ("pro_fee_override_refused", {**ids, "why": "role"}),
        ("pro_fee_override_refused", {**gone, "why": "pro_deleted"}),
    ]
    # Nothing else rides along: no rate, old or new, next to the pro.
    for record in own:
        extras = {k: v for k, v in record.__dict__.items() if k not in plain}
        assert set(extras) <= {"pro_id", "staff_id", "why", "request_id"}, extras
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    logs = "\n".join(JsonFormatter().format(r) + r.getMessage() for r in caplog.records)
    for leak in ("zqxj-fee-716", "Partner rate", "bps", *REASON_CONTACTS):
        assert leak not in logs


# --- Two changes of one pro take turns (real commits, two connections) -------------------------


@dataclass(frozen=True)
class Scene:
    client: httpx.AsyncClient
    committed: Committed
    agent: Party
    pro: Pro
    audited: list[uuid.UUID]


@pytest.fixture
async def scene(committed: Committed, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Scene]:
    """A committed agent and pro, deleted afterwards. audit_log is append-only, so an audit
    write a test (or a mutant) reaches is recorded here instead of written."""
    audited: list[uuid.UUID] = []

    async def no_row(self: AuditService, actor_id: uuid.UUID, *args: Any, **kwargs: Any) -> None:
        audited.append(actor_id)

    monkeypatch.setattr(AuditService, "record_staff_action", no_row)
    tag = uuid.uuid4().hex[:10]
    async with committed.sessions() as session:
        agent = User(email=f"fee716-{tag}-agent@x.com", password_hash="x", role=UserRole.AGENT)
        owner = User(email=f"fee716-{tag}-pro@x.com", password_hash="x", role=UserRole.PRO)
        session.add_all([agent, owner])
        await session.flush()
        await grant(session, agent.id)
        profile = ProProfile(user_id=owner.id)
        session.add(profile)
        await session.commit()
        users = [agent.id, owner.id]
        pro = Pro(owner.id, headers_for(owner.id, UserRole.PRO), profile.id)
        party = Party(agent.id, headers_for(agent.id, UserRole.AGENT))
    try:
        yield Scene(committed.client, committed, party, pro, audited)
    finally:
        async with committed.sessions() as session:
            await session.execute(delete(ProProfile).where(ProProfile.id == pro.profile_id))
            await revoke_all(session, *users)
            await session.execute(delete(User).where(User.id.in_(users)))
            await session.commit()


async def test_a_change_waits_for_the_profiles_lock_and_decides_on_what_it_then_reads(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While an admin's 2000 is being written, an agent's 1000 arrives. It waits for the
    profile's lock, then reads the 2000 and is refused: it never decides on the empty
    override it would have read before, and never overwrites the admin's."""
    sessions = scene.committed.sessions
    waiter: list[int] = []
    arrived = asyncio.Event()
    original = ProProfileRepository.get_by_id

    async def lock_and_say_who(
        self: ProProfileRepository, pro_id: uuid.UUID, *, lock: bool = False
    ) -> ProProfile | None:
        waiter.append(await backend_pid(self._session))
        arrived.set()
        return await original(self, pro_id, lock=lock)

    monkeypatch.setattr(ProProfileRepository, "get_by_id", lock_and_say_who)

    async with sessions() as admin_write:
        holder = await backend_pid(admin_write)
        await admin_write.execute(
            update(ProProfile)
            .where(ProProfile.id == scene.pro.profile_id)
            .values(fee_override_bps=2000)
        )
        request = asyncio.create_task(post(scene.client, scene.agent, scene.pro, 1000))
        try:
            async with asyncio.timeout(30):
                await arrived.wait()
                await wait_until_blocked(sessions, waiter=waiter[0], holder=holder)
            await admin_write.commit()
            async with asyncio.timeout(30):
                response = await request
        finally:
            request.cancel()

    assert (response.status_code, response.json()) == (403, NOT_ALLOWED)
    async with sessions() as session:
        assert await stored(session, scene.pro) == 2000
    assert scene.audited == []
