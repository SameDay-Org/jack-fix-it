"""Who may call the panel's routes (#724, staff admin P4).

- The registry: every route under /v1/admin makes exactly one decision: a permission
  (staff.permissions), admins only (AdminUser), or any active staff member (PanelUser and
  OPEN_TO_ANY_STAFF). A route that makes none, or two, fails here the day it is added.
- The matrix: ROUTES is #724's mapping, written by hand and not read from the code. Every route
  is called by every kind of caller. Whoever is refused gets the error alone and leaves nothing
  behind; whoever is not gets the route's answer. What an allowed call writes, sends and signs
  is listed too, which proves that a refused call that did it would be seen.
- Nobody changes their own pro profile: every route that changes one is called by its owner.
  Nor does anybody assign a request to it.
- The permissions are read on every request: one an admin takes away is refused at the next.
  A write asks for its permission again in its own transaction (#909): one taken away after the
  route's check is refused too. The same on real commits, with the write waiting on a row, is in
  tests/test_staff_permission_races.py.

The home board's cards are in tests/test_admin_home_api.py, a staff member's own pro profile,
case by case, in tests/test_pro_review_api.py and tests/test_pro_fee_override_api.py, and the
agents with no permission stored in tests/test_agent_permissions_script.py.
"""

import functools
import json
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Annotated, Any, Final, get_args

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, WebSocket
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy import Executable, delete, event, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import PlainTextResponse
from starlette.routing import Route as PlainRoute
from starlette.routing import WebSocketRoute

from app.config import Settings
from app.integrations.email import get_email_sender
from app.integrations.storage import get_storage, get_storage_provider
from app.integrations.stripe_refunds import get_stripe_refunds
from app.main import create_app
from app.modules.auth.dependencies import CurrentUser
from app.modules.auth.permissions import AdminUser, PanelUser, ProUser, require_roles
from app.modules.categories.models import Category
from app.modules.ops.models import RequestFollowup
from app.modules.pros.models import ProProfile
from app.modules.pros.service import ProDocumentType
from app.modules.staff.models import StaffInvite, StaffPermission
from app.modules.staff.permissions import (
    OPEN_TO_ANY_STAFF,
    ProReviewStaff,
    RequestsStaff,
    RequirePermission,
    SupportStaff,
    require_permission,
)
from app.modules.staff.types import (
    ALL_PERMISSIONS,
    DEFAULT_AGENT_PERMISSIONS,
    Permission,
    sorted_permissions,
)
from app.modules.support.models import ReplyEmailStatus, SupportTicketReply
from app.modules.support_chat.models import SupportChatRead, SupportChatStatus
from app.modules.users.models import User
from app.modules.users.types import UserAccount, UserRole, UserStatus
from app.observability import JsonFormatter
from app.rate_limit import get_rate_limiter
from tests.conftest import Committed, InMemoryRateLimiter, make_settings
from tests.job_world import JobWorld, Party, _user, build_world, headers_for, record_pushes
from tests.staff_helpers import grant, revoke_all
from tests.test_dispute_resolution_api import FakeStripeRefunds, disputed
from tests.test_ops_actions_api import cover, cover_with
from tests.test_ops_queue_api import make_request
from tests.test_pro_review_api import add_document, make_pro
from tests.test_pros_profile_api import FakeStorage
from tests.test_requests_api import RecordingQueue
from tests.test_route_permissions import dependencies
from tests.test_staff_permissions_api import committed_admin as committed_admin
from tests.test_staff_permissions_api import committed_agent
from tests.test_support_chat_inbox_api import chat_of, clock, write
from tests.test_support_replies_api import FakeSender, user_ticket
from tests.test_transfers import ACCOUNT

PREFIX: Final = "/v1/admin"
INVALID_TOKEN: Final = {
    "error": {
        "code": "invalid_token",
        "message": "The access token is missing, invalid or expired.",
    }
}
FORBIDDEN: Final = {
    "error": {"code": "forbidden", "message": "You do not have access to this resource."}
}
PASSWORD_CHANGE_REQUIRED: Final = {
    "error": {
        "code": "password_change_required",
        "message": "Choose your own password to continue.",
    }
}
PERMISSION_REQUIRED: Final = {
    "error": {
        "code": "permission_required",
        "message": "You do not have the permission this needs.",
    }
}
SUBJECT_BODY: Final = "zq724 the customer is not answering"


class Who(Enum):
    ADMINS = "admins only"
    ANY_STAFF = "any active staff member"


# Any of these permissions, or one of the two decisions that ask for none.
Needs = frozenset[Permission] | Who


@dataclass(frozen=True)
class Scene:
    """What the routes act on. `holder`, the staff member who calls, holds all of it (the
    request, the follow-up, the conversation): a refusal is the permission's and never another
    rule's."""

    world: JobWorld
    holder: Party
    ids: Mapping[str, object]


@dataclass(frozen=True)
class Route:
    """One route, who may call it, and a call that works for whoever may."""

    method: str
    path: str  # after PREFIX, as the app registers it
    needs: Needs
    status: int = 200
    # The tables an allowed call writes, and what it does that no table shows (Outside).
    writes: frozenset[str] = frozenset()
    outside: frozenset[str] = frozenset()
    body: Callable[[Scene], dict[str, object]] | None = None
    params: Mapping[str, str] = field(default_factory=dict)
    # A path parameter whose value is not the scene's id of that name -> the name of the one.
    where: Mapping[str, str] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str]:
        return self.method, f"{PREFIX}{self.path}"

    def __str__(self) -> str:
        return f"{self.method} {self.path}"

    async def call(
        self, client: httpx.AsyncClient, scene: Scene, headers: dict[str, str]
    ) -> httpx.Response:
        ids = {**scene.ids, **{name: scene.ids[other] for name, other in self.where.items()}}
        return await client.request(
            self.method,
            f"{PREFIX}{self.path}".format(**ids),
            json=None if self.body is None else self.body(scene),
            params=dict(self.params),
            headers=headers,
        )


def says(**values: object) -> Callable[[Scene], dict[str, object]]:
    return lambda scene: dict(values)


def names(field_name: str, scene_id: str) -> Callable[[Scene], dict[str, object]]:
    """A body of one field: an id of the scene."""
    return lambda scene: {field_name: str(scene.ids[scene_id])}


def new_agent(**extra: object) -> Callable[[Scene], dict[str, object]]:
    return says(
        first_name="Nora", last_name="Vidal", email="nora.724@example.com", locale="en", **extra
    )


