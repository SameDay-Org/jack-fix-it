from app.errors import AppError


class InvalidActivityInputError(AppError):
    """A cursor that is not one of these lists': the same error a malformed field answers."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."


class InvalidActivityRangeError(AppError):
    """`from` after `to`."""

    status_code = 422
    code = "invalid_range"
    message = "The date range is invalid."
