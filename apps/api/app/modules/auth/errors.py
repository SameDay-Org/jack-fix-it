from types import MappingProxyType

from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

from app.config import PASSWORD_MAX_LENGTH
from app.errors import (
    AppError,
    BadRequestError,
    ErrorDetail,
    ForbiddenError,
    UnauthorizedError,
)


class InvalidCredentialsError(UnauthorizedError):
    """Same body for an unknown email and a wrong password."""

    code = "invalid_credentials"
    message = "The email or password is incorrect."


class AccountSuspendedError(ForbiddenError):
    code = "account_suspended"
    message = "This account is suspended."


class InvalidTokenError(UnauthorizedError):
    code = "invalid_token"
    message = "The access token is missing, invalid or expired."
    headers = MappingProxyType({"WWW-Authenticate": "Bearer"})


class InvalidRefreshTokenError(UnauthorizedError):
    """Same body for an unknown, expired, revoked, reused or malformed refresh token.

    No WWW-Authenticate: the refresh token is sent in the body, not as a bearer credential.
    """

    code = "invalid_refresh_token"
    message = "The refresh token is invalid or expired."


class PasswordTooShortError(AppError):
    """PASSWORD_MIN_LENGTH is a setting, so it is checked after schema validation."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."


class PasswordLengthDetail(ErrorDetail):
    """The `error` of a 422 for a NEW password outside the length rule (#856): the code
    and the message of every invalid request, and the limit that was broken, so an app
    can say it. One of the two, never both; no other 422 carries either. A limit that does
    not apply is absent from the body, never null: the schema says so too."""

    min_length: int | SkipJsonSchema[None] = Field(
        default=None,
        description="Only when the new password is shorter than the server's minimum "
        "(setting PASSWORD_MIN_LENGTH): that minimum.",
    )
    max_length: int | SkipJsonSchema[None] = Field(
        default=None,
        description="Only when the new password is longer than the maximum: that maximum "
        f"({PASSWORD_MAX_LENGTH}).",
    )


class PasswordLengthErrorResponse(BaseModel):
    error: PasswordLengthDetail


class PasswordLengthError(AppError):
    """A new password shorter than the minimum or longer than the maximum, on the routes
    of #856: the change of password, and an admin's temporary password (created, set, or
    given with a reactivation, #885).
    The 422 validation_error of PasswordTooShortError, unchanged in its code and its
    message, with the broken limit beside them (`error.min_length` or
    `error.max_length`). Registration, the emailed reset and the invite keep the plain
    PasswordTooShortError: their bodies are what the apps in use already read."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."

    def __init__(self, *, min_length: int | None = None, max_length: int | None = None) -> None:
        super().__init__()
        self.min_length = min_length
        self.max_length = max_length

    def detail(self) -> ErrorDetail:
        return PasswordLengthDetail(
            code=self.code,
            message=self.message,
            min_length=self.min_length,
            max_length=self.max_length,
        )


class InvalidPasswordTextError(AppError):
    """A new password with no UTF-8 form, which the hasher cannot encode: JSON can carry a
    lone surrogate, half of an emoji's code (#882)."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."


def check_new_password_length(password: str, min_length: int) -> None:
    """The registration's length rule, for a new password on the routes of PasswordLengthError:
    `min_length` (the setting, read by the caller) to PASSWORD_MAX_LENGTH characters.
    Checked by the service, not the schema, so that the refusal can name the limit; it
    runs before the password is hashed or compared with anything. Text with no UTF-8 form is
    refused before its length is looked at, with the plain 422, as a schema that checks a
    length refuses it."""
    try:
        password.encode()
    except UnicodeEncodeError:
        raise InvalidPasswordTextError from None
    if len(password) < min_length:
        raise PasswordLengthError(min_length=min_length)
    if len(password) > PASSWORD_MAX_LENGTH:
        raise PasswordLengthError(max_length=PASSWORD_MAX_LENGTH)


class PasswordChangeRequiredError(ForbiddenError):
    """The account's password is a temporary one an admin typed (#856): until its holder
    chooses their own, every authenticated route but the ones in
    permissions.PASSWORD_CHANGE_ROUTES answers this. 403, not 401: the session is fine, and
    an app must not read it as signed out."""

    code = "password_change_required"
    message = "Choose your own password to continue."


class SamePasswordError(AppError):
    """The new password is the current one: a change that changes nothing (#856), or a
    reactivation that would bring the account's password back (#885)."""

    status_code = 422
    code = "same_password"
    message = "The new password must be different from the current one."


class InvalidPhoneNumberError(AppError):
    """A phone outside the allowed country codes, or one Twilio cannot send to."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."


class InvalidCodeError(BadRequestError):
    """Same body for a wrong, expired or already used code."""

    code = "invalid_code"
    message = "The code is incorrect or has expired."


class VerificationUnavailableError(AppError):
    status_code = 503
    code = "verification_unavailable"
    message = "Phone verification is unavailable right now. Try again later."
