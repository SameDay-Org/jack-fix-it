"""The timing helpers of tests/helpers.py (#196): the garbage collector is paused for the timed
work only, and a best of three ignores one stalled run but not a slow one. And the leak check
for numbers (#300), and the field-by-field leak checks (#387), which random ids and clocks
must not trip."""

import asyncio
import gc
import json
import logging
from collections.abc import Callable, Iterator
from typing import Final

import pytest

from tests.helpers import (
    TIMED_RUNS,
    async_best_seconds_without_gc,
    async_seconds_without_gc,
    best_seconds_without_gc,
    fields_holding,
    json_fields,
    log_fields,
    masked_fields,
    mentions_number,
    seconds_without_gc,
)

# The limit the best of three guards, a sample under it and a stalled one over it. Dyadic
# fractions: the fake clock adds and subtracts them exactly, so durations compare with ==.
LIMIT: Final = 0.25
FAST: Final = 0.125
STALL: Final = 0.5


class WorkError(Exception):
    pass


class FakeClock:
    """The clock the best-of-three tests pass to the helpers: it moves only when the work
    advances it, so each sample's duration is scripted and nothing sleeps (#196). It records
    whether the collector was on at each reading."""

    def __init__(self) -> None:
        self.now = 0.0
        self.reads: list[bool] = []

    def __call__(self) -> float:
        self.reads.append(gc.isenabled())
        return self.now


@pytest.fixture(autouse=True)
def restore_gc() -> Iterator[None]:
    """A failing helper must not leave the collector off for the rest of the suite."""
    was_enabled = gc.isenabled()
    yield
    if was_enabled:
        gc.enable()
    else:
        gc.disable()


async def measure(helper: str, work: Callable[[], None]) -> float:
    """work() timed by one helper; the async helpers time it inside a coroutine that awaits."""

    async def awaited() -> None:
        work()
        await asyncio.sleep(0)

    if helper == "seconds_without_gc":
        return seconds_without_gc(work)
    if helper == "best_seconds_without_gc":
        return best_seconds_without_gc(work)
    if helper == "async_seconds_without_gc":
        return await async_seconds_without_gc(awaited)
    return await async_best_seconds_without_gc(awaited)


@pytest.mark.parametrize(
    "helper",
    [
        "seconds_without_gc",
        "async_seconds_without_gc",
        "best_seconds_without_gc",
        "async_best_seconds_without_gc",
    ],
)
@pytest.mark.parametrize("enabled_before", [True, False], ids=["enabled", "disabled"])
@pytest.mark.parametrize("raises", [False, True], ids=["returns", "raises"])
async def test_seconds_without_gc_pauses_and_restores_gc(
    helper: str, enabled_before: bool, raises: bool
) -> None:
    if enabled_before:
        gc.enable()
    else:
        gc.disable()
    seen: list[bool] = []

    def work() -> None:
        seen.append(gc.isenabled())
        if raises:
            raise WorkError

    if raises:
        with pytest.raises(WorkError):
            await measure(helper, work)
    else:
        assert await measure(helper, work) >= 0

    runs = TIMED_RUNS if helper.startswith(("best", "async_best")) and not raises else 1
    assert seen == [False] * runs
    assert gc.isenabled() is enabled_before


async def test_async_seconds_without_gc_pauses_across_the_await() -> None:
    gc.enable()
    seen: list[bool] = []

    async def work() -> None:
        seen.append(gc.isenabled())
        await asyncio.sleep(0)
        seen.append(gc.isenabled())

    await async_seconds_without_gc(work)

    assert seen == [False, False]
    assert gc.isenabled()


@pytest.mark.parametrize("stalled", range(TIMED_RUNS))
def test_best_of_three_ignores_one_stalled_run(stalled: int) -> None:
    gc.enable()
    clock = FakeClock()
    runs: list[None] = []

    def work() -> None:
        clock.now += STALL if len(runs) == stalled else FAST
        runs.append(None)

    best = best_seconds_without_gc(work, clock=clock)

    assert best == FAST < LIMIT
    assert len(runs) == TIMED_RUNS
    assert clock.reads == [False] * (2 * TIMED_RUNS)


@pytest.mark.parametrize("stalled", range(TIMED_RUNS))
async def test_async_best_of_three_ignores_one_stalled_run(stalled: int) -> None:
    gc.enable()
    clock = FakeClock()
    runs: list[None] = []

    async def work() -> None:
        clock.now += STALL if len(runs) == stalled else FAST
        await asyncio.sleep(0)
        runs.append(None)

    best = await async_best_seconds_without_gc(work, clock=clock)

    assert best == FAST < LIMIT
    assert len(runs) == TIMED_RUNS
    assert clock.reads == [False] * (2 * TIMED_RUNS)