AUDIT: Final = "audit_log"
EMAIL: Final = "an email"
JOB: Final = "a job for the worker"
LIMIT: Final = "a slot of a limit"
STRIPE: Final = "a call to Stripe"
FILES: Final = "a file's URL"
REQUESTS: Final = frozenset({Permission.MANAGE_REQUESTS})
SUPPORT: Final = frozenset({Permission.SUPPORT_CHAT})
MONEY: Final = frozenset({Permission.FINANCIAL_ACTIONS})
FEE: Final = frozenset({Permission.EDIT_PRO_FEE})
APPROVE: Final = frozenset({Permission.APPROVE_PROS})
DOCUMENTS: Final = frozenset({Permission.REVIEW_DOCUMENTS})
FREE: Final = {"request_id": "free_request_id"}
WAITING: Final = {"request_id": "waiting_request_id"}
CHAT: Final = "/support/chats/{chat_id}"
REQUEST: Final = "/requests/{request_id}"
CHANGED_REQUEST: Final = frozenset({"service_requests", AUDIT})
CHANGED_CHAT: Final = frozenset({"support_chats", AUDIT})
SENT_MESSAGE: Final = CHANGED_CHAT | {"support_chat_messages"}


ROUTES: Final[tuple[Route, ...]] = (
    # Any active staff member.
    Route("GET", "/me", Who.ANY_STAFF),
    Route("GET", "/home", Who.ANY_STAFF),
    Route("GET", "/staff", Who.ANY_STAFF),
    Route("GET", "/metrics", Who.ANY_STAFF, outside=frozenset({LIMIT})),
    Route("GET", "/disputes", Who.ANY_STAFF),
    Route("GET", "/disputes/{dispute_id}", Who.ANY_STAFF, writes=frozenset({AUDIT})),
    # Admins only.
    Route(
        "POST",
        "/disputes/{dispute_id}/resolve",
        Who.ADMINS,
        writes=frozenset({"disputes", "refunds", "jobs", "job_events", AUDIT}),
        body=says(decision="refund", note="The photos show an unfinished job."),
        outside=frozenset({STRIPE, JOB}),
    ),
    Route(
        "PATCH",
        f"{CHAT}/assignee",
        Who.ADMINS,
        writes=CHANGED_CHAT,
        body=names("agent_id", "user_id"),
    ),
    Route("GET", "/agents", Who.ADMINS),
    Route("GET", "/agents/{user_id}/activity", Who.ADMINS),
    Route("GET", "/agents/{user_id}/summary", Who.ADMINS),
    Route("GET", "/audit", Who.ADMINS),
    Route(
        "POST",
        "/agents",
        Who.ADMINS,
        status=201,
        writes=frozenset({"users", "staff_invites", "staff_permissions", AUDIT}),
        body=new_agent(),
        outside=frozenset({EMAIL}),
    ),
    Route(
        "POST",
        "/agents/temporary",
        Who.ADMINS,
        status=201,
        writes=frozenset({"users", "staff_permissions", AUDIT}),
        body=new_agent(temporary_password="a-temporary-one-724"),
    ),
    Route(
        "POST",
        "/agents/{user_id}/invite",
        Who.ADMINS,
        writes=frozenset({"staff_invites", AUDIT}),
        where={"user_id": "invited_id"},
        outside=frozenset({EMAIL}),
    ),
    Route("POST", "/agents/{user_id}/deactivate", Who.ADMINS, writes=frozenset({"users", AUDIT})),
    Route(
        "POST",
        "/agents/{user_id}/reactivate",
        Who.ADMINS,
        writes=frozenset({"users", AUDIT}),
        where={"user_id": "suspended_id"},
        body=says(temporary_password="a-temporary-one-724"),
    ),
    Route(
        "PUT",
        "/agents/{user_id}/temporary-password",
        Who.ADMINS,
        status=204,
        writes=frozenset({"users", AUDIT}),
        body=says(temporary_password="a-temporary-one-724"),
    ),
    Route(
        "PUT",
        "/agents/{user_id}/permissions/{permission}",
        Who.ADMINS,
        writes=frozenset({"staff_permissions", AUDIT}),
        body=says(granted=True),
    ),
    Route("POST", "/requests/release-unattended", Who.ADMINS, writes=CHANGED_REQUEST),
    # manage_requests.
    Route("GET", "/chat/flags", REQUESTS),
    Route("GET", "/jobs/{job_id}/messages", REQUESTS),
    Route("GET", "/followups", REQUESTS),
    Route("GET", "/followups/summary", REQUESTS),
    Route("GET", "/requests", REQUESTS),
    Route("GET", "/requests/summary", REQUESTS),
    Route("GET", REQUEST, REQUESTS, writes=frozenset({AUDIT})),
    Route("GET", f"{REQUEST}/eligible-pros", REQUESTS),
    Route("POST", f"{REQUEST}/claim", REQUESTS, writes=CHANGED_REQUEST, where=FREE),
    Route("POST", f"{REQUEST}/release", REQUESTS, writes=CHANGED_REQUEST),
    Route(
        "POST",
        f"{REQUEST}/notes",
        REQUESTS,
        status=201,
        writes=frozenset({"request_notes", AUDIT}),
        body=says(body="Called twice, voicemail."),
        outside=frozenset({LIMIT}),
    ),
    Route(
        "POST", f"{REQUEST}/contacted", REQUESTS, writes=CHANGED_REQUEST, outside=frozenset({LIMIT})
    ),
    Route(
        "POST",
        f"{REQUEST}/classify",
        REQUESTS,
        writes=CHANGED_REQUEST,
        body=names("category_id", "other_category_id"),
        outside=frozenset({LIMIT}),
    ),
    Route(
        "POST",
        f"{REQUEST}/more-info",
        REQUESTS,
        writes=CHANGED_REQUEST | {"request_notes"},
        body=says(question="Which floor is the unit on?"),
        outside=frozenset({LIMIT}),
    ),
    Route(
        "POST",
        f"{REQUEST}/resume",
        REQUESTS,
        writes=CHANGED_REQUEST,
        where=WAITING,
        outside=frozenset({LIMIT}),
    ),
    Route(
        "POST",
        f"{REQUEST}/status",
        REQUESTS,
        writes=CHANGED_REQUEST | {"request_notes"},
        body=says(to="cancelled", reason="The customer called to cancel."),
        outside=frozenset({LIMIT}),
    ),
    Route(
        "POST",
        f"{REQUEST}/assign",
        REQUESTS,
        writes=CHANGED_REQUEST | {"request_dispatches"},
        body=names("pro_id", "approved_pro_id"),
        outside=frozenset({LIMIT, JOB}),
    ),
    Route(
        "POST",
        f"{REQUEST}/followups",
        REQUESTS,
        status=201,
        writes=frozenset({"request_followups", AUDIT}),
        body=lambda scene: {
            "due_at": (datetime.now(UTC) + timedelta(hours=3)).isoformat(),
            "note": "Call back after 2 pm",
        },
        outside=frozenset({LIMIT}),
    ),
    Route(
        "POST",
        f"{REQUEST}/followups/{{followup_id}}/done",
        REQUESTS,
        writes=frozenset({"request_followups", AUDIT}),
        outside=frozenset({LIMIT}),
    ),
    # financial_actions.
    Route("GET", "/jobs/{job_id}/transfer", MONEY, writes=frozenset({AUDIT})),
    # The pros.
    Route("GET", "/pros", APPROVE | DOCUMENTS),
    Route(
        "GET",
        "/pros/{pro_id}",
        APPROVE | DOCUMENTS,
        writes=frozenset({AUDIT}),
        outside=frozenset({FILES}),
    ),
    Route(
        "POST",
        "/pros/{pro_id}/documents/{document_id}/review",
        DOCUMENTS,
        writes=frozenset({"pro_documents", AUDIT}),
        body=says(decision="approved"),
    ),
    Route(
        "POST",
        "/pros/{pro_id}/decision",
        APPROVE,
        writes=frozenset({"pro_profiles", AUDIT}),
        body=says(decision="rejected", reason="The license photo is not readable."),
    ),
    Route(
        "POST",
        "/pros/{pro_id}/fee-override",
        FEE,
        writes=frozenset({"pro_profiles", AUDIT}),
        body=says(fee_override_bps=1000, reason="Launch partner, agreed by phone."),
    ),
    # support_chat: the tickets.
    Route("GET", "/support/tickets", SUPPORT),
    Route("GET", "/support/tickets/{ticket_id}", SUPPORT),
    Route(
        "PATCH",
        "/support/tickets/{ticket_id}",
        SUPPORT,
        writes=frozenset({"support_tickets", AUDIT}),
        body=says(status="closed"),
    ),
    Route(
        "POST",
        "/support/tickets/{ticket_id}/replies",
        SUPPORT,
        status=201,
        writes=frozenset({"support_ticket_replies", "support_tickets", AUDIT}),
        body=says(body="Thanks for writing. We are on it."),
        outside=frozenset({EMAIL, JOB}),  # the writer's push (#783)
    ),
    Route(
        "POST",
        "/support/tickets/{ticket_id}/replies/{reply_id}/resend",
        SUPPORT,
        writes=frozenset({"support_ticket_replies", AUDIT}),
        outside=frozenset({EMAIL}),
    ),
    # support_chat: the live conversations.
    Route("GET", "/support/chats", SUPPORT, params={"group": "open"}),
    Route("GET", "/support/chats/summary", SUPPORT),
    Route("GET", f"{CHAT}/messages", SUPPORT),
    Route(
        "POST",
        f"{CHAT}/read",
        SUPPORT,
        writes=frozenset({"support_chat_reads"}),
        body=names("up_to", "message_id"),
    ),
    Route(
        "POST",
        f"{CHAT}/accept",
        SUPPORT,
        writes=SENT_MESSAGE,
        body=says(body="Hi, I am on it."),
        where={"chat_id": "requested_chat_id"},
        outside=frozenset({JOB}),
    ),
    Route(
        "POST",
        f"{CHAT}/messages",
        SUPPORT,
        status=201,
        writes=frozenset({"support_chats", "support_chat_messages", AUDIT}),
        body=says(body="Any news?"),
        outside=frozenset({LIMIT, JOB}),
    ),
    Route("POST", f"{CHAT}/close", SUPPORT, writes=CHANGED_CHAT),
)
BY_KEY: Final = {route.key: route for route in ROUTES}


