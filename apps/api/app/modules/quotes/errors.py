from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

from app.errors import AppError, ErrorDetail


class NotQuotableError(AppError):
    """The caller's own dispatch can no longer be quoted: declined, expired, or its request
    closed (no longer finding a pro or with quotes ready)."""

    status_code = 409
    code = "not_quotable"
    message = "This opportunity can no longer be quoted."


class QuoteExistsError(AppError):
    """The pro already quoted this request; a quote is sent once (withdrawing is out of #50)."""

    status_code = 409
    code = "quote_exists"
    message = "You already sent a quote for this request."


class QuoteConflictDetail(ErrorDetail):
    """The `error` of a 409 when a pro sends a quote: the code, the message and, with
    `fee_rate_changed` alone, the rate now. With any other code the rate is absent from the
    body, never null: the schema says so too."""

    fee_rate_bps: int | SkipJsonSchema[None] = Field(
        default=None,
        examples=[1500],
        description="Only with `fee_rate_changed`: the platform's rate for the caller now, in "
        "basis points (1500 = 15%).",
    )


class QuoteConflictResponse(BaseModel):
    error: QuoteConflictDetail


class FeeRateChangedError(AppError):
    """The rate the app showed the pro (QuoteCreate.fee_rate_bps) is not the one their quote
    would be fixed at now (#884): they review it first. The error carries the rate now, never
    what changed it or who."""

    status_code = 409
    code = "fee_rate_changed"
    message = "Your platform fee changed. Review your quote before sending it."

    def __init__(self, fee_rate_bps: int) -> None:
        super().__init__()
        self.fee_rate_bps = fee_rate_bps

    def detail(self) -> ErrorDetail:
        return QuoteConflictDetail(
            code=self.code, message=self.message, fee_rate_bps=self.fee_rate_bps
        )


class QuoteOutOfBoundsError(AppError):
    """The amount or the duration is above the platform's cap (settings). The same body as any
    other validation error."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."


class QuoteNotAcceptableError(AppError):
    """The customer's quote cannot be accepted (#189): it is no longer an open offer (accepted
    elsewhere, rejected, expired, withdrawn, or past its expires_at), its pro can no longer be
    paid out (not approved, or payouts disabled), or the request is not open for acceptance."""

    status_code = 409
    code = "quote_not_acceptable"
    message = "This quote can no longer be accepted."