def test_best_of_three_fails_when_every_run_is_slow() -> None:
    gc.enable()
    clock = FakeClock()
    runs: list[None] = []

    def work() -> None:
        clock.now += STALL
        runs.append(None)

    best = best_seconds_without_gc(work, clock=clock)

    assert best == STALL > LIMIT
    assert len(runs) == TIMED_RUNS
    assert clock.reads == [False] * (2 * TIMED_RUNS)


async def test_async_best_of_three_fails_when_every_run_is_slow() -> None:
    gc.enable()
    clock = FakeClock()
    runs: list[None] = []

    async def work() -> None:
        clock.now += STALL
        await asyncio.sleep(0)
        runs.append(None)

    best = await async_best_seconds_without_gc(work, clock=clock)

    assert best == STALL > LIMIT
    assert len(runs) == TIMED_RUNS
    assert clock.reads == [False] * (2 * TIMED_RUNS)


@pytest.mark.parametrize(
    "text",
    [
        '{"value": 98765}',
        '{"value": "98765"}',
        "[98765]",
        "value -98765 refused",
        "98765.5",
        "the cap is 98765.",
        "0.98765",  # no digit touches it
        '{"98765": true}',  # as a key
        '{"by_id": {"98765": "x"}}',
    ],
)
def test_a_logged_number_is_found(text: str) -> None:
    assert mentions_number(text, 98765)


@pytest.mark.parametrize(
    "text",
    [
        # What the old substring checks caught (the Gatekeeper's probes on PR #827, #815).
        "amount=1250USD",
        "USD1250",
        "amount-1250",
        "amount=1250-cents",
        "https://example.invalid/amount-1250",
        "xamount1250y",  # inside a longer token that is no id
        # The amount written as a value.
        "amount=1250",
        '{"amount_cents":1250}',
        "https://example.invalid/pay?amount=1250",
        "/pay/1250",
        "amount:1250",
        "amount=-1250",
        "amount=1250.0",
        # Beside a random id, outside it.
        "id=12501250-1250-4250-8250-125012501250 amount=1250",
        "tip:12501250-1250-4250-8250-125012501250:1250",
        "request 12501250125042508250125012501250 amount=1250",
        "pi_probe273a2c1250ab amount=1250",
    ],
)
def test_the_amount_beside_letters_hyphens_or_ids_is_found(text: str) -> None:
    assert mentions_number(text, 1250)


@pytest.mark.parametrize(
    "text",
    [
        "5f398765-1a2b-4c3d-8e9f-0a1b2c3d4e5f",  # inside a uuid's group
        "a1b2c3d4-9876-4c3d-8e9f-98765b2c3d4e",  # a uuid group starting with it
        '{"tip_id": "5f398765-1a2b-4c3d-8e9f-0a1b2c3d4e5f"}',
        "pi_fake0abc_secret_98765abc",  # inside a fake Stripe id
        "tr_probe68198765ab",
        "evt_test_4e5f0a1b2c3d4e5f0a1b98765c3d4e5f",
        "2026-11-06T12:34:56.987650+00:00",  # a timestamp's fraction
        "1987650",  # longer numbers
        "987651",
    ],
)
def test_digits_inside_ids_and_longer_numbers_are_not_the_number(text: str) -> None:
    assert not mentions_number(text, 98765)


@pytest.mark.parametrize("number", [1234567890123456, 12345678901234567890123456789012])
@pytest.mark.parametrize(
    "render",
    [
        "{}",
        "amount={}",
        '{{"amount_cents": {}}}',
        # A decimal run is a number even where an id would sit: never taken for one.
        '{{"request_id": "{}"}}',
        '{{"span_id": {}}}',
    ],
)
def test_a_number_is_found_whatever_its_length(number: int, render: str) -> None:
    """#827 round 2 (the Gatekeeper's probes): 16 and 32 digits are the shapes of a span id and a
    request id, but decimal digits alone are a number, wherever they are written."""
    assert mentions_number(render.format(number), number)


@pytest.mark.parametrize("number", [0, 1, 9, 1250, 482915, 2147483648, 999999999999999])
def test_a_number_of_any_size_is_found_as_a_value(number: int) -> None:
    assert mentions_number(json.dumps({"amount_cents": number}), number)