# --- the registry ------------------------------------------------------------------------------


def dependency_of(alias: object) -> Callable[..., object]:
    """The callable of an `Annotated[UserAccount, Depends(...)]` alias."""
    [_, marker] = get_args(alias)
    call: Callable[..., object] = marker.dependency
    return call


ADMIN_DEPENDENCY: Final = dependency_of(AdminUser)
PANEL_DEPENDENCY: Final = dependency_of(PanelUser)


@dataclass(frozen=True)
class Registered:
    """One registration of a route, and the staff decisions its dependencies make."""

    method: str
    path: str
    permissions: frozenset[frozenset[Permission]] = frozenset()
    admins: bool = False
    any_staff: bool = False
    mounted: bool = False  # another app: it may serve any path below its own

    @property
    def key(self) -> tuple[str, str]:
        return self.method, self.path

    @property
    def under_prefix(self) -> bool:
        """Whether it serves a path under PREFIX, or may: an app mounted above it."""
        if self.mounted and PREFIX.startswith(f"{self.path.rstrip('/')}/"):
            return True
        return self.path == PREFIX or self.path.startswith(f"{PREFIX}/")

    @property
    def needs(self) -> Needs | None:
        """The one decision it makes; None for none, or for more than one."""
        if self.admins:
            return None if self.permissions else Who.ADMINS
        if self.permissions:
            return next(iter(self.permissions)) if len(self.permissions) == 1 else None
        return Who.ANY_STAFF if self.any_staff else None

    @property
    def problem(self) -> str | None:
        listed = self.key in OPEN_TO_ANY_STAFF
        if not self.under_prefix:
            asks = self.admins or self.permissions or self.any_staff
            return f"a staff route outside {PREFIX}" if asks else None
        if self.needs is None:
            made = len(self.permissions) + self.admins
            return "makes two decisions" if made > 1 else "makes no staff decision"
        if self.needs is Who.ANY_STAFF:
            return None if listed else "open to any staff member, but not in OPEN_TO_ANY_STAFF"
        return "in OPEN_TO_ANY_STAFF, but not open" if listed else None


def registered(app: FastAPI) -> list[Registered]:
    """Every route the app serves. A (method, path) registered twice is listed twice; what is
    not an API route (a websocket, a mounted app) has no decision to show."""
    found: list[Registered] = []
    for context in iter_route_contexts(app.routes):
        path, route = context.path or "", context.original_route
        if not isinstance(route, APIRoute):
            mounted = not isinstance(route, PlainRoute | WebSocketRoute)
            found.append(Registered("ANY", path, mounted=mounted))
            continue
        calls = list(dependencies(context.dependant))
        found.extend(
            Registered(
                method,
                path,
                permissions=frozenset(c.any_of for c in calls if isinstance(c, RequirePermission)),
                admins=ADMIN_DEPENDENCY in calls,
                any_staff=PANEL_DEPENDENCY in calls,
            )
            for method in sorted(context.methods or ())
        )
    return found


def problems(app: FastAPI) -> dict[str, str]:
    return {
        f"{route.method} {route.path}": route.problem
        for route in registered(app)
        if route.problem is not None
    }


def test_every_staff_route_makes_one_decision() -> None:
    app = create_app(make_settings())

    assert problems(app) == {}, (
        "Give each /v1/admin route a permission alias of staff/permissions.py, AdminUser, or "
        "PanelUser and a line in OPEN_TO_ANY_STAFF with its reason."
    )
    assert sum(route.under_prefix for route in registered(app)) > 50, "the walk found too few"


def test_each_route_asks_for_what_was_decided() -> None:
    """ROUTES is the mapping of #724 as written there, never derived from the code: a route
    whose permission changes, a new route and one that went away all fail here."""
    app = create_app(make_settings())

    asked = {route.key: route.needs for route in registered(app) if route.under_prefix}

    assert asked == {route.key: route.needs for route in ROUTES}
    assert len(BY_KEY) == len(ROUTES), "a route is listed twice"
    # Every permission opens something, but resolve_disputes: until #729 only admins resolve.
    used = {need for route in ROUTES if not isinstance(route.needs, Who) for need in route.needs}
    assert ALL_PERMISSIONS - used == {Permission.RESOLVE_DISPUTES}


