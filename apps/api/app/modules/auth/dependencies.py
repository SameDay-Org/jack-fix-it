"""FastAPI dependencies for auth. Protect a route with `Depends(get_current_user)`."""

import asyncio
import logging
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.config import Settings, get_app_settings
from app.db import get_session
from app.integrations.email import EmailSender, get_email_sender
from app.integrations.sms_verify import PhoneVerifier, get_phone_verifier
from app.integrations.storage import StorageProvider, get_storage_provider
from app.modules.auth.errors import (
    InvalidTokenError,
    PasswordChangeRequiredError,
    VerificationUnavailableError,
)
from app.modules.auth.password_reset import (
    PasswordResetConfig,
    PasswordResetService,
    ResetCodeStore,
    get_reset_code_store,
)
from app.modules.auth.phone_service import PhoneVerificationService
from app.modules.auth.schemas import (
    LoginRequest,
    PasswordForgotRequest,
    PasswordResetRequest,
    PhoneSendRequest,
    PhoneVerifyRequest,
)
from app.modules.auth.service import AuthConfig, AuthService, authenticate_access_token
from app.modules.terms.service import TermsConfig, TermsService
from app.modules.users.service import UserService
from app.modules.users.types import UserAccount
from app.rate_limit import (
    IdentifierHasher,
    RateLimitedError,
    RateLimiter,
    enforce_limit,
    get_identifier_hasher,
    get_rate_limiter,
)
from app.web_service import caller_ip, limit_per_caller_ip

# auto_error=False: a missing or non-Bearer header becomes our 401 invalid_token, not FastAPI's.
_bearer = HTTPBearer(auto_error=False, bearerFormat="JWT")

logger = logging.getLogger(__name__)


def get_auth_config(settings: Annotated[Settings, Depends(get_app_settings)]) -> AuthConfig:
    return AuthConfig.from_settings(settings)


def get_user_service(session: Annotated[AsyncSession, Depends(get_session)]) -> UserService:
    return UserService(session)


def get_auth_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    users: Annotated[UserService, Depends(get_user_service)],
    config: Annotated[AuthConfig, Depends(get_auth_config)],
    storage: Annotated[StorageProvider, Depends(get_storage_provider)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthService:
    terms = TermsService(session, TermsConfig.from_settings(settings))
    return AuthService(session, users, config, storage, terms)


async def get_authenticated_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    session: Annotated[AsyncSession, Depends(get_session)],
    users: Annotated[UserService, Depends(get_user_service)],
    config: Annotated[AuthConfig, Depends(get_auth_config)],
) -> UserAccount:
    """The active user of `Authorization: Bearer <access token>` whose session is still open,
    or 401 invalid_token: the account as its row holds it on this very request.

    It says who is calling, not what they may do: an account whose password is still a
    temporary one (#856) passes. Only the routes such an account may call take it directly
    (permissions.PASSWORD_CHANGE_ROUTES, which a test holds to the routes that do); every other
    route takes get_current_user."""
    if credentials is None:
        raise InvalidTokenError
    return await authenticate_access_token(
        credentials.credentials, session=session, users=users, config=config
    )


AuthenticatedUser = Annotated[UserAccount, Depends(get_authenticated_user)]


async def get_current_user(user: AuthenticatedUser) -> UserAccount:
    """The authenticated user, for every route (directly, or through a role alias of
    permissions): 401 invalid_token as get_authenticated_user, and 403
    password_change_required while the account's password is a temporary one an admin typed
    (#856). That is decided by the account's row as this request read it, never by the
    token: an admin's new temporary password is in force at the agent's next request,
    whatever token they hold, and choosing a password lifts it at once."""
    if user.must_change_password:
        raise PasswordChangeRequiredError
    return user


CurrentUser = Annotated[UserAccount, Depends(get_current_user)]


async def get_optional_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    session: Annotated[AsyncSession, Depends(get_session)],
    users: Annotated[UserService, Depends(get_user_service)],
    config: Annotated[AuthConfig, Depends(get_auth_config)],
) -> UserAccount | None:
    """For public routes that use the caller when known: the active user of a valid bearer
    token, else None. Never a 401: a missing, expired or invalid token, or one whose session was
    revoked, is simply anonymous. So is an account that must change its password (#856): a
    public route answers it as it answers anyone, and never acts in its name."""
    if credentials is None:
        return None
    try:
        user = await authenticate_access_token(
            credentials.credentials, session=session, users=users, config=config
        )
    except InvalidTokenError:
        return None
    return None if user.must_change_password else user


OptionalUser = Annotated[UserAccount | None, Depends(get_optional_user)]


# Rate limits on the unauthenticated routes (D4.4, #28): register and login run Argon2.
# Counted by caller_ip (#530): the admin panel's calls come from the web's server, which
# forwards each visitor's address behind its key.
limit_register = limit_per_caller_ip("auth_register")
limit_login_per_ip = limit_per_caller_ip("auth_login")
limit_refresh = limit_per_caller_ip("auth_refresh")
limit_logout = limit_per_caller_ip("auth_logout")
limit_password_change_per_ip = limit_per_caller_ip("auth_password_change")