@pytest.mark.parametrize(
    "text",
    [
        # Hex that holds the number is data wherever it sits, under any key (#827: the
        # Gatekeeper's probes of rounds 2 and 3, which no key rule survives now).
        "4e5f0a1b2c3d4e5f0a1b1250ab3d4e5f",
        "amount=ab1250cdabcdabcd",
        '{"detail": "amount=ab1250cdabcdabcd"}',
        '{"amount_cents": "ab1250cdabcdabcd"}',
        '{"detail": "amount=ab1250cdabcdabcdabcdabcdabcdabcd"}',
        '{"message": "ab1250cdabcdabcd"}',
        '{"title": "ab1250cdabcdabcd", "body": "x"}',
        '{"span": "ab1250cdabcdabcd"}',
        '{"paid": "ab1250cdabcdabcd"}',
        '{"valid": "ab1250cdabcdabcd"}',
        '{"ids": ["ab1250cdabcdabcd"]}',
        '{"idx": "ab1250cdabcdabcd"}',
        '{"not an id": "ab1250cdabcdabcdabcdabcdabcdabcd"}',
        '{"amount id": "ab1250cdabcdabcdabcdabcdabcdabcd"}',
        '{"amount/id": "ab1250cdabcdabcdabcdabcdabcdabcd"}',
        '{"price.id": "ab1250cdabcdabcdabcdabcdabcdabcd"}',
        '{"requestId": "ab1250cdabcdabcdabcdabcdabcdabcd"}',
        '{"grid": "ab1250cdabcdabcd"}',
        '{"valid_until": "ab1250cdabcdabcd"}',
        '{"request_id": "xab1250cdabcdabcd"}',
        '{"request_id": "ab1250cdabcdabcd0"}',
        '{"request_id": "amount_cents=ab1250cdabcdabcdabcdabcdabcdabcd"}',
        '{"request_id": {"amount_cents": "ab1250cdabcdabcd"}}',
        '{"outer": {"id": "ab1250cdabcdabcd", "amount_cents": "ab1250cdabcdabcd"}}',
        '{"request_id": 1250}',
        '{"id": 1250.5}',
    ],
)
def test_hex_that_holds_the_number_is_data_under_any_key(text: str) -> None:
    assert mentions_number(text, 1250)


@pytest.mark.parametrize("field", ["detail", "message", "amount_cents", "title"])
@pytest.mark.parametrize(
    "content",
    [
        "request_id=ab1250cdabcdabcd",
        "request_id: ab1250cdabcdabcdabcdabcdabcdabcd",
        '{"request_id": "ab1250cdabcdabcd"}',
        "X-Request-ID=ab1250cdabcdabcd",
    ],
)
def test_a_strings_content_is_never_read_as_keys(field: str, content: str) -> None:
    """#827 round 3 (B3): an id-looking assignment inside a data string is data, JSON text
    inside a string included."""
    assert mentions_number(json.dumps({field: content}), 1250)


@pytest.mark.parametrize(
    "text",
    [
        "request_id=ab1250cdabcdabcd",
        "X-Request-ID: ab1250cdabcdabcd",
        "{'request_id': 'ab1250cdabcdabcdabcdabcdabcdabcd'}",
        "https://example.invalid/?request_id=ab1250cdabcdabcdabcdabcdabcdabcd&kind=fixture",
        "request ab1250cdabcdabcd done",
        '{"request_id": "ab1250cdabcdabcd"',
    ],
)
def test_hex_in_free_text_is_data(text: str) -> None:
    assert mentions_number(text, 1250)


@pytest.mark.parametrize(
    "text",
    [
        # Every value written is searched: duplicate keys, a later value never hides an earlier
        # one (#827 round 4, B4: the Gatekeeper's probes).
        '{"amount":1250,"amount":0}',
        '{"amount":"1250","amount":"safe"}',
        '{"outer":{"amount":1250},"outer":{}}',
        '[{"amount":1250,"amount":0}]',
        '{"request_id":1250,"request_id":"ababcdefabcdabcd"}',
        '{"amount":1250,"amount":0}\n{"event":"safe"}',
        # A number is its digits, never an id, whatever its spelling or key.
        '{"request_id":1250e00000000000}',
        '{"id":1250e000000000000000000000000000}',
        '{"X-Request-ID":1250e00000000000}',
        # Nesting, cut and double-encoded JSON are text like any other.
        "[" * 1100 + "1250" + "]" * 1100,
        '{"amount":1250',
        json.dumps(json.dumps({"detail": '{"request_id":"ab1250cdabcdabcd"}'})),
        '{"value":NaN,"amount":1250}',
    ],
)
def test_every_written_value_is_searched(text: str) -> None:
    assert mentions_number(text, 1250)