def test_the_routes_open_to_any_staff_member_are_listed_with_a_reason() -> None:
    opened = {route.key for route in ROUTES if route.needs is Who.ANY_STAFF}

    assert set(OPEN_TO_ANY_STAFF) == opened
    for key, reason in OPEN_TO_ANY_STAFF.items():
        assert len(reason.split()) >= 4, (key, "say why in a line")
        assert "\n" not in reason, key


def test_the_registry_sees_a_route_that_decides_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Routes added on purpose, one per way of getting it wrong, beside the right ones."""
    app = create_app(make_settings())
    router = APIRouter(prefix=f"{PREFIX}/fake")

    @router.get("/nobody-asked")
    async def nobody_asked() -> None: ...

    @router.get("/signed-in")
    async def signed_in(user: CurrentUser) -> None: ...

    @router.get("/any-staff")
    async def any_staff(user: PanelUser) -> None: ...

    @router.post("/any-staff")
    async def any_staff_writes(user: PanelUser) -> None: ...

    @router.get("/by-role")
    async def by_role(
        user: Annotated[UserAccount, Depends(require_roles(UserRole.AGENT, UserRole.ADMIN))],
    ) -> None: ...

    @router.get("/both")
    async def both(admin: AdminUser, user: RequestsStaff) -> None: ...

    @router.get("/two-permissions")
    async def two_permissions(one: RequestsStaff, other: SupportStaff) -> None: ...

    @router.get("/listed-but-not-open")
    async def listed_but_not_open(user: SupportStaff) -> None: ...

    @router.websocket("/socket")
    async def socket(websocket: WebSocket) -> None: ...

    # The right ones: nothing to say about them.
    @router.get("/admins")
    async def admins(user: AdminUser) -> None: ...

    @router.get("/permission")
    async def permission(user: ProReviewStaff) -> None: ...

    @router.get("/listed")
    async def listed(user: PanelUser) -> None: ...

    app.include_router(router)
    # A router's own dependency counts for its routes; the same permission twice is one decision.
    guarded = APIRouter(
        prefix=f"{PREFIX}/guarded",
        dependencies=[Depends(require_permission(Permission.SUPPORT_CHAT))],
    )

    @guarded.get("/by-the-router")
    async def by_the_router() -> None: ...

    @guarded.get("/twice")
    async def twice(user: SupportStaff) -> None: ...

    app.include_router(guarded)
    # Registered twice: whichever Starlette serves, both must decide.
    shadowed = APIRouter(prefix=f"{PREFIX}/me")

    @shadowed.get("")
    async def shadow() -> None: ...

    app.include_router(shadowed)
    # A staff route somewhere else would escape the rest of this file.
    elsewhere = APIRouter(prefix="/v1/elsewhere")

    @elsewhere.get("/staff")
    async def staff_elsewhere(user: PanelUser) -> None: ...

    @elsewhere.get("/permission")
    async def permission_elsewhere(user: SupportStaff) -> None: ...

    @elsewhere.get("/pros")
    async def pros_elsewhere(user: ProUser) -> None: ...

    app.include_router(elsewhere)
    # An app mounted under the prefix, and two above it that could answer for it. One beside
    # it cannot, nor can a plain route above it.
    other_app = PlainTextResponse("not an API route")
    for path in (f"{PREFIX}/mounted", "/v1", "", "/v1/admin-tools"):
        app.mount(path, other_app)
    app.add_route("/", lambda request: other_app)
    fake_list = {
        ("GET", f"{PREFIX}/fake/listed"): "A fake route open to any staff member.",
        ("GET", f"{PREFIX}/fake/listed-but-not-open"): "A fake route that is not open.",
    }
    for key, reason in fake_list.items():
        monkeypatch.setitem(OPEN_TO_ANY_STAFF, key, reason)

    not_listed = "open to any staff member, but not in OPEN_TO_ANY_STAFF"
    assert problems(app) == {
        f"GET {PREFIX}/fake/nobody-asked": "makes no staff decision",
        f"GET {PREFIX}/fake/signed-in": "makes no staff decision",
        f"GET {PREFIX}/fake/any-staff": not_listed,
        f"POST {PREFIX}/fake/any-staff": not_listed,
        f"GET {PREFIX}/fake/by-role": "makes no staff decision",
        f"GET {PREFIX}/fake/both": "makes two decisions",
        f"GET {PREFIX}/fake/two-permissions": "makes two decisions",
        f"GET {PREFIX}/fake/listed-but-not-open": "in OPEN_TO_ANY_STAFF, but not open",
        f"ANY {PREFIX}/fake/socket": "makes no staff decision",
        f"ANY {PREFIX}/mounted": "makes no staff decision",
        "ANY /v1": "makes no staff decision",
        "ANY ": "makes no staff decision",
        f"GET {PREFIX}/me": "makes no staff decision",
        "GET /v1/elsewhere/staff": f"a staff route outside {PREFIX}",
        "GET /v1/elsewhere/permission": f"a staff route outside {PREFIX}",
    }


def test_openapi_says_which_permission_each_route_needs() -> None:
    paths = create_app(make_settings()).openapi()["paths"]

    for route in ROUTES:
        method, path = route.key
        refusal: str = paths[path][method.lower()]["responses"]["403"]["description"]
        if isinstance(route.needs, Who):
            assert "permission_required" not in refusal, str(route)
            continue
        assert "permission_required" in refusal, str(route)
        # The others are not named: the two of a pro's page are named together.
        named = {permission for permission in Permission if permission.value in refusal}
        assert named == route.needs, str(route)


# --- the matrix --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Outside:
    """What a route can do that no table shows."""

    sender: FakeSender
    queue: RecordingQueue
    limiter: InMemoryRateLimiter
    stripe: FakeStripeRefunds
    storage: FakeStorage

    def seen(self) -> dict[str, object]:
        """The emails sent, the jobs queued (a push is one), the slots taken of every limit, the
        calls to Stripe and the files' URLs signed, so far."""
        return {
            EMAIL: len(self.sender.sent),
            JOB: len(self.queue.jobs),
            LIMIT: dict(self.limiter.counts),
            STRIPE: len(self.stripe.creates) + len(self.stripe.lists) + len(self.stripe.retrieves),
            FILES: len(self.storage.gets),
        }


@pytest.fixture
def settings() -> Settings:
    return make_settings(
        panel_invite_url="https://panel.example.invalid/invite",
        support_reply_to="help-724@example.com",
    )


@pytest.fixture
def outside(app: FastAPI) -> Outside:
    sender, storage, stripe = FakeSender(), FakeStorage(), FakeStripeRefunds()
    limiter = InMemoryRateLimiter()
    app.dependency_overrides[get_email_sender] = lambda: sender
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_storage_provider] = lambda: lambda: storage
    app.dependency_overrides[get_stripe_refunds] = lambda: stripe
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    return Outside(sender, record_pushes(app), limiter, stripe, storage)