async def limit_password_change(
    _: Annotated[None, Depends(limit_password_change_per_ip)],
    user: AuthenticatedUser,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """A change of password checks the current one (#856): the per-IP limit first, then as
    many tries per account per window as a login gets per email (LOGIN_RATE_LIMIT_PER_EMAIL).
    Every try counts, the right one included."""
    await enforce_limit(
        limiter,
        "auth_password_change_user",
        str(user.id),
        limit=settings.login_rate_limit_per_email,
        window_seconds=settings.auth_rate_limit_window_seconds,
        timeout_seconds=settings.rate_limit_timeout_seconds,
    )


async def limit_login(
    # Same name and model as the login route's body, so FastAPI parses the body once.
    data: LoginRequest,
    _: Annotated[None, Depends(limit_login_per_ip)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    hasher: Annotated[IdentifierHasher, Depends(get_identifier_hasher)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """Login: the per-IP limit first, then the per-email one (the email normalized, hashed)."""
    await enforce_limit(
        limiter,
        "auth_login_email",
        hasher(data.email),
        limit=settings.login_rate_limit_per_email,
        window_seconds=settings.auth_rate_limit_window_seconds,
        timeout_seconds=settings.rate_limit_timeout_seconds,
    )


def get_phone_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    users: Annotated[UserService, Depends(get_user_service)],
    verifier: Annotated[PhoneVerifier, Depends(get_phone_verifier)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> PhoneVerificationService:
    return PhoneVerificationService(
        session,
        users,
        verifier,
        settings.phone_allowed_country_codes,
        settings.phone_excluded_prefixes,
    )


async def _limit_phone(
    limiter: RateLimiter,
    hasher: IdentifierHasher,
    settings: Settings,
    scope: str,
    user: UserAccount,
    phone: str,
    limit: int,
) -> None:
    """Per user first, then per phone; the number enters the key only as a keyed hash."""
    for kind, identifier in (("user", str(user.id)), ("phone", hasher(phone))):
        await enforce_limit(
            limiter,
            f"{scope}_{kind}",
            identifier,
            limit=limit,
            window_seconds=settings.auth_rate_limit_window_seconds,
            timeout_seconds=settings.rate_limit_timeout_seconds,
        )


async def limit_phone_send(
    # Same names and models as the route's, so FastAPI resolves them once.
    data: PhoneSendRequest,
    user: CurrentUser,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    hasher: Annotated[IdentifierHasher, Depends(get_identifier_hasher)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    await _limit_phone(
        limiter, hasher, settings, "phone_send", user, data.phone, settings.phone_otp_send_limit
    )


async def limit_phone_send_daily(
    data: PhoneSendRequest,
    user: CurrentUser,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    hasher: Annotated[IdentifierHasher, Depends(get_identifier_hasher)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """The daily budgets of codes sent (#526): per user, per number and per number range (the
    first PHONE_OTP_PREFIX_LENGTH characters: SMS pumping rotates through one range), each
    per PHONE_OTP_SEND_DAILY_WINDOW_SECONDS. Numbers enter the keys only as keyed hashes.
    Fails closed, unlike the per-minute limits: when a count cannot be taken, nothing is sent
    (503 verification_unavailable)."""
    prefix = data.phone[: settings.phone_otp_prefix_length]
    budgets = (
        ("phone_send_daily_user", str(user.id), settings.phone_otp_send_daily_limit),
        ("phone_send_daily_phone", hasher(data.phone), settings.phone_otp_send_daily_limit),
        ("phone_send_daily_prefix", hasher(prefix), settings.phone_otp_send_daily_prefix_limit),
    )
    for scope, identifier, limit in budgets:
        try:
            async with asyncio.timeout(settings.rate_limit_timeout_seconds):
                result = await limiter.hit(
                    scope,
                    identifier,
                    limit=limit,
                    window_seconds=settings.phone_otp_send_daily_window_seconds,
                )
        except (RedisError, OSError):  # OSError includes TimeoutError
            logger.error("phone_send_daily_unavailable", extra={"user_id": str(user.id)})
            raise VerificationUnavailableError from None
        if not result.allowed:
            logger.warning(
                "phone_send_daily_cap_reached", extra={"user_id": str(user.id), "scope": scope}
            )
            raise RateLimitedError(result.retry_after_seconds)


async def limit_phone_verify(
    data: PhoneVerifyRequest,
    user: CurrentUser,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    hasher: Annotated[IdentifierHasher, Depends(get_identifier_hasher)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    await _limit_phone(
        limiter, hasher, settings, "phone_check", user, data.phone, settings.phone_otp_check_limit
    )


def get_password_reset_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    users: Annotated[UserService, Depends(get_user_service)],
    store: Annotated[ResetCodeStore, Depends(get_reset_code_store)],
    sender: Annotated[EmailSender, Depends(get_email_sender)],
    hasher: Annotated[IdentifierHasher, Depends(get_identifier_hasher)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> PasswordResetService:
    return PasswordResetService(
        session,
        users,
        store,
        sender,
        hasher,
        limiter,
        PasswordResetConfig.from_settings(settings),
    )


async def _limit_password(
    request: Request,
    limiter: RateLimiter,
    hasher: IdentifierHasher,
    settings: Settings,
    scope: str,
    email: str,
) -> None:
    """Per IP first, then per email; the address enters the key only as a keyed hash."""
    for kind, identifier in (("ip", caller_ip(request, settings)), ("email", hasher(email))):
        await enforce_limit(
            limiter,
            f"{scope}_{kind}",
            identifier,
            limit=settings.password_reset_request_limit,
            window_seconds=settings.auth_rate_limit_window_seconds,
            timeout_seconds=settings.rate_limit_timeout_seconds,
        )


async def limit_password_forgot(
    # Same name and model as the route's body, so FastAPI parses the body once.
    data: PasswordForgotRequest,
    request: Request,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    hasher: Annotated[IdentifierHasher, Depends(get_identifier_hasher)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    await _limit_password(request, limiter, hasher, settings, "password_forgot", data.email)


async def limit_password_reset(
    data: PasswordResetRequest,
    request: Request,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    hasher: Annotated[IdentifierHasher, Depends(get_identifier_hasher)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    await _limit_password(request, limiter, hasher, settings, "password_reset", data.email)
