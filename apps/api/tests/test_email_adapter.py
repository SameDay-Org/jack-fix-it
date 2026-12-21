"""ResendEmailSender against httpx.MockTransport: never calls Resend (#27)."""

import json
import logging
from collections.abc import Callable

import httpx
import pytest

from app.integrations.email import (
    RESEND_EMAILS_URL,
    RESEND_ERRORS,
    EmailRefusedError,
    EmailUnavailableError,
    ResendEmailSender,
)
from app.observability import JsonFormatter
from tests.conftest import TEST_EMAIL_SETTINGS, make_settings

API_KEY = "re_test_key_not_real"
SENDER = "John Got It <no-reply@example.invalid>"
TO = "ana.probe@example.com"
SUBJECT = "Probe subject 4821"
TEXT = "Probe text 482915"
HTML = "<p>Probe html 482915</p>"

Handler = Callable[[httpx.Request], httpx.Response]


def sender(handler: Handler) -> ResendEmailSender:
    return ResendEmailSender(
        api_key=API_KEY,
        sender=SENDER,
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
    )


async def send(handler: Handler) -> None:
    await sender(handler).send(TO, SUBJECT, TEXT, HTML)


async def test_posts_to_resend_with_bearer() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": "4ef9a417-02e9-4d39-ad75-9611e0fcc33c"})

    await send(handler)

    [request] = requests
    assert request.method == "POST"
    assert str(request.url) == RESEND_EMAILS_URL
    assert request.headers["Authorization"] == f"Bearer {API_KEY}"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.content) == {
        "from": SENDER,
        "to": [TO],
        "subject": SUBJECT,
        "text": TEXT,
        "html": HTML,
    }


def test_from_settings_requires_key_and_sender() -> None:
    assert isinstance(
        ResendEmailSender.from_settings(make_settings(**TEST_EMAIL_SETTINGS)), ResendEmailSender
    )
    for missing in ("resend_api_key", "email_from"):
        settings = make_settings(**{**TEST_EMAIL_SETTINGS, missing: None})
        with pytest.raises(RuntimeError, match="RESEND_API_KEY"):
            ResendEmailSender.from_settings(settings)


def raise_error(error: Exception) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    return handler


FAILURES: list[tuple[str, Handler]] = [
    ("timeout", raise_error(httpx.ReadTimeout("timed out"))),
    ("connect_error", raise_error(httpx.ConnectError("unreachable"))),
    ("500", lambda request: httpx.Response(500, json={"message": f"failed for {TO}"})),
    ("503", lambda request: httpx.Response(503, text="unavailable")),
    # Resend refuses the message: a bad key, an unverified domain, invalid input.
    ("401", lambda request: httpx.Response(401, json={"message": "API key is invalid"})),
    ("422", lambda request: httpx.Response(422, json={"message": f"Invalid `to`: {TO}"})),
]


@pytest.mark.parametrize(
    "handler", [handler for _, handler in FAILURES], ids=[n for n, _ in FAILURES]
)
async def test_timeout_and_5xx_raise_typed_error(handler: Handler) -> None:
    with pytest.raises(EmailUnavailableError) as error:
        await send(handler)

    # Nothing of the message rides on the exception either.
    assert str(error.value) == ""
    assert error.value.__cause__ is None


# Resend's documented error responses (https://resend.com/docs/api-reference/errors and the
# idempotency-keys page, read 2026-12-21): (status, name, whether it PROVES the message of this
# request was not accepted). Written out here on purpose, not derived from RESEND_ERRORS.
DOCUMENTED_ERRORS: list[tuple[int, str, bool]] = [
    (400, "invalid_idempotency_key", True),
    (400, "validation_error", True),
    (401, "missing_api_key", True),
    (401, "restricted_api_key", True),
    (401, "validation_error", True),
    (403, "email_above_quota", False),
    (403, "invalid_permission", True),
    (403, "restricted_api_key", True),
    (403, "suspended_api_key", True),
    (403, "validation_error", True),
    (404, "not_found", True),
    (405, "method_not_allowed", True),
    (409, "concurrent_idempotent_requests", False),  # another request with the key is running
    (409, "invalid_idempotent_request", False),  # the key was used, with another payload
    (409, "forge_not_enabled", False),
    (409, "resource_in_use", False),
    (409, "resource_locked", False),
    (422, "forge_unavailable", False),
    (422, "invalid_attachment", True),
    (422, "invalid_parameter", True),
    (422, "missing_required_field", True),
    (422, "missing_required_parameter", True),
    (422, "return_path_unavailable", False),
    (429, "daily_quota_exceeded", True),
    (429, "daily_search_quota_exceeded", False),
    (429, "monthly_quota_exceeded", True),
    (429, "rate_limit_exceeded", True),
    (429, "run_quota_exceeded", False),
    (500, "application_error", False),
    (500, "internal_server_error", False),
    (503, "dns_lookup_failed", False),
    (503, "service_unavailable", False),
]


async def error_raised(response: httpx.Response) -> EmailUnavailableError:
    with pytest.raises(EmailUnavailableError) as error:
        await send(lambda request: response)
    return error.value


@pytest.mark.parametrize(
    ("status", "name", "refused"),
    DOCUMENTED_ERRORS,
    ids=[f"{status}-{name}" for status, name, _ in DOCUMENTED_ERRORS],
)
async def test_only_a_documented_4xx_that_proves_non_acceptance_is_a_refusal(
    status: int, name: str, refused: bool
) -> None:
    """#797 B4: a 409 idempotency answer, a 5xx and every name that does not prove the message
    was not accepted are unknown (a plain EmailUnavailableError), never a certain refusal."""
    error = await error_raised(httpx.Response(status, json={"name": name, "message": "x"}))

    assert isinstance(error, EmailRefusedError) is refused


def test_the_code_table_is_the_documented_one() -> None:
    assert {(status, name): refused for status, name, refused in DOCUMENTED_ERRORS} == RESEND_ERRORS


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(422, text="not json"),
        httpx.Response(422, json=["validation_error"]),
        httpx.Response(422, json={"message": "no name"}),
        httpx.Response(422, json={"name": 422}),
        httpx.Response(422, json={"name": "a_name_resend_never_documented"}),
        httpx.Response(408, json={"name": "validation_error"}),  # a 4xx, but not a send's answer
        httpx.Response(500, json={"name": "validation_error"}),  # a refusal name, a server status
        httpx.Response(502, text=""),
        httpx.Response(409, json={"name": "validation_error"}),
    ],
    ids=[
        "not_json",
        "json_list",
        "no_name",
        "name_not_text",
        "unlisted_name",
        "408",
        "refusal_name_on_5xx",
        "502",
        "refusal_name_on_409",
    ],
)
async def test_an_answer_that_cannot_prove_non_acceptance_is_unknown(
    response: httpx.Response,
) -> None:
    error = await error_raised(response)

    assert not isinstance(error, EmailRefusedError)


@pytest.mark.parametrize(
    "handler", [handler for _, handler in FAILURES], ids=[n for n, _ in FAILURES]
)
async def test_logs_no_address_or_body(handler: Handler, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG), pytest.raises(EmailUnavailableError):
        await send(handler)

    formatter = JsonFormatter()
    output = "\n".join(formatter.format(record) for record in caplog.records)
    assert caplog.records
    for secret in (TO, "ana.probe", SUBJECT, TEXT, HTML, "482915", API_KEY, "failed for"):
        assert secret not in output
