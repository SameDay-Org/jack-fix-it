from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, Response, status

from app.errors import ErrorResponse
from app.middleware import NoStoreRoute
from app.modules.auth.dependencies import (
    AuthenticatedUser,
    CurrentUser,
    get_auth_service,
    get_password_reset_service,
    get_phone_service,
    limit_login,
    limit_logout,
    limit_password_change,
    limit_password_forgot,
    limit_password_reset,
    limit_phone_send,
    limit_phone_send_daily,
    limit_phone_verify,
    limit_refresh,
    limit_register,
)
from app.modules.auth.errors import PasswordLengthErrorResponse
from app.modules.auth.password_reset import PasswordResetService
from app.modules.auth.phone_service import PhoneVerificationService
from app.modules.auth.schemas import (
    AuthResponse,
    LoginRequest,
    MeUpdateRequest,
    PasswordChangeRequest,
    PasswordForgotRequest,
    PasswordResetRequest,
    PhoneSendRequest,
    PhoneVerifyRequest,
    RefreshTokenRequest,
    RegisterRequest,
)
from app.modules.auth.service import AuthService
from app.modules.users.schemas import UserOut

# No HTTP cache keeps an answer of these routes: tokens, or the caller's own account (#882).
router = APIRouter(prefix="/auth", tags=["auth"], route_class=NoStoreRoute)


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


_RATE_LIMITED: dict[int | str, dict[str, Any]] = {
    status.HTTP_429_TOO_MANY_REQUESTS: {
        **_error("rate_limited: too many requests from this client; retry later."),
        "headers": {
            "Retry-After": {
                "description": "Seconds until the current limit window ends.",
                "schema": {"type": "integer"},
            }
        },
    },
}


@router.post(
    "/register",
    dependencies=[Depends(limit_register)],
    status_code=status.HTTP_201_CREATED,
    response_model=AuthResponse,
    summary="Register",
    responses={
        status.HTTP_409_CONFLICT: _error("email_already_registered: the email is taken."),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: invalid email, role, locale, or password length."
        ),
        **_RATE_LIMITED,
    },
)
async def register(
    data: RegisterRequest, auth: Annotated[AuthService, Depends(get_auth_service)]
) -> AuthResponse:
    """Creates a customer or pro account and starts a session. Never creates staff accounts."""
    return await auth.register(data)


@router.post(
    "/login",
    dependencies=[Depends(limit_login)],
    response_model=AuthResponse,
    summary="Log in",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error("invalid_credentials: wrong email or password."),
        status.HTTP_403_FORBIDDEN: _error("account_suspended: the account is suspended."),
        **_RATE_LIMITED,
    },
)
async def login(
    data: LoginRequest, auth: Annotated[AuthService, Depends(get_auth_service)]
) -> AuthResponse:
    """Checks the email and password and starts a new session."""
    return await auth.login(data)


@router.post(
    "/refresh",
    dependencies=[Depends(limit_refresh)],
    response_model=AuthResponse,
    summary="Refresh the session",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error(
            "invalid_refresh_token: unknown, expired, revoked or reused refresh token, or the "
            "account is suspended."
        ),
        **_RATE_LIMITED,
    },
)
async def refresh(
    data: RefreshTokenRequest, auth: Annotated[AuthService, Depends(get_auth_service)]
) -> AuthResponse:
    """Spends the refresh token and returns a new access token and a new refresh token.

    Each refresh token works once. Presenting one that was already rotated is treated as theft:
    the whole session is revoked, including the newest token. Clients must therefore serialize
    refresh calls: of two concurrent calls with the same token, one succeeds and the other one
    ends the session.
    """
    return await auth.refresh(data.refresh_token)


@router.post(
    "/logout",
    dependencies=[Depends(limit_logout)],
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Log out",
    responses={
        status.HTTP_204_NO_CONTENT: {
            "description": "Always, whether the token was valid, unknown, expired or revoked."
        },
        **_RATE_LIMITED,
    },
)
async def logout(
    data: RefreshTokenRequest, auth: Annotated[AuthService, Depends(get_auth_service)]
) -> None:
    """Revokes the session the refresh token belongs to. No bearer token is needed.

    Always 204, so the endpoint cannot be used to test tokens. The session's access tokens stop
    working at once too: every bearer route refuses them with 401 invalid_token (#161).
    """
    await auth.logout(data.refresh_token)