@pytest.mark.parametrize(
    "text",
    [
        "tip 12501250-1250-4250-8250-125012501250 released",
        '{"detail": "tip 12501250-1250-4250-8250-125012501250 released"}',
        '{"detail": "charge pi_probe273a2c1250ab"}',
    ],
)
def test_uuids_and_stripe_ids_are_taken_out_everywhere(text: str) -> None:
    assert not mentions_number(text, 1250)


@pytest.mark.parametrize(
    ("text", "known"),
    [
        # A request, event, trace, span or job id: random hex a test reads back from the
        # response or the event, as the logs and Sentry write it (#827 round 4).
        ('{"request_id": "4e5f0a1b2c3d4e5f0a1b98765c3d4e5f"}', "4e5f0a1b2c3d4e5f0a1b98765c3d4e5f"),
        ('{"event_id":"4e5f0a1b2c3d4e5f0a1b98765c3d4e5f"}', "4e5f0a1b2c3d4e5f0a1b98765c3d4e5f"),
        (
            '{"contexts":{"trace":{"trace_id":"98765c3d4e5f0a1b2c3d4e5f0a1b2c3d"}}}',
            "98765c3d4e5f0a1b2c3d4e5f0a1b2c3d",
        ),
        ('{"span_id": "0a1b98765c3d4e5f"}', "0a1b98765c3d4e5f"),
        (
            '{"X-Request-ID": "4e5f0a1b2c3d4e5f0a1b98765c3d4e5f"}',
            "4e5f0a1b2c3d4e5f0a1b98765c3d4e5f",
        ),
        ("X-Request-ID: 4e5f0a1b2c3d4e5f0a1b98765c3d4e5f", "4e5f0a1b2c3d4e5f0a1b98765c3d4e5f"),
        ("{'job_id': '4e5f0a1b2c3d4e5f0a1b98765c3d4e5f'}", "4e5f0a1b2c3d4e5f0a1b98765c3d4e5f"),
        # Every place it is written.
        (
            '{"request_id": "0a1b98765c3d4e5f"}\n'
            '{"message": "done", "request_id": "0a1b98765c3d4e5f"}',
            "0a1b98765c3d4e5f",
        ),
    ],
)
def test_a_random_hex_id_is_counted_unless_the_test_gives_it(text: str, known: str) -> None:
    assert mentions_number(text, 98765)
    assert not mentions_number(text, 98765, ignore=[known])


@pytest.mark.parametrize(
    "text",
    [
        # Only the exact id, as a whole token: a longer string that holds it is data.
        '{"request_id": "x0a1b98765c3d4e5f"}',
        '{"request_id": "0a1b98765c3d4e5f0"}',
        '{"request_id": "0a1b98765c3d4e5fab"}',
        '{"request_id": "0a1b98765c3d4e5f0a1b2c3d4e5f0a1b"}',  # 32 hex starting with it
        '{"request_id": "0A1B98765C3D4E5F"}',  # another case is another string
        # Never the number written anywhere else.
        '{"request_id": "0a1b98765c3d4e5f", "amount": 98765}',
        '{"request_id": "0a1b98765c3d4e5f"} amount=98765',
    ],
)
def test_ignore_takes_out_only_the_exact_id(text: str) -> None:
    assert mentions_number(text, 98765, ignore=["0a1b98765c3d4e5f"])


def test_an_ignored_id_is_a_string_never_a_pattern() -> None:
    assert mentions_number("abx98765 done", 98765, ignore=["ab.98765"])
    assert not mentions_number("ab.98765 done", 98765, ignore=["ab.98765"])


def test_ignore_is_a_list_of_ids_never_an_empty_one() -> None:
    with pytest.raises(ValueError, match="empty"):
        mentions_number('{"request_id": "0a1b98765c3d4e5f"}', 98765, ignore=[""])
    with pytest.raises(ValueError, match="empty"):
        mentions_number("amount=98765", 98765, ignore=["0a1b98765c3d4e5f", ""])
    with pytest.raises(TypeError, match="list"):
        mentions_number('{"request_id": "0a1b98765c3d4e5f"}', 98765, ignore="0a1b98765c3d4e5f")


@pytest.mark.parametrize(
    "value",
    [
        "a1b2c3d4-1250-4c3d-8e9f-0a1b2c3d4e5f",
        "ab1250cdabcdabcd",
        "ab1250cdabcdabcdabcdabcdabcdabcd",
    ],
)
def test_an_id_holding_the_number_is_no_leak_once_given(value: str) -> None:
    """The Gatekeeper's round-2 controls on PR #827, a request id of each shape: a uuid is taken
    out on its own; a hex id once the test gives it (#827 round 4)."""
    text = json.dumps({"request_id": value})
    assert not mentions_number(text, 1250, ignore=[value])
    assert mentions_number(text, 1250) is ("-" not in value)