async def seed(session: AsyncSession, role: UserRole = UserRole.AGENT) -> Scene:
    """Everything the calls of ROUTES need, committed, held by the world's agent or admin."""
    world = await build_world(session)
    holder = world.agent if role is UserRole.AGENT else world.admin
    at = await clock(session)
    # The world's pro can be offered the request, and paid.
    await cover(session, world)
    await session.execute(
        update(ProProfile)
        .where(ProProfile.id == world.pro.profile_id)
        .values(stripe_account_id=ACCOUNT, payouts_enabled=True)
    )
    other_category = Category(slug="zq-other", names={"en": "Electrical", "es": "Electricidad"})
    session.add(other_category)
    held = await make_request(session, world, assigned_agent_id=holder.id)
    free = await make_request(session, world)
    waiting = await make_request(
        session, world, assigned_agent_id=holder.id, info_requested_at=at(0)
    )
    followup = RequestFollowup(
        request_id=held.id,
        assigned_to=holder.id,
        created_by=holder.id,
        due_at=datetime.now(UTC) + timedelta(hours=1),
        note="Call back",
    )
    session.add(followup)
    case = await disputed(session, world)
    reviewed = await make_pro(session)
    document = await add_document(session, reviewed, ProDocumentType.LICENSE)
    ticket = await user_ticket(session, world.customer.id)
    reply = SupportTicketReply(
        ticket_id=ticket.id,
        staff_user_id=holder.id,
        body="Thanks for writing.",
        email_status=ReplyEmailStatus.FAILED,
    )
    session.add(reply)
    asking, talking = await _user(session, UserRole.PRO), await _user(session, UserRole.PRO)
    requested_chat = await chat_of(session, asking, SupportChatStatus.REQUESTED, at=at(0))
    open_chat = await chat_of(session, talking, SupportChatStatus.OPEN, at=at(0), agent=holder)
    message = await write(session, open_chat, talking, 1, team=False, body=SUBJECT_BODY)
    colleague = await _user(session, UserRole.AGENT)
    suspended = await _user(session, UserRole.AGENT, status=UserStatus.SUSPENDED)
    await make_request(session, world, assigned_agent_id=suspended.id)  # nobody can work it
    invited = await _user(session, UserRole.AGENT)
    session.add(
        StaffInvite(
            user_id=invited.id,
            created_by=world.admin.id,
            token_hash=uuid.uuid4().hex * 2,
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    await session.flush()
    ids: dict[str, object] = {
        "request_id": held.id,
        "free_request_id": free.id,
        "waiting_request_id": waiting.id,
        "followup_id": followup.id,
        "other_category_id": other_category.id,
        "job_id": case.job_id,
        "dispute_id": case.dispute_id,
        "approved_pro_id": world.pro.profile_id,
        "pro_id": reviewed.profile_id,
        "document_id": document.id,
        "ticket_id": ticket.id,
        "reply_id": reply.id,
        "requested_chat_id": requested_chat.id,
        "chat_id": open_chat.id,
        "message_id": message.id,
        "user_id": colleague.id,
        "suspended_id": suspended.id,
        "invited_id": invited.id,
        "permission": Permission.FINANCIAL_ACTIONS.value,
    }
    await session.commit()
    return Scene(world, holder, ids)


@dataclass(frozen=True)
class Caller:
    name: str
    role: UserRole | None  # None: no token
    permissions: frozenset[Permission] = frozenset()
    suspended: bool = False
    temporary_password: bool = False

    def __str__(self) -> str:
        return self.name


def agent_with(permissions: frozenset[Permission], name: str, **state: bool) -> Caller:
    return Caller(name, UserRole.AGENT, permissions, **state)


Refusal = tuple[int, dict[str, dict[str, str]]]


def refused_callers(needs: Needs) -> list[tuple[Caller, Refusal]]:
    """Who the route refuses, each with the whole answer they get."""
    everything = ALL_PERMISSIONS
    refused: list[tuple[Caller, Refusal]] = [
        (Caller("nobody", None), (401, INVALID_TOKEN)),
        (Caller("a customer", UserRole.CUSTOMER), (403, FORBIDDEN)),
        (Caller("a pro", UserRole.PRO), (403, FORBIDDEN)),
        (
            agent_with(everything, "a suspended agent with every permission", suspended=True),
            (401, INVALID_TOKEN),
        ),
        (
            agent_with(
                everything,
                "an agent with a temporary password and every permission",
                temporary_password=True,
            ),
            (403, PASSWORD_CHANGE_REQUIRED),
        ),
    ]
    if needs is Who.ADMINS:
        refused.append((agent_with(everything, "an agent with every one"), (403, FORBIDDEN)))
    elif not isinstance(needs, Who):
        refused += [
            (
                agent_with(everything - needs, "an agent with every other permission"),
                (403, PERMISSION_REQUIRED),
            ),
            (agent_with(frozenset(), "an agent with none"), (403, PERMISSION_REQUIRED)),
            (
                # Told to change the password first, never which permission they lack.
                agent_with(
                    frozenset(),
                    "an agent with a temporary password and no permission",
                    temporary_password=True,
                ),
                (403, PASSWORD_CHANGE_REQUIRED),
            ),
        ]
    return refused


def allowed_callers(needs: Needs) -> list[Caller]:
    """Who the route serves: an admin, who has no permission stored, and an agent with any one
    of the permissions it lists and no other."""
    admin = Caller("an admin", UserRole.ADMIN)
    if needs is Who.ADMINS:
        return [admin]
    if isinstance(needs, Who):
        return [admin, agent_with(frozenset(), "an agent with none")]
    return [
        admin,
        *(
            agent_with(frozenset({permission}), f"an agent with {permission.value} alone")
            for permission in sorted_permissions(needs)
        ),
    ]


async def become(session: AsyncSession, scene: Scene, caller: Caller) -> dict[str, str]:
    """The caller's headers, the world's agent put in the caller's state first."""
    world = scene.world
    if caller.role is None:
        return {}
    if caller.role is not UserRole.AGENT:
        party = {
            UserRole.ADMIN: world.admin,
            UserRole.CUSTOMER: world.customer,
            UserRole.PRO: world.pro,
        }[caller.role]
        return party.headers
    await revoke_all(session, world.agent.id)
    await grant(session, world.agent.id, permissions=caller.permissions)
    temporary = caller.temporary_password
    await session.execute(
        update(User)
        .where(User.id == world.agent.id)
        .values(
            status=UserStatus.SUSPENDED if caller.suspended else UserStatus.ACTIVE,
            must_change_password=temporary,
            temp_password_expires_at=datetime.now(UTC) + timedelta(days=7) if temporary else None,
        )
    )
    await session.commit()
    return world.agent.headers


async def fingerprint(session: AsyncSession) -> dict[str, str]:
    """A digest of the rows of every table of the database."""
    tables = (
        await session.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
        )
    ).all()
    assert len(tables) > 40, "too few tables: a write would not be seen"
    each = (
        f"SELECT '{table}', count(*) || ':' || "  # noqa: S608 - names read from Postgres
        f"coalesce(md5(string_agg(t::text, '|' ORDER BY t::text)), '') FROM \"{table}\" AS t"
        for table in tables
    )
    rows = await session.execute(text(" UNION ALL ".join(each)))
    return {name: digest for name, digest in rows}


def changed(before: Mapping[str, object], after: Mapping[str, object]) -> set[str]:
    return {name for name, now in after.items() if now != before[name]}


@pytest.mark.parametrize("route", ROUTES, ids=str)
async def test_a_refused_caller_gets_the_error_alone_and_leaves_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, outside: Outside, route: Route
) -> None:
    """No row, no read marker, no audit row, no email, no push, no slot of a limit: and the
    call each of them makes is the one that works for whoever may make it."""
    scene = await seed(db_session)
    for caller, (status, body) in refused_callers(route.needs):
        headers = await become(db_session, scene, caller)
        rows, others = await fingerprint(db_session), outside.seen()

        response = await route.call(db_client, scene, headers)

        assert (response.status_code, response.json()) == (status, body), caller.name
        assert changed(rows, await fingerprint(db_session)) == set(), caller.name
        assert changed(others, outside.seen()) == set(), caller.name