@router.get(
    "/me",
    response_model=UserOut,
    summary="Current user",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error(
            "invalid_token: missing, invalid or expired access token, or its session ended "
            "(logout, password reset)."
        ),
    },
)
async def me(
    user: AuthenticatedUser, auth: Annotated[AuthService, Depends(get_auth_service)]
) -> UserOut:
    """The caller's own account, with the ID card fields (#250): the public code, the home
    city and state, the ID photo as a signed URL and the member-since date.

    One of the routes an account with a temporary password may call (#856): its
    `password_change_required` is then true, and every other route answers 403
    password_change_required until the password is changed."""
    return auth.present(user, auth.prepare_photo(user), await auth.terms_required(user))


@router.patch(
    "/me",
    response_model=UserOut,
    summary="Update the current user",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error(
            "invalid_token: missing, invalid or expired access token, or its session ended "
            "(logout, password reset)."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: an invalid or null name, an unsupported or null locale (only en "
            "and es), an unknown field, an empty body, one name while the other is not stored "
            "yet, or home_city without home_state (or the other way round). invalid_media: "
            "photo_key is not the caller's own profile_photo upload."
        ),
    },
)
async def update_me(
    data: MeUpdateRequest,
    user: CurrentUser,
    auth: Annotated[AuthService, Depends(get_auth_service)],
) -> UserOut:
    """Sets the caller's own first and last name (#165), home city and state, ID photo (#250)
    and app language (#218). Both names are required together while they are not stored;
    afterwards either may change alone. The city and the state are set together, or both
    cleared with null. The photo is the caller's own profile_photo upload key; for a pro
    without a public profile photo it becomes that photo too. The locale (en or es) is also
    the language of later pushes and emails. Nothing changes when any field is refused."""
    return await auth.update_me(user, data)


_UNAUTHORIZED = _error("invalid_token: missing, invalid or expired access token.")
_PHONE_INVALID = _error(
    "validation_error: not an E.164 number, a country code that is not allowed, or a "
    "malformed code."
)
_PHONE_UNAVAILABLE = _error("verification_unavailable: the SMS provider is unavailable.")


@router.post(
    "/phone/send",
    status_code=status.HTTP_202_ACCEPTED,
    response_class=Response,
    summary="Send a phone verification code",
    dependencies=[Depends(limit_phone_send), Depends(limit_phone_send_daily)],
    responses={
        status.HTTP_202_ACCEPTED: {"description": "Accepted; a code is on its way by SMS."},
        status.HTTP_401_UNAUTHORIZED: _UNAUTHORIZED,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: not an E.164 number, or a country code or number range that is "
            "not allowed."
        ),
        **_RATE_LIMITED,
        status.HTTP_503_SERVICE_UNAVAILABLE: _error(
            "verification_unavailable: the daily count of codes cannot be taken; nothing was "
            "sent, retry later."
        ),
    },
)
async def send_phone_code(
    data: PhoneSendRequest,
    user: CurrentUser,
    phones: Annotated[PhoneVerificationService, Depends(get_phone_service)],
    background: BackgroundTasks,
) -> None:
    """Sends a verification code by SMS to the number, for the signed-in user.

    Always 202 for a valid number, including one already verified by another account (then
    nothing is sent). The SMS provider is called after the response, so neither the answer,
    its timing nor a provider error tells whether a number is taken; a code that never
    arrives surfaces at verify as invalid_code.
    """
    if await phones.prepare_send(user, data.phone):
        background.add_task(phones.deliver_code, user.id, data.phone, user.locale)


