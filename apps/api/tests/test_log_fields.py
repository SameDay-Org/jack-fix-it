"""The structured-field view of log records that leak checks search (#657, #620)."""

import logging
import sys

from tests.log_fields import log_fields, logged_text


def record(message: str = "event", **extra: object) -> logging.LogRecord:
    made = logging.LogRecord("app.test", logging.ERROR, __file__, 1, message, (), None)
    # The clock and the line hold digits a short value can match by chance.
    made.created = 1_767_225_600.00001  # 2026-01-01T00:00:00.000010+00:00
    made.lineno = 12_501
    for name, value in extra.items():
        setattr(made, name, value)
    return made


def test_the_clock_and_the_line_number_are_not_fields() -> None:
    text = logged_text([record()])

    assert "00001" not in text
    assert "12501" not in text
    assert "timestamp" not in log_fields(record())


def test_the_message_the_extras_and_the_exception_are_fields() -> None:
    try:
        raise ValueError("boom 9988")
    except ValueError:
        made = record("geocoding_failed", postcode="33301", request_id="req-7")
        made.exc_info = sys.exc_info()

    text = logged_text([made])

    assert "geocoding_failed" in text
    assert "33301" in text  # an extra
    assert "req-7" in text
    assert "9988" in text  # the exception text
    assert log_fields(made)["level"] == "ERROR"


def test_the_message_arguments_are_filled_in() -> None:
    made = logging.LogRecord("app.test", logging.INFO, __file__, 1, "paid %s", (4321,), None)

    assert "4321" in logged_text([made])
