"""Shared test helpers."""

import gc
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
from typing import Final

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, PendingRollbackError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.observability import JsonFormatter

_SET_STATUS_WRITER: Final = text("SELECT set_config('app.status_writer', :value, true)")
# The fixtures' wildcard token: the trigger accepts it only in a database whose setting
# app.status_writer_fixtures is 'on', which conftest sets on the test database alone.
FIXTURES_TOKEN: Final = "fixtures"
# REVIEW_PUBLISH_AFTER_DAYS at its default, for services built by hand in tests (#78).
REVIEW_PUBLISH_AFTER: Final = timedelta(
    days=Settings.model_fields["review_publish_after_days"].default
)
_IN_FAILED_TRANSACTION: Final = "25P02"
# Hex digits as letters: a fixture slug stays unique with no digit in it that a leak check
# could read as part of the number it looks for (#283).
_DIGITS_AS_LETTERS: Final = str.maketrans("0123456789", "ghijklmnop")
# An ISO-8601 instant as the API, the logs and Sentry write it.
_CLOCK: Final = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?"
)
# A uuid as str(uuid.UUID) writes it.
_UUID: Final = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
# The random ids that say what they are, wherever they sit (#815, #827), each as a whole token
# (no letter, digit or underscore glued to it): a uuid (row ids, tip ids) and a Stripe id of the
# prefixes the fakes use, which add random hex to it (pi_probe273a2<hex>, tr_probe68<n><hex>).
_SELF_IDENTIFYING_ID: Final = re.compile(
    r"(?<![0-9A-Za-z_])(?:"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|(?:acct|ch|cus|cuss|ek|evt|pi|pm|re|req|seti|tr)_[0-9A-Za-z_]+"
    r")(?![0-9A-Za-z_])"
)


def json_fields(value: object) -> list[str]:
    """Every key and every scalar of a parsed JSON value as text, at any depth: dict keys and
    values, list and tuple items. A leak can sit in a key as well as in a value (#389)."""
    if isinstance(value, dict):
        return [field for key, item in value.items() for field in (str(key), *json_fields(item))]
    if isinstance(value, list | tuple):
        return [field for item in value for field in json_fields(item)]
    return [str(value)]


def masked_fields(value: object) -> list[str]:
    """json_fields with each uuid and ISO instant in them masked: where a leak check searches
    for a short needle, a 4-digit code or a coordinate, that a random id's or a clock's digits
    spell by chance (a job id holding 0427, a time reading 12:00:26.1234) (#387). The needle
    written into any other text, or as a key, still shows."""
    return [_CLOCK.sub("<instant>", _UUID.sub("<uuid>", field)) for field in json_fields(value)]


def fields_holding(needle: str, value: object) -> list[str]:
    """The masked fields of a parsed JSON value that hold `needle`: [] when it leaks nowhere."""
    return [field for field in masked_fields(value) if needle in field]


def log_fields(records: list[logging.LogRecord]) -> list[str]:
    """Each record as JsonFormatter ships it, keys and values, and its message, masked as
    masked_fields does: a log line's time can read 12:00:26.1234, which spells a needle (#387)."""
    formatter = JsonFormatter()
    return masked_fields(
        [[json.loads(formatter.format(record)), record.getMessage()] for record in records]
    )


def without_random_ids(text: str, ignore: Iterable[str] = ()) -> str:
    """`text` with each id it is known to carry replaced by `<id>`, each as a whole token (no
    letter, digit or underscore glued to it): every exact string in `ignore` (an id the test
    itself knows: a request id read from the response, a job id it made), then every uuid and
    fake Stripe id. Nothing else is taken out: hex, JSON and key names are all data (#827)."""
    if isinstance(ignore, str):
        raise TypeError("ignore takes a list of exact ids, not one string")
    for known in ignore:
        if not known:
            raise ValueError("an empty ignore entry names no id")
        text = re.sub(rf"(?<![0-9A-Za-z_]){re.escape(known)}(?![0-9A-Za-z_])", "<id>", text)
    return _SELF_IDENTIFYING_ID.sub("<id>", text)