@router.post(
    "/phone/verify",
    response_model=UserOut,
    summary="Verify the phone with the code",
    dependencies=[Depends(limit_phone_verify)],
    responses={
        status.HTTP_400_BAD_REQUEST: _error("invalid_code: wrong, expired or used code."),
        status.HTTP_401_UNAUTHORIZED: _UNAUTHORIZED,
        status.HTTP_409_CONFLICT: _error("phone_unavailable: the number is another account's."),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _PHONE_INVALID,
        status.HTTP_503_SERVICE_UNAVAILABLE: _PHONE_UNAVAILABLE,
        **_RATE_LIMITED,
    },
)
async def verify_phone(
    data: PhoneVerifyRequest,
    user: CurrentUser,
    phones: Annotated[PhoneVerificationService, Depends(get_phone_service)],
    auth: Annotated[AuthService, Depends(get_auth_service)],
) -> UserOut:
    """Checks the code and stores the number as the user's verified phone (idempotent)."""
    # The photo is signed first: it is the step that can fail, and it must not fail once the
    # verifier has consumed the code and the number is committed (#290). Verifying a number
    # never changes the photo, so the prepared one presents the verified account.
    photo = auth.prepare_photo(user)
    # Read first too: the role, which decides it, never changes here.
    terms_required = await auth.terms_required(user)
    return auth.present(
        await phones.verify_code(user, data.phone, data.code), photo, terms_required
    )


@router.post(
    "/password/change",
    response_model=AuthResponse,
    summary="Change my password",
    dependencies=[Depends(limit_password_change)],
    responses={
        status.HTTP_401_UNAUTHORIZED: _error(
            "invalid_token: missing, invalid or expired access token, or its session ended. "
            "invalid_credentials: the current password is wrong, or it is a temporary "
            "password that has expired (the same answer)."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "model": PasswordLengthErrorResponse,
            "description": (
                "validation_error: a missing or extra field, or the new password's length. For "
                "the length alone the error also says the limit: `min_length` (the server's "
                "minimum) when it is shorter, `max_length` (128) when it is longer. "
                "same_password: the new password is the current one."
            ),
        },
        **_RATE_LIMITED,
    },
)
async def change_password(
    data: PasswordChangeRequest,
    user: AuthenticatedUser,
    auth: Annotated[AuthService, Depends(get_auth_service)],
) -> AuthResponse:
    """Replaces the caller's password with one they chose, their current one checked.

    Every session of the account ends, this one included (its access token answers 401
    invalid_token from now on), and the response carries a new one. For an account with a
    temporary password (#856) this is the way out: afterwards `password_change_required` is
    false and every route answers again. Tries are limited per caller address and per
    account.
    """
    return await auth.change_password(user, data)


@router.post(
    "/password/forgot",
    status_code=status.HTTP_202_ACCEPTED,
    response_class=Response,
    summary="Ask for a password reset code",
    dependencies=[Depends(limit_password_forgot)],
    responses={
        status.HTTP_202_ACCEPTED: {
            "description": "Always, whether or not an account has this email."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error("validation_error: not an email address."),
        **_RATE_LIMITED,
    },
)
async def forgot_password(
    data: PasswordForgotRequest,
    resets: Annotated[PasswordResetService, Depends(get_password_reset_service)],
    background: BackgroundTasks,
) -> None:
    """Emails a 6-digit reset code to the account with this email, if it exists and is active.

    Always 202 with no body. The account lookup and the email happen after the response, so
    neither the answer nor its timing tells whether the email has an account. A new request
    replaces the previous code; a code that never arrives surfaces at reset as invalid_code.
    """
    background.add_task(resets.send_code, data.email)


@router.post(
    "/password/reset",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Reset the password with the code",
    dependencies=[Depends(limit_password_reset)],
    responses={
        status.HTTP_204_NO_CONTENT: {"description": "The password changed; all sessions ended."},
        status.HTTP_400_BAD_REQUEST: _error(
            "invalid_code: no code, expired, wrong, already used or out of tries, or no "
            "active account with this email."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: invalid email, a code that is not 6 digits, or password length."
        ),
        **_RATE_LIMITED,
    },
)
async def reset_password(
    data: PasswordResetRequest,
    resets: Annotated[PasswordResetService, Depends(get_password_reset_service)],
) -> None:
    """Sets a new password with the emailed code. No bearer token is needed.

    The code works once. A success revokes every refresh token of the account, so every
    session must log in again; access tokens already issued stop working when they expire.
    """
    await resets.reset(data.email, data.code, data.new_password)
