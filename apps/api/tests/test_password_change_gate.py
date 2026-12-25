"""What an account with a temporary password may reach (#856).

Until its holder chooses their own password, such an account does four things: it reads who
it is (GET /v1/auth/me), changes the password (POST /v1/auth/password/change), and uses the two
routes that take the refresh token (POST /v1/auth/refresh, POST /v1/auth/logout). Every other
route that takes the access token answers 403 password_change_required, decided from the
account's row at each request. The tests walk the app's routes, so a route added later is
held to the rule the day it is added. The sign-in and the change itself are in
tests/test_password_change_api.py.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Final

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.main import create_app
from app.modules.auth.dependencies import (
    AuthenticatedUser,
    CurrentUser,
    get_authenticated_user,
    get_current_user,
)
from app.modules.auth.permissions import PASSWORD_CHANGE_ROUTES, PUBLIC_ROUTES, AdminUser
from app.modules.users.models import User
from app.modules.users.types import UserAccount, UserRole
from app.modules.waitlist.models import WaitlistEntry
from tests.audit_helpers import make_staff
from tests.conftest import make_settings
from tests.job_world import headers_for
from tests.staff_helpers import grant
from tests.test_password_change_api import (
    EMAIL,
    ME,
    NEXT_TEMPORARY,
    OTHER_EMAIL,
    OWN,
    REFRESH,
    REQUIRED,
    STAFF_ME,
    TEMPORARY,
    account,
    bearer,
    change,
    make_account,
    settings_with,
    signed_in,
)
from tests.test_route_permissions import depends_on

LOGOUT: Final = "/v1/auth/logout"
APP_DIR: Final = Path(__file__).resolve().parents[1] / "app"
# The routes that take the access token of an account with a temporary password: this file's
# own copy, on purpose. A route added to permissions.PASSWORD_CHANGE_ROUTES fails here until
# this list says so too, where a reviewer reads it.
ALLOWED: Final = frozenset({("GET", "/v1/auth/me"), ("POST", "/v1/auth/password/change")})
# The other two things such an account does: they take the refresh token, not the access one.
BY_REFRESH_TOKEN: Final = frozenset({("POST", "/v1/auth/refresh"), ("POST", "/v1/auth/logout")})
INVALID_TOKEN: Final = "invalid_token"


@pytest.fixture
def settings() -> Settings:
    # Limits wide enough that walking every route from one address meets none.
    return settings_with()


@dataclass(frozen=True)
class Endpoint:
    """One registration of a route: whether it reads the access token at all, and whether
    it refuses an account that must change its password."""

    method: str
    path: str
    takes_token: bool
    gated: bool

    @property
    def key(self) -> tuple[str, str]:
        return self.method, self.path

    @property
    def name(self) -> str:
        return f"{self.method} {self.path}"


def endpoints(app: FastAPI) -> list[Endpoint]:
    """Every route the app serves, /v1 or not, by its effective dependencies (a router's and
    an include's count). A (method, path) registered twice is listed twice."""
    found: list[Endpoint] = []
    for context in iter_route_contexts(app.routes):
        if not isinstance(context.original_route, APIRoute) or context.path is None:
            continue
        takes_token = depends_on(context.dependant, get_authenticated_user)
        gated = depends_on(context.dependant, get_current_user)
        found.extend(
            Endpoint(method, context.path, takes_token, gated)
            for method in sorted(context.methods or ())
        )
    return sorted(found, key=lambda endpoint: (endpoint.path, endpoint.method))


def open_to_a_temporary_password(app: FastAPI) -> set[tuple[str, str]]:
    """The routes that read the access token and do not refuse such an account."""
    return {
        endpoint.key for endpoint in endpoints(app) if endpoint.takes_token and not endpoint.gated
    }


def held(app: FastAPI) -> list[Endpoint]:
    """Every route that reads the access token, but the two of ALLOWED: one per (method,
    path), as a request reaches it."""
    unique = {endpoint.key: endpoint for endpoint in endpoints(app) if endpoint.takes_token}
    return [endpoint for key, endpoint in sorted(unique.items()) if key not in ALLOWED]


def filled(path: str) -> str:
    """The path with an id in every parameter: no such resource exists."""
    return re.sub(r"\{[^}]+\}", lambda _: str(uuid.uuid4()), path)


def error_code(response: httpx.Response) -> str | None:
    """The response's error code, or None for an answer that is not an error."""
    if response.status_code < 400:
        return None
    body = response.json()
    code: str = body["error"]["code"]
    return code


async def codes(
    client: httpx.AsyncClient, session: AsyncSession, app: FastAPI, headers: dict[str, str]
) -> dict[str, str | None]:
    """What each held route answers the bearer of `headers`, by error code."""
    answers = {}
    for endpoint in held(app):
        response = await client.request(endpoint.method, filled(endpoint.path), headers=headers)
        answers[endpoint.name] = error_code(response)
        # A route that ran on these made-up ids may have left the test's transaction failed.
        await session.rollback()
    return answers


async def set_flag(session: AsyncSession, user_id: uuid.UUID, *, temporary: bool) -> None:
    """Writes the temporary state straight on the row: no session ends, no token changes."""
    await session.execute(
        update(User)
        .where(User.id == user_id)
        .values(
            must_change_password=temporary,
            temp_password_expires_at=datetime.now(UTC) + timedelta(days=7) if temporary else None,
        )
    )
    await session.commit()


# --- which routes ------------------------------------------------------------------------------


def test_only_two_routes_take_the_access_token_of_such_an_account() -> None:
    app = create_app(make_settings())

    opened = open_to_a_temporary_password(app)

    assert opened == ALLOWED, (
        "Only GET /v1/auth/me and POST /v1/auth/password/change may depend on "
        "get_authenticated_user; every other route takes CurrentUser or a role alias: "
        f"{sorted(opened ^ ALLOWED)}"
    )
    assert PASSWORD_CHANGE_ROUTES == ALLOWED
    # The other two take the refresh token: public routes, which read no access token.
    assert BY_REFRESH_TOKEN <= PUBLIC_ROUTES
    by_key = {endpoint.key: endpoint for endpoint in endpoints(app)}
    assert not any(by_key[key].takes_token for key in BY_REFRESH_TOKEN)
    assert len(held(app)) > 100, "too few routes found: the walk would pass vacuously"


def test_the_guard_sees_a_route_that_lets_such_an_account_in() -> None:
    app = create_app(make_settings())
    router = APIRouter(prefix="/v1/test-gate")

    @router.get("/alias")
    async def alias(user: AuthenticatedUser) -> None: ...

    @router.post("/direct")
    async def direct(user: Annotated[UserAccount, Depends(get_authenticated_user)]) -> None: ...

    @router.get("/signed-in")
    async def signed(user: CurrentUser) -> None: ...

    @router.get("/admin")
    async def admin(user: AdminUser) -> None: ...

    @router.get("/public")
    async def public() -> None: ...

    app.include_router(router)
    # A whole router that takes the token when it is included, and a route outside /v1.
    included = APIRouter()

    @included.delete("/item")
    async def item() -> None: ...

    app.include_router(
        included, prefix="/v1/test-gate-included", dependencies=[Depends(get_authenticated_user)]
    )
    outside = APIRouter()

    @outside.get("/internal/who")
    async def who(user: AuthenticatedUser) -> None: ...

    app.include_router(outside)

    assert open_to_a_temporary_password(app) - ALLOWED == {
        ("GET", "/v1/test-gate/alias"),
        ("POST", "/v1/test-gate/direct"),
        ("DELETE", "/v1/test-gate-included/item"),
        ("GET", "/internal/who"),
    }


def test_the_access_token_is_read_in_one_place() -> None:
    """No route reads the token around the two dependencies: nothing else in app/ names the
    function that authenticates it, the one that decodes it or the bearer scheme."""
    names = ("authenticate_access_token", "decode_access_token", "HTTPBearer")
    users: dict[str, set[str]] = {name: set() for name in names}
    for path in sorted(APP_DIR.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for name in names:
            if name in source:
                users[name].add(path.relative_to(APP_DIR).as_posix())

    assert users == {
        "authenticate_access_token": {"modules/auth/dependencies.py", "modules/auth/service.py"},
        "decode_access_token": {"modules/auth/security.py", "modules/auth/service.py"},
        "HTTPBearer": {"modules/auth/dependencies.py"},
    }


# --- every route, called -----------------------------------------------------------------------


@pytest.mark.parametrize("role", list(UserRole))
async def test_every_other_route_answers_403_to_an_account_with_a_temporary_password(
    app: FastAPI, db_client: httpx.AsyncClient, db_session: AsyncSession, role: UserRole
) -> None:
    """A real session of the account, opened with the temporary password, on every route that
    takes the access token: one answer, whatever the route's own role (an agent on a
    customer's or an admin's route is told to change the password, not that it is not theirs)."""
    await make_account(db_session, role=role)
    session = await signed_in(db_client)
    routes = held(app)

    answers: dict[str, tuple[int, Any]] = {}
    for endpoint in routes:
        response = await db_client.request(
            endpoint.method, filled(endpoint.path), headers=bearer(session)
        )
        answers[endpoint.name] = (response.status_code, response.json())

    wrong = {name: answer for name, answer in answers.items() if answer != (403, REQUIRED)}
    assert wrong == {}, f"routes an account with a temporary password reached: {sorted(wrong)}"
    assert len(answers) == len(routes) > 100
    # The account still reads who it is: the session was never the problem.
    me = await db_client.get(ME, headers=bearer(session))
    assert (me.status_code, me.json()["password_change_required"]) == (200, True)


async def test_the_row_decides_at_each_request_whatever_the_token_says(
    app: FastAPI, db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """One access token, never renewed, while the account's row is flagged, cleared and flagged
    again: the answers follow the row at the very next request. Nothing about the temporary
    state is in the token, so no token outlives it and none waits to pick it up."""
    user_id = await make_account(db_session, password=OWN, temporary_for=None)
    await grant(db_session, user_id)
    await db_session.commit()
    session = await signed_in(db_client, EMAIL, OWN)
    headers = bearer(session)

    free = await codes(db_client, db_session, app, headers)
    await set_flag(db_session, user_id, temporary=True)
    flagged = await codes(db_client, db_session, app, headers)
    await set_flag(db_session, user_id, temporary=False)
    freed = await codes(db_client, db_session, app, headers)
    await set_flag(db_session, user_id, temporary=True)
    flagged_again = await codes(db_client, db_session, app, headers)

    required = REQUIRED["error"]["code"]
    # The control: with a password of its own the account is never told to change it, and
    # the session is good: an agent reaches the routes of the permissions a new one starts with
    # (#724), and is refused the others by role or by permission.
    assert required not in free.values()
    assert INVALID_TOKEN not in free.values()
    assert free[f"GET {STAFF_ME}"] is None
    assert free["GET /v1/admin/requests"] is None
    assert set(flagged.values()) == {required}
    assert freed == free
    assert set(flagged_again.values()) == {required}
    assert len(flagged) > 100


# --- the four things it can do ------------------------------------------------------------------


async def test_the_four_things_such_an_account_can_do(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    user_id = await make_account(db_session)
    session = await signed_in(db_client)
    other_device = await signed_in(db_client)

    # 1. Sign out (the refresh token): that session ends, the other stays.
    signed_out = await db_client.post(LOGOUT, json={"refresh_token": other_device["refresh_token"]})
    assert signed_out.status_code == 204
    ended = await db_client.get(ME, headers=bearer(other_device))
    assert (ended.status_code, error_code(ended)) == (401, INVALID_TOKEN)
    # 2. Read who it is.
    me = await db_client.get(ME, headers=bearer(session))
    assert me.status_code == 200
    assert (me.json()["id"], me.json()["password_change_required"]) == (str(user_id), True)
    # 3. Renew the session (the refresh token): the new access token is held to the same rule.
    refreshed = await db_client.post(REFRESH, json={"refresh_token": session["refresh_token"]})
    assert refreshed.status_code == 200, refreshed.text
    renewed = refreshed.json()
    assert renewed["user"]["password_change_required"] is True
    assert renewed["access_token"] != session["access_token"]
    for token in (session, renewed):
        assert (await db_client.get(STAFF_ME, headers=bearer(token))).json() == REQUIRED
    # The same path with another method is not one of the four: nothing is written.
    patched = await db_client.patch(
        ME, json={"first_name": "Maria", "last_name": "Silva"}, headers=bearer(renewed)
    )
    assert (patched.status_code, patched.json()) == (403, REQUIRED)
    assert (await account(db_session, user_id)).first_name is None
    # 4. Choose a password: from then on the account reaches its routes.
    chosen = await change(db_client, bearer(renewed))
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["user"]["password_change_required"] is False
    assert (await db_client.get(STAFF_ME, headers=bearer(chosen.json()))).status_code == 200


async def test_an_admins_new_temporary_password_holds_the_agent_at_the_next_request(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """An agent at work with a password of their own, and the admin sets a new temporary one.
    The agent's sessions end with it, so their tokens are refused outright; a token that names
    no session (one issued before #161) is still good until it runs out, and is held by the
    account's row at once, with nothing about it in the token."""
    admin_id = await make_staff(db_session, email="admin.gate.856@example.com")
    agent_id = await make_account(db_session, password=OWN, temporary_for=None)
    session = await signed_in(db_client, EMAIL, OWN)
    sessionless = headers_for(agent_id, UserRole.AGENT)
    for headers in (bearer(session), sessionless):
        assert (await db_client.get(STAFF_ME, headers=headers)).status_code == 200

    reset = await db_client.put(
        f"/v1/admin/agents/{agent_id}/temporary-password",
        json={"temporary_password": NEXT_TEMPORARY},
        headers=headers_for(admin_id, UserRole.ADMIN),
    )

    assert reset.status_code == 204, reset.text
    for path in (STAFF_ME, ME):
        stopped = await db_client.get(path, headers=bearer(session))
        assert (stopped.status_code, error_code(stopped)) == (401, INVALID_TOKEN)
    assert (await db_client.get(STAFF_ME, headers=sessionless)).json() == REQUIRED
    still = await db_client.get(ME, headers=sessionless)
    assert (still.status_code, still.json()["password_change_required"]) == (200, True)
    # The new password signs in, and reaches only the four until it is changed.
    again = await signed_in(db_client, EMAIL, NEXT_TEMPORARY)
    assert again["user"]["password_change_required"] is True
    assert (await db_client.get(STAFF_ME, headers=bearer(again))).json() == REQUIRED
    assert (await login_with(db_client, OWN)).status_code == 401


async def login_with(client: httpx.AsyncClient, password: str) -> httpx.Response:
    return await client.post("/v1/auth/login", json={"email": EMAIL, "password": password})


# --- public routes ------------------------------------------------------------------------------


async def test_a_public_route_never_acts_in_its_name(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """POST /v1/waitlist links the entry to the caller of a valid bearer token (the one public
    route that looks at one): an account with a temporary password joins as a visitor."""
    await make_account(db_session)
    own_id = await make_account(db_session, email=OTHER_EMAIL, password=OWN, temporary_for=None)
    temporary = await signed_in(db_client, EMAIL, TEMPORARY)
    own = await signed_in(db_client, OTHER_EMAIL, OWN)

    async def join(email: str, session: dict[str, Any]) -> httpx.Response:
        return await db_client.post(
            "/v1/waitlist",
            json={"zip_code": "00009", "email": email, "source": "web"},
            headers=bearer(session),
        )

    as_temporary = await join("temporary.wait.856@example.com", temporary)
    as_own = await join("own.wait.856@example.com", own)

    assert (as_temporary.status_code, as_own.status_code) == (202, 202)
    assert as_temporary.content == as_own.content
    rows = (await db_session.scalars(select(WaitlistEntry))).all()
    assert {row.email: row.user_id for row in rows} == {
        "temporary.wait.856@example.com": None,
        "own.wait.856@example.com": own_id,
    }


async def test_public_routes_answer_it_as_they_answer_anyone(
    db_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    await make_account(db_session)
    session = await signed_in(db_client)

    for path in ("/v1/categories", "/v1/service-areas", "/health"):
        with_token = await db_client.get(path, headers=bearer(session))
        without = await db_client.get(path)
        assert with_token.status_code == without.status_code == 200, path
        assert with_token.json() == without.json()