def test_a_uuid_group_that_is_the_number_is_not_the_number() -> None:
    """#815: a tip_id can hold the 4-digit amount as a whole group, between two hyphens."""
    spelled = "a1b2c3d4-1250-4c3d-8e9f-0a1b2c3d4e5f"

    assert not mentions_number(spelled, 1250)
    assert not mentions_number(f'{{"tip_id": "{spelled}"}}', 1250)
    assert mentions_number(f'{{"tip_id": "{spelled}", "detail": "amount=1250"}}', 1250)
    assert not mentions_number("12500 11250", 1250)  # longer numbers


@pytest.mark.parametrize(
    "text",
    [
        "a1b2c3d4-1250",  # not a whole uuid
        "x1250abcdabcdabcdabcdabcdabcdabcd",  # 32 hex glued to a letter
        "1250abcdabcdabcdabcdabcdabcdabcda",  # 33 hex
        "zip_1250",  # not a Stripe prefix
        "xpi_1250",  # a Stripe prefix inside a word
    ],
)
def test_only_whole_random_id_shapes_are_taken_out(text: str) -> None:
    assert mentions_number(text, 1250)


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ('{"zip": "00001"}', True),
        ("geo_reverse:00001:1", True),
        ("zip 00001.", True),
        ("zip_00001", True),  # the Gatekeeper's probes on PR #827
        ("postal=00001-US", True),
        ("ZIP00001", True),
        ("1", False),  # the same value without its zeros is another text
        ("a1b2c3d4-0000-4c3d-8e9f-00001b2c3d4e", False),  # inside a uuid
        ("100001", False),  # inside a longer number
    ],
)
def test_a_number_written_with_its_zeros_is_found_as_written(text: str, found: bool) -> None:
    assert mentions_number(text, "00001") is found


def test_json_fields_are_every_key_and_scalar_at_any_depth() -> None:
    value = {"a": 1, "b": [None, {"c": "x", "d": [True, 2.5]}], "e": ("y",)}

    assert json_fields(value) == ["a", "1", "b", "None", "c", "x", "d", "True", "2.5", "e", "y"]


def test_masked_fields_mask_the_ids_and_instants_inside_each_field() -> None:
    value = {
        "timestamp": "2026-11-13T08:10:26.123456+00:00",
        "at": "2026-11-13 08:10:26",
        "id": "5f398765-1a2b-4c3d-8e9f-0a1b2c3d4e5f",
        "link": "jackfixit://jobs/5F398765-1A2B-4C3D-8E9F-0A1B2C3D4E5F/chat",
        "lat": 26.123457,
        "text": "seen at 26.123457 on 2026-11-13T08:10:26Z",
        "date": "2026-11-13",
    }

    assert masked_fields(value) == [
        *("timestamp", "<instant>", "at", "<instant>", "id", "<uuid>"),
        *("link", "jackfixit://jobs/<uuid>/chat", "lat", "26.123457"),
        *("text", "seen at 26.123457 on <instant>", "date", "2026-11-13"),
    ]


# A coordinate as a key, where a reviewer's probe hid it from the scans (#389).
NEEDLE: Final = "26.123457"


@pytest.mark.parametrize(
    "extra",
    [{NEEDLE: "present"}, {"review_regression": {NEEDLE: "present"}}],
    ids=["depth_1", "depth_2"],
)
def test_a_needle_as_a_key_of_a_log_record_is_found(extra: dict[str, object]) -> None:
    record = logging.LogRecord("app.probe", logging.INFO, __file__, 1, "probe_event", None, None)
    record.__dict__.update(extra)

    assert [field for field in log_fields([record]) if NEEDLE in field] == [NEEDLE]


@pytest.mark.parametrize(
    "found",
    [
        {NEEDLE: "present"},
        {"extra": {NEEDLE: "present"}},
        {"breadcrumbs": {"values": [{"data": {NEEDLE: "present"}}]}},
    ],
    ids=["depth_1", "depth_2", "in_a_list_item"],
)
def test_a_needle_as_a_key_of_a_sentry_event_is_found(found: dict[str, object]) -> None:
    event = {"timestamp": "2026-11-13T08:10:26.123457Z", **found}

    assert fields_holding(NEEDLE, [event]) == [NEEDLE]