def mentions_number(text: str, number: int | str, *, ignore: Iterable[str] = ()) -> bool:
    """Whether `text` (a log line, a response body, any text) carries `number`: its digits with no
    digit on either side (amount=1250, amount=1250USD, /amount-1250, USD1250, -1250, 1250.5).

    The text is read as it is, never parsed (#815, #827). Only ids are taken out first
    (without_random_ids): uuids and fake Stripe ids, and the exact ids in `ignore`. A random hex
    id (a request, event, trace or span id) is counted unless the test passes it in `ignore`.
    So the number is found at any length, under any key, and as many times as it is written. A
    longer number (12500, 11250) is another number, and so is a microsecond fraction that holds
    it (.987650). A string is a number written with its leading zeros, as a ZIP is ("00001")."""
    needle = re.compile(rf"(?<!\d){re.escape(str(number))}(?!\d)")
    return needle.search(without_random_ids(text, ignore)) is not None


# Timed runs per measurement: a busy test machine can stall one run; backtracking would make
# every run slow (#196).
TIMED_RUNS: Final = 3


def letter_tag(length: int = 8) -> str:
    """A random tag of lowercase letters, for unique fixture slugs (#283)."""
    return uuid.uuid4().hex[:length].translate(_DIGITS_AS_LETTERS)


@contextmanager
def gc_paused() -> Iterator[None]:
    """The cyclic garbage collector off inside the block, and back to its previous state after,
    even when the block raises. A full collection walks every live object of the test process
    (over a million late in the suite) and took up to 0.86 s on CI: when it fires inside a timed
    call, it measures the suite's heap, not the code under test (#194)."""
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def seconds_without_gc(
    work: Callable[[], object], *, clock: Callable[[], float] = time.perf_counter
) -> float:
    """Seconds of work() on clock (the wall clock by default) with the collector paused
    (gc_paused). Backtracking still shows: the code itself runs slowly. clock is a seam for
    test_helpers.py, which scripts the readings instead of sleeping, and lets the floor budget
    of test_redaction.py read this thread's CPU time (#300)."""
    with gc_paused():
        started = clock()
        work()
        return clock() - started


async def async_seconds_without_gc(
    work: Callable[[], Awaitable[object]], *, clock: Callable[[], float] = time.perf_counter
) -> float:
    """seconds_without_gc for a coroutine: the collector is paused for the timed await only."""
    with gc_paused():
        started = clock()
        await work()
        return clock() - started


def best_seconds_without_gc(
    work: Callable[[], object], *, clock: Callable[[], float] = time.perf_counter
) -> float:
    """The fastest of TIMED_RUNS runs of work(), each timed by seconds_without_gc. One stalled
    run cannot fail a limit; a regression that slows every run still does."""
    return min(seconds_without_gc(work, clock=clock) for _ in range(TIMED_RUNS))


async def async_best_seconds_without_gc(
    work: Callable[[], Awaitable[object]], *, clock: Callable[[], float] = time.perf_counter
) -> float:
    """best_seconds_without_gc for a coroutine."""
    return min([await async_seconds_without_gc(work, clock=clock) for _ in range(TIMED_RUNS)])


@asynccontextmanager
async def as_status_writer(session: AsyncSession) -> AsyncIterator[None]:
    """Test fixtures only: lets the block write any request or job status past the database
    guard (#163). Use it to create rows in a given status, or to probe a status CHECK. The state
    machines use a token for one row instead; this wildcard works only in the test database
    (see FIXTURES_TOKEN), and production code never names app.status_writer (a static test)."""
    await session.execute(_SET_STATUS_WRITER, {"value": FIXTURES_TOKEN})
    try:
        yield
    finally:
        try:
            await session.execute(_SET_STATUS_WRITER, {"value": ""})
        except PendingRollbackError:
            pass  # the block's flush failed: the flag goes with the rollback
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) != _IN_FAILED_TRANSACTION:
                raise
