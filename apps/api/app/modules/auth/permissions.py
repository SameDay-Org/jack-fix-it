"""Who may call a route: every /v1 route makes exactly one auth decision (D4.4, #124).

- Public: listed in PUBLIC_ROUTES, with the reason. tests/test_route_permissions.py fails on any
  /v1 route that is neither listed nor takes the access token (get_current_user, which reads it
  through get_authenticated_user).
- Any signed-in user: `CurrentUser` (auth.dependencies).
- By role: `AppUser`, `PanelUser`, `CustomerUser`, `ProUser`, `AdminUser`, or
  `Depends(require_roles(...))` for another combination. A wrong role is 403: the role is the
  caller's own, not a secret.
- By owner: resources addressed by id call `ensure_owner`, which answers 404 to anyone else,
  so another user's resource is never revealed. Whether staff may see others' resources is a
  per-feature rule, never this helper's.
- A temporary password (#856): an account whose password an admin typed is refused by all of
  the above with 403 password_change_required (get_current_user, read from the account's row on
  each request) until its holder chooses their own. PASSWORD_CHANGE_ROUTES lists the only
  routes that take such an account; tests/test_password_change_gate.py calls every other one.
"""

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Final

from fastapi import Depends

from app.errors import ForbiddenError, NotFoundError
from app.modules.auth.dependencies import CurrentUser
from app.modules.users.types import UserAccount, UserRole

# (method, path) of the /v1 routes that need no access token.
PUBLIC_ROUTES: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        # Creating an account or starting a session cannot require one; both are rate-limited.
        ("POST", "/v1/auth/register"),
        ("POST", "/v1/auth/login"),
        # The refresh token in the body is the credential: the access token may have expired.
        ("POST", "/v1/auth/refresh"),
        ("POST", "/v1/auth/logout"),
        # Forgotten password: the caller has no session by definition; the emailed code is the
        # credential, and both routes are rate-limited per IP and per email.
        ("POST", "/v1/auth/password/forgot"),
        ("POST", "/v1/auth/password/reset"),
        # Stripe calls it without an account: the Stripe-Signature HMAC over the raw body, under
        # STRIPE_WEBHOOK_SECRET, is the credential (D7.3, #40).
        ("POST", "/v1/webhooks/stripe"),
        # The web app's server calls it for a showcase visitor, who has no account: its
        # X-JFI-Web-Key (WEB_SERVICE_KEY, compared in constant time) is the credential, and joins
        # are limited per visitor address and per email (#409, app.web_service).
        ("POST", "/v1/interest"),
        # A web visitor's request without an account (#86): the same credential, the web app's
        # server's X-JFI-Web-Key, checked before the body is read; limited per visitor address,
        # email and phone (app.web_service, web_requests.router).
        ("POST", "/v1/web/requests"),
        # Stripe's Connect endpoint sends the pros' account events without an account: the
        # Stripe-Signature HMAC over the raw body, under STRIPE_CONNECT_WEBHOOK_SECRET, is the
        # credential (#280).
        ("POST", "/v1/webhooks/stripe/connect"),
        # Resend calls it without an account when a mail is received: the Svix signature over
        # the raw body, under SUPPORT_INBOUND_WEBHOOK_SECRET, is the credential; a 404 while
        # SUPPORT_INBOUND_ENABLED is off; limited per caller address (#878).
        ("POST", "/v1/webhooks/resend/inbound"),
        # The catalog: the landing page and the request flow show categories and served areas
        # before anyone signs in. Read-only, active rows only, rate-limited per IP.
        ("GET", "/v1/categories"),
        ("GET", "/v1/service-areas"),
        # Served or not: the request flow and the landing page ask before login (#46).
        ("GET", "/v1/service-areas/check"),
        # Out of the served area, a web visitor joins the waitlist without an account; a valid
        # bearer, if sent, links the entry to the user. Rate-limited per IP and per contact.
        ("POST", "/v1/waitlist"),
        # Stripe sends the pro's browser here after onboarding (#39): a browser carries no
        # token. Static pages that link back to the app; they read nothing and echo nothing.
        ("GET", "/v1/payouts/onboarding/return"),
        ("GET", "/v1/payouts/onboarding/refresh"),
        # A signed-out app removes its own push token (#345): the sign-out's DELETE may not get
        # through, and no session is left to retry it with. The exact token, an unguessable
        # device secret the app sends only from that device, is the credential, and only its
        # one row can go. Rate-limited per IP; answers the same whether or not it was registered.
        ("POST", "/v1/devices/unregister"),
        # The public support form (#643): someone with no account, or who cannot sign in,
        # writes to the team. Rate-limited per visitor address and per email; answers only the
        # ticket's id, status and date.
        ("POST", "/v1/support/public-tickets"),
        # An invited agent has no password yet (#721): the one-time token from the invite email
        # (256 random bits, stored as a digest, single use, 72 hours) is the credential. One
        # refusal for every bad token; rate-limited per caller address.
        ("POST", "/v1/staff-invites/accept"),
    }
)


# (method, path) of the routes that take an access token and still answer an account that
# must change its password (#856): who is signed in, and the change itself. They depend on
# get_authenticated_user where every other route depends on get_current_user. With the two
# public routes that take the refresh token instead (POST /v1/auth/refresh and
# POST /v1/auth/logout, in PUBLIC_ROUTES), these are the four things such an account can do.
PASSWORD_CHANGE_ROUTES: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("GET", "/v1/auth/me"),
        ("POST", "/v1/auth/password/change"),
    }
)


def require_roles(*roles: UserRole) -> Callable[[UserAccount], Awaitable[UserAccount]]:
    """A dependency giving the current user when their role is one of `roles`, else 403."""
    if not roles:
        raise ValueError("require_roles needs at least one role")
    allowed = frozenset(roles)

    async def dependency(user: CurrentUser) -> UserAccount:
        if user.role not in allowed:
            raise ForbiddenError
        return user

    return dependency


# The mobile app's users, and the admin/BDC panel's ("agent e admin só acessam o painel").
AppUser = Annotated[UserAccount, Depends(require_roles(UserRole.CUSTOMER, UserRole.PRO))]
PanelUser = Annotated[UserAccount, Depends(require_roles(UserRole.AGENT, UserRole.ADMIN))]
CustomerUser = Annotated[UserAccount, Depends(require_roles(UserRole.CUSTOMER))]
ProUser = Annotated[UserAccount, Depends(require_roles(UserRole.PRO))]
AdminUser = Annotated[UserAccount, Depends(require_roles(UserRole.ADMIN))]


def ensure_owner(owner_id: uuid.UUID, user: UserAccount) -> None:
    """The default for resources addressed by id: 404 unless the caller owns it."""
    if owner_id != user.id:
        raise NotFoundError