@pytest.mark.parametrize(
    ("route", "caller"),
    [(route, caller) for route in ROUTES for caller in allowed_callers(route.needs)],
    ids=str,
)
async def test_an_allowed_caller_is_served(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    outside: Outside,
    route: Route,
    caller: Caller,
) -> None:
    assert caller.role is not None
    scene = await seed(db_session, caller.role)
    headers = await become(db_session, scene, caller)
    rows, others = await fingerprint(db_session), outside.seen()

    response = await route.call(db_client, scene, headers)

    assert response.status_code == route.status, response.text
    assert changed(rows, await fingerprint(db_session)) == route.writes
    assert changed(others, outside.seen()) == route.outside


# --- asked again by the write ------------------------------------------------------------------

# The one write that does not ask again: the caller's own read position in a conversation.
OWN_MARKER: Final = "POST /support/chats/{chat_id}/read"
FIRST_KEY: Final = {"Idempotency-Key": "9090909a-0909-4909-8909-090909090909"}
# Two reads that do, as they wait on the caller's row too: the request's card, which shows the
# customer's contacts, and the follow-ups.
READS_ASKING_AGAIN: Final = frozenset({f"GET {REQUEST}", "GET /followups"})
ASKS_AGAIN: Final = tuple(
    route
    for route in ROUTES
    if not isinstance(route.needs, Who)
    and (route.method != "GET" or str(route) in READS_ASKING_AGAIN)
    and str(route) != OWN_MARKER
)


def taken_away(agent_id: uuid.UUID, permissions: frozenset[Permission]) -> Executable:
    return delete(StaffPermission).where(
        StaffPermission.user_id == agent_id, StaffPermission.permission.in_(permissions)
    )


def after_the_check(monkeypatch: pytest.MonkeyPatch, change: Executable) -> None:
    """From now on the change is committed as soon as a route's check of the permission passed."""
    check = RequirePermission.__call__

    @functools.wraps(check)  # FastAPI reads the check's own parameters
    async def check_then_change(
        self: RequirePermission, user: UserAccount, session: AsyncSession
    ) -> UserAccount:
        account = await check(self, user, session)
        await session.execute(change)
        await session.commit()
        return account

    monkeypatch.setattr(RequirePermission, "__call__", check_then_change)


@pytest.mark.parametrize("lost", ["permission", "account"])
@pytest.mark.parametrize("route", ASKS_AGAIN, ids=str)
async def test_a_write_asks_again_after_the_routes_check(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    outside: Outside,
    monkeypatch: pytest.MonkeyPatch,
    route: Route,
    lost: str,
) -> None:
    """The route's check passes, and then, as while the write waits on a row, an admin takes
    away the permission it needs and no other, or deactivates the agent. The write is refused
    and leaves nothing but the slot its limit took before. A new write in ROUTES is here too."""
    assert not isinstance(route.needs, Who)
    scene = await seed(db_session)
    agent_id = scene.world.agent.id
    headers = await become(db_session, scene, agent_with(ALL_PERMISSIONS, "every permission"))
    after_the_check(
        monkeypatch,
        taken_away(agent_id, route.needs)
        if lost == "permission"
        else update(User).where(User.id == agent_id).values(status=UserStatus.SUSPENDED),
    )
    rows, others = await fingerprint(db_session), outside.seen()

    response = await route.call(db_client, scene, headers)

    refusal = PERMISSION_REQUIRED if lost == "permission" else FORBIDDEN
    assert (response.status_code, response.json()) == (403, refusal)
    # The change the test made, and nothing of the route's.
    only = {"staff_permissions"} if lost == "permission" else {"users"}
    assert changed(rows, await fingerprint(db_session)) == only
    assert changed(others, outside.seen()) <= {LIMIT}


@pytest.mark.parametrize("route", ASKS_AGAIN, ids=str)
async def test_the_same_call_again_asks_again_too(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    outside: Outside,
    monkeypatch: pytest.MonkeyPatch,
    route: Route,
) -> None:
    """Made once by who may, and then again as the permission goes: a call with nothing left to
    change (a replay, a 409) is refused like the first, never answered with what it found."""
    assert not isinstance(route.needs, Who)
    scene = await seed(db_session)
    headers = await become(db_session, scene, agent_with(ALL_PERMISSIONS, "every permission"))
    headers = headers | FIRST_KEY  # a reply's: the second is its replay
    first = await route.call(db_client, scene, headers)
    after_the_check(monkeypatch, taken_away(scene.world.agent.id, route.needs))
    rows, others = await fingerprint(db_session), outside.seen()

    again = await route.call(db_client, scene, headers)

    assert first.status_code == route.status, first.text
    assert (again.status_code, again.json()) == (403, PERMISSION_REQUIRED)
    assert changed(rows, await fingerprint(db_session)) == {"staff_permissions"}
    assert changed(others, outside.seen()) <= {LIMIT}


@dataclass
class Steps:
    """What a request does, in order: "caller" share-locks the caller's own users row,
    "permission" reads a staff member's, "write" changes a row, "commit" lets the locks go (in
    the rolled-back test session it is the release of a savepoint)."""

    caller: uuid.UUID
    taken: list[str] = field(default_factory=list)

    def shares_the_callers_row(self, sql: str, parameters: object) -> bool:
        return (
            "FROM users" in sql
            and sql.endswith("FOR SHARE")
            and str(self.caller) in str(parameters)
        )

    def record(self, _: object, __: object, sql: str, parameters: object, *___: object) -> None:
        text = " ".join(sql.split())
        if text.startswith(("INSERT", "UPDATE", "DELETE")):
            self.taken.append("write")
        elif text.startswith("RELEASE SAVEPOINT"):
            self.taken.append("commit")
        elif "FROM staff_permissions" in text:
            self.taken.append("permission")
        elif self.shares_the_callers_row(text, parameters):
            self.taken.append("caller")


