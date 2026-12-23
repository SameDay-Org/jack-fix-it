"""Error contract: every error response body is {"error": {"code": ..., "message": ...}}.
An error whose contract names more answers its own ErrorDetail subclass (AppError.detail):
members added beside the two, never a change to them.

Raise an AppError subclass for expected failures. Anything else becomes a generic 500 that
reveals nothing about the cause; the details go to the logs and Sentry. A database error's
details are its summary only (app/db_errors.py): its text can hold SQL literals.
"""

import logging
from collections.abc import Mapping
from http import HTTPStatus

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request

from app.db_errors import summary_of
from app.middleware import CACHE_CONTROL_HEADER, NO_STORE, REQUEST_ID_HEADER, is_no_store

logger = logging.getLogger(__name__)


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class AppError(Exception):
    """Base for expected errors. Subclasses set the status, a stable code and a safe message."""

    status_code: int = 500
    code: str = "internal_error"
    message: str = "Internal server error."
    # Extra response headers, e.g. WWW-Authenticate on a 401.
    headers: Mapping[str, str] | None = None

    def __init__(self, message: str | None = None) -> None:
        self.message = message or type(self).message
        super().__init__(self.message)

    def detail(self) -> ErrorDetail:
        """The `error` member of the response body: the code and the message. A subclass
        whose contract adds a member answers a subclass of ErrorDetail; a member that is
        None is left out of the body, so an addition shows only where it applies."""
        return ErrorDetail(code=self.code, message=self.message)


class BadRequestError(AppError):
    status_code = 400
    code = "bad_request"
    message = "The request is invalid."


class UnauthorizedError(AppError):
    status_code = 401
    code = "unauthorized"
    message = "Authentication is required."


class ForbiddenError(AppError):
    status_code = 403
    code = "forbidden"
    message = "You do not have access to this resource."


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"
    message = "Resource not found."


class PayloadTooLargeError(AppError):
    """A body past its cap: the app-wide HTTP_MAX_BODY_BYTES (#523) or a route's own."""

    status_code = 413
    code = "payload_too_large"
    message = "The body is too large."


class ConflictError(AppError):
    status_code = 409
    code = "conflict"
    message = "The request conflicts with the current state."


def error_response(
    status_code: int,
    code: str,
    message: str,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body = ErrorResponse(error=ErrorDetail(code=code, message=message))
    return JSONResponse(body.model_dump(), status_code=status_code, headers=headers)


async def _handle_app_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)  # noqa: S101 - registered for AppError only
    body = {"error": exc.detail().model_dump(exclude_none=True)}
    return JSONResponse(body, status_code=exc.status_code, headers=exc.headers)


async def _handle_http_exception(_: Request, exc: Exception) -> JSONResponse:
    """Framework errors (unknown route, wrong method). The detail text is not echoed."""
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101 - registered for it only
    try:
        phrase = HTTPStatus(exc.status_code).phrase
    except ValueError:
        phrase = "HTTP error"
    code = phrase.lower().replace(" ", "_")
    return error_response(exc.status_code, code, f"{phrase}.", headers=exc.headers)


async def _handle_validation_error(_: Request, __: Exception) -> JSONResponse:
    return error_response(422, "validation_error", "The request is invalid.")


async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    # Runs in Starlette's outermost middleware, after RequestIdMiddleware has finished,
    # so the request id is read from the request state instead of the context var.
    request_id: str | None = getattr(request.state, "request_id", None)
    summary = summary_of(exc)
    if summary is None:
        logger.error("unhandled_error", exc_info=exc, extra={"request_id": request_id})
    else:
        if summary.guard_table is not None:
            logger.warning(
                "status_guard_refused",
                extra={"table": summary.guard_table, "request_id": request_id},
            )
        logger.error("unhandled_error", extra={**summary.as_extra(), "request_id": request_id})
    headers = {REQUEST_ID_HEADER: request_id} if request_id else {}
    if is_no_store(request.scope):  # NoStoreMiddleware never sees this response
        headers[CACHE_CONTROL_HEADER] = NO_STORE
    return error_response(500, AppError.code, AppError.message, headers=headers)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(Exception, _handle_unexpected_error)
