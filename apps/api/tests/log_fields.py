"""What a log record carries, as its structured fields (#657, #620).

A leak check searches for a value (a tip amount, a postcode) in what was logged. Searching the
raw line is wrong: it holds the timestamp, `LogRecord.created`, `msecs`, `lineno` and the like,
whose digits match a short number a few times in a thousand, and the test then fails at random.
These helpers give only the fields the code chose to log: the message with its arguments, the
extras, the request id and the exception text. Never the clock and never a line number.
"""

import json
import logging
from collections.abc import Iterable

from app.observability import JsonFormatter

# Not a field the code chose: when and where the record was made.
_CLOCK_FIELDS = ("timestamp",)


def log_fields(record: logging.LogRecord) -> dict[str, object]:
    """The record as the JSON log line has it (message with its arguments filled in, level,
    logger, request id, extras, exception), without the timestamp."""
    fields: dict[str, object] = json.loads(JsonFormatter().format(record))
    for name in _CLOCK_FIELDS:
        fields.pop(name, None)
    return fields


def logged_text(records: Iterable[logging.LogRecord]) -> str:
    """Every record's fields as JSON text, one record per line: what a leak check searches."""
    return "\n".join(json.dumps(log_fields(record), default=str) for record in records)