@pytest.mark.parametrize("route", ASKS_AGAIN, ids=str)
async def test_a_write_asks_again_under_the_lock_that_keeps_the_answer_true(
    db_client: httpx.AsyncClient, db_session: AsyncSession, outside: Outside, route: Route
) -> None:
    """The caller's own row, which a change of their permissions locks first, then the
    permission, and only then the first change, with no commit between: it would let that row
    go. Read before that lock, the answer could be the one a change is about to replace.
    Wherever the write waits for its own row, the caller's stays locked until the commit."""
    assert not isinstance(route.needs, Who)
    scene = await seed(db_session)
    headers = await become(db_session, scene, agent_with(route.needs, "what it needs"))
    steps = Steps(scene.world.agent.id)
    connection = (await db_session.connection()).sync_connection
    event.listen(connection, "before_cursor_execute", steps.record)
    try:
        response = await route.call(db_client, scene, headers)
    finally:
        event.remove(connection, "before_cursor_execute", steps.record)

    assert response.status_code == route.status, response.text
    # The first is the route's own check.
    expected = ["permission", "caller", "permission", *(["write"] if route.writes else [])]
    assert steps.taken[: len(expected)] == expected, steps.taken


# --- their own pro profile ---------------------------------------------------------------------

OWN_PRO_PROFILE: Final = {
    "error": {
        "code": "own_pro_profile_not_allowed",
        "message": "This is your own pro profile: someone else on the team has to do this.",
    }
}
# Every route that changes a pro: one that writes a pro's rows, wherever it is, and one under a
# pro's path, whatever it writes. A new one in ROUTES is here too.
CHANGES_A_PRO: Final = tuple(
    route
    for route in ROUTES
    if any(table.startswith("pro_") for table in route.writes)
    or (route.path.startswith("/pros/{pro_id}") and route.method != "GET")
)


def test_openapi_says_which_routes_refuse_the_profiles_owner(app: FastAPI) -> None:
    paths = app.openapi()["paths"]
    said = {
        str(route)
        for route in ROUTES
        if "own_pro_profile_not_allowed"
        in paths[route.key[1]][route.method.lower()]["responses"]["403"]["description"]
    }

    assert said == {str(route) for route in CHANGES_A_PRO}
    assert len(said) == 3  # the decision, a document's review and the fee


@pytest.mark.parametrize("role", [UserRole.AGENT, UserRole.ADMIN])
@pytest.mark.parametrize("route", CHANGES_A_PRO, ids=str)
async def test_nobody_changes_their_own_pro_profile(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    outside: Outside,
    route: Route,
    role: UserRole,
) -> None:
    """A pro who became staff keeps their pro profile. The call is the one that works for
    everybody else who may make it; an agent holds every permission here."""
    scene = await seed(db_session)
    profile = await db_session.get_one(ProProfile, scene.ids["pro_id"])
    owner_id = profile.user_id
    await db_session.execute(update(User).where(User.id == owner_id).values(role=role))
    if role is UserRole.AGENT:
        await grant(db_session, owner_id, permissions=ALL_PERMISSIONS)
    await db_session.commit()
    rows, others = await fingerprint(db_session), outside.seen()

    response = await route.call(db_client, scene, headers_for(owner_id, role))

    assert (response.status_code, response.json()) == (403, OWN_PRO_PROFILE)
    assert changed(rows, await fingerprint(db_session)) == set()
    assert changed(others, outside.seen()) == set()


PRO_NOT_FOUND: Final = {"error": {"code": "pro_not_found", "message": "Pro not found."}}


@pytest.mark.parametrize("role", [UserRole.AGENT, UserRole.ADMIN])
async def test_nobody_assigns_a_request_to_their_own_pro_profile(
    db_client: httpx.AsyncClient, db_session: AsyncSession, outside: Outside, role: UserRole
) -> None:
    """The profile takes a request while its owner is a pro. Once they are staff nobody gives
    it one, the owner or a colleague, and the owner gives that same request to another
    eligible pro. An agent holds manage_requests and nothing else here."""
    scene = await seed(db_session)
    own, other = scene.world.pro, scene.world.other_pro
    await cover_with(db_session, scene.world, other)
    await db_session.commit()
    assign = BY_KEY["POST", f"{PREFIX}{REQUEST}/assign"]
    while_a_pro = await assign.call(db_client, scene, scene.world.admin.headers)
    assert while_a_pro.status_code == 200, while_a_pro.text
    await db_session.execute(update(User).where(User.id == own.id).values(role=role))
    if role is UserRole.AGENT:
        await grant(db_session, own.id, permissions=REQUESTS)
    await db_session.commit()
    headers = headers_for(own.id, role)
    to_their_own = replace(assign, where=FREE)
    to_another = replace(to_their_own, body=says(pro_id=str(other.profile_id)))
    rows, others = await fingerprint(db_session), outside.seen()

    refused = await to_their_own.call(db_client, scene, headers)

    # DECIDED by the Foreman on #907 (2026-12-24), not an oversight: this route keeps #82's
    # answer for an account that is no longer an active pro, 404 pro_not_found. It is not the
    # 403 own_pro_profile_not_allowed of the routes above.
    assert (refused.status_code, refused.json()) == (404, PRO_NOT_FOUND)
    assert changed(rows, await fingerprint(db_session)) == set()
    # A slot of the limit, as for anybody the permission lets in, and no job.
    assert changed(others, outside.seen()) == {LIMIT}

    # The account is what is refused, not who asks: a colleague gets the same answer.
    by_a_colleague = await to_their_own.call(db_client, scene, scene.world.admin.headers)
    assert (by_a_colleague.status_code, by_a_colleague.json()) == (404, PRO_NOT_FOUND)

    assigned = await to_another.call(db_client, scene, headers)

    assert assigned.status_code == 200, assigned.text
    assert changed(rows, await fingerprint(db_session)) == assign.writes
    assert changed(others, outside.seen()) == assign.outside


# --- an agent's whole panel --------------------------------------------------------------------


async def refused_routes(
    client: httpx.AsyncClient, scene: Scene, headers: dict[str, str]
) -> dict[str, str]:
    """The routes that refuse this staff member, by the error's code. Each is called once, one
    after the other: what a call changes can turn a later one into a 409, never into a 403."""
    refused = {}
    for route in ROUTES:
        response = await route.call(client, scene, headers)
        assert response.status_code < 500, (str(route), response.text)
        if response.status_code in (401, 403):
            refused[str(route)] = response.json()["error"]["code"]
    return refused


async def test_an_agent_with_no_permission_stored_is_left_the_open_routes(
    db_client: httpx.AsyncClient, db_session: AsyncSession, outside: Outside
) -> None:
    """The lock-out `scripts/agent_permissions.py check` looks for before the deploy: an agent
    made by the API of before #723 while its release was going out has no row."""
    scene = await seed(db_session)
    headers = await become(db_session, scene, agent_with(frozenset(), "none"))

    refused = await refused_routes(db_client, scene, headers)

    assert refused == {
        str(route): "forbidden" if route.needs is Who.ADMINS else "permission_required"
        for route in ROUTES
        if route.needs is not Who.ANY_STAFF
    }


