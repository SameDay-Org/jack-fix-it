"""Shared test helpers."""

import gc
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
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
# The random ids that tests' texts carry (#815). Two shapes say what they are wherever they sit,
# each as a whole token (no letter, digit or underscore glued to it): a uuid (row ids, tip ids)
# and a Stripe id of the prefixes the fakes use, which add random hex to it
# (pi_probe273a2<hex>, tr_probe68<n><hex>).
_UUID_OR_STRIPE_ID: Final = (
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|(?:acct|ch|cus|cuss|ek|evt|pi|pm|re|req|seti|tr)_[0-9A-Za-z_]+"
)
_SELF_IDENTIFYING_ID: Final = re.compile(
    rf"(?<![0-9A-Za-z_])(?:{_UUID_OR_STRIPE_ID})(?![0-9A-Za-z_])"
)
# A whole JSON string that is an id: one of those, or 32 or 16 hex digits with a letter in them
# (a request id, an ARQ job id, a Sentry event, trace or span id). A decimal run is a number,
# whatever its length (#827).
_ID_VALUE: Final = re.compile(
    rf"(?:{_UUID_OR_STRIPE_ID}|(?=[0-9]*[a-f])(?:[0-9a-f]{{32}}|[0-9a-f]{{16}}))"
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


def without_random_ids(text: str) -> str:
    """`text` with each uuid and fake Stripe id replaced by `<id>`: the ids that say what they
    are. Nothing else is taken out, a hex run included: in free text it is data (#827)."""
    return _SELF_IDENTIFYING_ID.sub("<id>", text)


def names_an_id(key: str) -> bool:
    """Whether a JSON key, the whole of it, names an id: `id`, or a name ending in _id or -id, in
    any case (request_id, trace_id, X-Request-ID). Never a key that merely holds one ("amount
    id", "price.id", "paid")."""
    folded = key.lower()
    return folded == "id" or folded.endswith(("_id", "-id"))


class _NotJson:
    pass


_NOT_JSON: Final = _NotJson()


def _parsed(text: str) -> object:
    """`text` as JSON, its numbers kept as their own digits; _NOT_JSON when it is no JSON."""
    try:
        return json.loads(text, parse_int=str, parse_float=str, parse_constant=str)
    except ValueError:
        return _NOT_JSON


def _searched_values(value: object) -> Iterator[str]:
    """Every key and every value of parsed JSON, at any depth, except one value: a string that is
    a whole id (_ID_VALUE) right under a key that names one (names_an_id). A string's content is
    never read as keys: `{"detail": "request_id=..."}` is a detail. Numbers are always there."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            if not (isinstance(item, str) and names_an_id(key) and _ID_VALUE.fullmatch(item)):
                yield from _searched_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from _searched_values(item)
    elif value is not None:
        yield str(value)


def _searched_texts(text: str) -> Iterator[str]:
    """What a leak check reads in `text`: a JSON document's keys and values (_searched_values),
    each line of JSON lines (a log, a Sentry envelope) the same way, any other line as it is."""
    whole = _parsed(text)
    if whole is not _NOT_JSON:
        yield from _searched_values(whole)
        return
    for line in text.splitlines():
        parsed = _parsed(line)
        if parsed is _NOT_JSON:
            yield line
        else:
            yield from _searched_values(parsed)


def mentions_number(text: str, number: int | str) -> bool:
    """Whether `text` (a log line, a response body, JSON or not) carries `number`: its digits with
    no digit on either side (amount=1250, amount=1250USD, /amount-1250, USD1250, -1250, 1250.5).

    Random ids are taken out first, and nothing else (#815, #827):
    - in JSON (a whole document or JSON lines), the value of a key that names an id when that
      value is a whole id: a uuid, a fake Stripe id, or 32 or 16 hex digits with a letter;
    - everywhere, uuids and fake Stripe ids (without_random_ids).
    So the number is found at any length, as a JSON number too, and so is hex that holds it
    anywhere else: a detail, a message, or free text such as `request_id=<hex>`. A longer number
    (12500, 11250) is another number, and so is a microsecond fraction that holds it (.987650).
    A string is a number written with its leading zeros, as a ZIP is ("00001")."""
    needle = re.compile(rf"(?<!\d){re.escape(str(number))}(?!\d)")
    return any(needle.search(without_random_ids(part)) for part in _searched_texts(text))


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