async def test_a_new_agent_keeps_every_route_but_the_transfer(
    db_client: httpx.AsyncClient, db_session: AsyncSession, outside: Outside
) -> None:
    """With the permissions every new agent gets, the one route they had and lost is the job's
    transfer (financial_actions)."""
    scene = await seed(db_session)
    headers = await become(db_session, scene, agent_with(DEFAULT_AGENT_PERMISSIONS, "defaults"))

    refused = await refused_routes(db_client, scene, headers)

    assert refused == {
        "GET /jobs/{job_id}/transfer": "permission_required",
        **{str(route): "forbidden" for route in ROUTES if route.needs is Who.ADMINS},
    }


# --- the support conversations -----------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/support/chats",
        "/support/chats/summary",
        "/support/chats/{chat_id}/messages",
        "/support/chats/{chat_id}/read",
    ],
)
async def test_an_agent_without_support_chat_sees_nothing_of_a_conversation(
    db_client: httpx.AsyncClient, db_session: AsyncSession, outside: Outside, path: str
) -> None:
    """The four routes #735 left to this permission: no data, and no read marker, even in the
    conversation the agent is assigned to."""
    [route] = [
        route
        for route in ROUTES
        if route.path == path and route.method == ("POST" if path.endswith("/read") else "GET")
    ]
    scene = await seed(db_session)
    without = agent_with(ALL_PERMISSIONS - SUPPORT, "every other permission")
    reader = select(SupportChatRead).where(SupportChatRead.user_id == scene.world.agent.id)

    refused = await route.call(db_client, scene, await become(db_session, scene, without))
    left = (await db_session.scalars(reader)).all()
    served = await route.call(
        db_client, scene, await become(db_session, scene, agent_with(SUPPORT, "support_chat"))
    )

    assert (refused.status_code, refused.json()) == (403, PERMISSION_REQUIRED)
    assert left == []
    # The same call with the permission: the conversation, or the marker, was there to be given.
    assert served.status_code == 200, served.text
    if route.method == "POST":
        [marker] = (await db_session.scalars(reader)).all()
        assert marker.last_read_message_id == scene.ids["message_id"]
    elif path.endswith("/messages"):
        assert SUBJECT_BODY in served.text
    elif path.endswith("/summary"):
        assert served.json() == {"requested": 1, "unread_chats": 1}
    else:
        assert [item["id"] for item in served.json()["items"]] == [str(scene.ids["chat_id"])]


# --- read from the database on every request ---------------------------------------------------


@pytest.fixture
async def colleague(
    committed: Committed, committed_admin: dict[str, str]
) -> tuple[uuid.UUID, dict[str, str]]:
    """A committed agent with the defaults, and the one token used all along."""
    agent_id = await committed_agent(committed)
    return agent_id, headers_for(agent_id, UserRole.AGENT)


async def test_a_permission_taken_away_is_refused_at_the_very_next_request(
    committed: Committed,
    committed_admin: dict[str, str],
    colleague: tuple[uuid.UUID, dict[str, str]],
    outside: Outside,
) -> None:
    """Real commits, each request on a session and a connection of its own, one token: the
    permission is neither in the token nor kept in the process."""
    agent_id, headers = colleague
    client = committed.client
    toggle = f"{PREFIX}/agents/{agent_id}/permissions/manage_requests"

    async def queue() -> tuple[int, str | None]:
        response = await client.get(f"{PREFIX}/requests", headers=headers)
        error = response.json().get("error")
        return response.status_code, None if error is None else error["code"]

    seen = [await queue()]
    for granted in (False, True, False):
        turned = await client.put(toggle, json={"granted": granted}, headers=committed_admin)
        assert turned.status_code == 200, turned.text
        seen.append(await queue())

    served, refused = (200, None), (403, "permission_required")
    assert seen == [served, refused, served, refused]
    # Only that one was taken away.
    assert (await client.get(f"{PREFIX}/pros", headers=headers)).status_code == 200


async def test_a_permission_deleted_behind_the_api_is_refused_too(
    committed: Committed, colleague: tuple[uuid.UUID, dict[str, str]]
) -> None:
    """The row is the grant: whoever deletes it, the next request reads that it is gone."""
    agent_id, headers = colleague
    before = await committed.client.get(f"{PREFIX}/support/chats/summary", headers=headers)
    async with committed.sessions() as session:
        await session.execute(
            delete(StaffPermission).where(
                StaffPermission.user_id == agent_id,
                StaffPermission.permission == Permission.SUPPORT_CHAT,
            )
        )
        await session.commit()

    after = await committed.client.get(f"{PREFIX}/support/chats/summary", headers=headers)

    assert before.status_code == 200, before.text
    assert (after.status_code, after.json()) == (403, PERMISSION_REQUIRED)


async def test_a_deactivated_agent_is_refused_at_the_very_next_request(
    committed: Committed,
    committed_admin: dict[str, str],
    colleague: tuple[uuid.UUID, dict[str, str]],
    outside: Outside,
) -> None:
    agent_id, headers = colleague
    before = await committed.client.get(f"{PREFIX}/requests", headers=headers)
    off = await committed.client.post(
        f"{PREFIX}/agents/{agent_id}/deactivate", headers=committed_admin
    )

    after = await committed.client.get(f"{PREFIX}/requests", headers=headers)

    assert (before.status_code, off.status_code) == (200, 200)
    assert (after.status_code, after.json()) == (401, INVALID_TOKEN)


# --- the dependency ----------------------------------------------------------------------------


def test_require_permission_needs_a_permission() -> None:
    with pytest.raises(ValueError, match="at least one permission"):
        require_permission()


def test_the_same_permissions_are_the_same_dependency() -> None:
    """What makes FastAPI check a limit and its route once in a request."""
    one = require_permission(Permission.APPROVE_PROS, Permission.REVIEW_DOCUMENTS)
    other = require_permission(Permission.REVIEW_DOCUMENTS, Permission.APPROVE_PROS)

    assert one == other
    assert len({one, other, require_permission(Permission.APPROVE_PROS)}) == 2


async def test_a_refusal_is_logged_with_an_id_and_names_only(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    outside: Outside,
    caplog: pytest.LogCaptureFixture,
) -> None:
    scene = await seed(db_session)
    headers = await become(db_session, scene, agent_with(frozenset(), "none"))
    caplog.clear()

    with caplog.at_level(logging.DEBUG):
        await BY_KEY["GET", f"{PREFIX}/pros"].call(db_client, scene, headers)

    formatter = JsonFormatter()
    [line] = [
        json.loads(formatter.format(record))
        for record in caplog.records
        if record.name == "app.modules.staff.service"
    ]
    told: dict[str, Any] = {
        key: value for key, value in line.items() if key not in ("timestamp", "request_id")
    }
    assert told == {
        "level": "INFO",
        "logger": "app.modules.staff.service",
        "message": "staff_permission_refused",
        "staff_id": str(scene.world.agent.id),
        "any_of": ["approve_pros", "review_documents"],
    }
