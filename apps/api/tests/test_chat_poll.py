"""The chat poll (#73 part 2, plan D14.2): GET /v1/jobs/{id}/messages?after=<cursor> returns
only the messages stored after a position, newest first, with `newest_cursor` to poll from,
`more_after` to page forward and `receipts`, the caller's own newest messages' ticks. A poll is
a listing like any other: it delivers what it returns and only that, counts as having the chat
open, and with nothing new writes nothing at a cost that does not grow with the thread."""

import logging
import uuid
from collections.abc import Collection
from datetime import timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat.notify import ChatNotifier, get_chat_notifier
from app.modules.chat.repository import ChatRepository
from app.modules.chat.service import _decode_cursor, _encode_cursor, _encode_position
from app.modules.jobs.models import Job, JobStatus
from app.modules.profile_photos.service import ProfilePhotoCopies
from app.modules.uploads.party_photos import PartyPhotoSigner
from tests.conftest import InMemoryChatPresence
from tests.job_world import JobWorld, Party, build_world, make_job
from tests.test_chat_push import pushes, skipped
from tests.test_chat_receipts import (
    counted_statements,
    listed,
    mark_read,
    marker_rows,
    positions,
    writes,
)
from tests.test_job_chat_api import (
    CLOSED,
    EXPECTED,
    FORBIDDEN,
    MESSAGE_KEYS,
    NOT_FOUND,
    PAGE_KEYS,
    T0,
    VALIDATION,
    _b64,
    _call,
    messages_path,
    seed,
)
from tests.test_requests_api import ENQUEUE_TIMEOUT, RecordingQueue


@pytest.fixture
async def world(db_session: AsyncSession) -> JobWorld:
    return await build_world(db_session)


def minutes(n: float) -> timedelta:
    return timedelta(minutes=n)


def bodies(page: dict[str, object]) -> list[str]:
    items = page["items"]
    assert isinstance(items, list)
    return [str(item["body"]) for item in items]


def no_changes(statements: list[str]) -> bool:
    """No INSERT, UPDATE or DELETE among the statements."""
    return not writes(statements) and not any(
        s.lstrip().upper().startswith("DELETE") for s in statements
    )


async def send(client: httpx.AsyncClient, job: Job, sender: Party, body: str) -> uuid.UUID:
    """A message through the API: its created_at is the database clock's (now)."""
    response = await client.post(messages_path(job.id), json={"body": body}, headers=sender.headers)
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


# 1-2. Only what is new, paged forward


async def test_after_returns_only_newer_messages_newest_first(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    first = await seed(db_session, job, world.pro, "m1", at=T0)
    await seed(db_session, job, world.customer, "m2", at=T0 + minutes(1))
    newest = await seed(db_session, job, world.pro, "m3", at=T0 + minutes(2))

    page = await listed(db_client, job, world.customer, after=_encode_cursor(first))

    assert bodies(page) == ["m3", "m2"]
    assert set(page) == PAGE_KEYS
    assert all(set(item) == MESSAGE_KEYS for item in page["items"])
    assert [item["sender"] for item in page["items"]] == ["pro", "me"]
    assert (page["next_cursor"], page["more_after"]) == (None, False)
    assert _decode_cursor(page["newest_cursor"]) == (newest.created_at, newest.id)


async def test_after_tie_break_on_the_id(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    low, mid, high = (uuid.UUID(int=n) for n in (1, 2, 3))
    await seed(db_session, job, world.pro, "older", at=T0 - minutes(1), message_id=uuid.UUID(int=9))
    await seed(db_session, job, world.pro, "low", at=T0, message_id=low)
    await seed(db_session, job, world.pro, "high", at=T0, message_id=high)

    # The position of a message at T0 with an id between the two (stored or not).
    page = await listed(db_client, job, world.customer, after=_encode_position(T0, mid))
    assert bodies(page) == ["high"]
    # At a stored message's own position: that message is not returned again.
    page = await listed(db_client, job, world.customer, after=_encode_position(T0, low))
    assert bodies(page) == ["high"]


async def test_after_pages_forward_without_gaps(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    start = await seed(db_session, job, world.customer, "m0", at=T0)
    sides = [world.pro, world.customer, world.pro, world.pro, world.customer]
    newer = [
        await seed(db_session, job, side, f"m{n}", at=T0 + minutes(n))
        for n, side in enumerate(sides, start=1)
    ]

    seen: list[tuple[list[str], bool]] = []
    after = _encode_cursor(start)
    for _ in range(3):
        page = await listed(db_client, job, world.customer, after=after, limit=2)
        seen.append((bodies(page), page["more_after"]))
        assert page["next_cursor"] is None
        after = page["newest_cursor"]

    assert seen == [(["m2", "m1"], True), (["m4", "m3"], True), (["m5"], False)]
    returned = [body for page_bodies, _ in seen for body in page_bodies]
    assert sorted(returned) == sorted(m.body for m in newer)
    assert len(set(returned)) == len(returned)
    # Caught up: the last position again finds nothing.
    page = await listed(db_client, job, world.customer, after=after, limit=2)
    assert (bodies(page), page["more_after"]) == ([], False)


# 3-4. Nothing new; where the first poll starts


async def test_after_with_nothing_new_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    # An older message of the pro the customer's app never fetched: a poll does not deliver it.
    await seed(db_session, job, world.pro, "never listed", at=T0 - minutes(5))
    newest = await seed(db_session, job, world.pro, "hi", at=T0)
    await seed(db_session, job, world.customer, "mine", at=T0 - minutes(1))
    before = await positions(db_session, job, world.customer)
    # The position, given with another offset: answered back as the same position.
    eastern = timezone(timedelta(hours=-5))
    given = _b64(f"{newest.created_at.astimezone(eastern).isoformat()}|{newest.id}")

    with counted_statements(db_session) as statements:
        page = await listed(db_client, job, world.customer, after=given)

    assert page["items"] == []
    assert (page["more_after"], page["next_cursor"]) == (False, None)
    assert _decode_cursor(page["newest_cursor"]) == (newest.created_at, newest.id)
    assert page["unread_count"] == 2
    assert [r["receipt"] for r in page["receipts"]] == ["sent"]
    assert no_changes(statements)
    assert await positions(db_session, job, world.customer) == before == (set(), None)
    assert await marker_rows(db_session) == 0


async def test_first_page_carries_newest_cursor_and_older_pages_do_not(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    empty = await listed(db_client, job, world.customer)
    assert (empty["items"], empty["newest_cursor"]) == ([], None)

    for body in ("one", "two", "three"):
        await send(db_client, job, world.pro, body)
    first = await listed(db_client, job, world.customer, limit=2)
    assert bodies(first) == ["three", "two"]
    newest_id = uuid.UUID(first["items"][0]["id"])
    assert _decode_cursor(first["newest_cursor"])[1] == newest_id
    older = await listed(db_client, job, world.customer, cursor=first["next_cursor"])
    assert bodies(older) == ["one"]
    assert older["newest_cursor"] is None

    # Sent since the first page was read: exactly those.
    await send(db_client, job, world.customer, "four")
    await send(db_client, job, world.pro, "five")
    poll = await listed(db_client, job, world.customer, after=first["newest_cursor"])
    assert bodies(poll) == ["five", "four"]


# 5-6. Receipts and deliveries on a poll


async def test_after_page_delivers_only_what_it_returns(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    start = await seed(db_session, job, world.customer, "m0", at=T0)
    p1 = await seed(db_session, job, world.pro, "p1", at=T0 + minutes(1))
    await seed(db_session, job, world.pro, "p2", at=T0 + minutes(2))

    page = await listed(db_client, job, world.customer, after=_encode_cursor(start), limit=1)

    assert (bodies(page), page["more_after"]) == (["p1"], True)
    assert await positions(db_session, job, world.customer) == ({p1.id}, None)
    # The pro sees p1 delivered; p2, which the page size left out, still sent.
    pro_page = await listed(db_client, job, world.pro)
    receipts = {item["body"]: item["receipt"] for item in pro_page["items"]}
    assert receipts == {"p2": "sent", "p1": "delivered", "m0": None}


async def test_poll_receipts_move_sent_delivered_seen(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    await send(db_client, job, world.pro, "hello")
    opened = await listed(db_client, job, world.customer)

    m1 = await send(db_client, job, world.customer, "on my way")
    poll = await listed(db_client, job, world.customer, after=opened["newest_cursor"])
    assert [(item["body"], item["receipt"]) for item in poll["items"]] == [("on my way", "sent")]
    assert poll["receipts"] == [{"id": str(m1), "receipt": "sent"}]

    await listed(db_client, job, world.pro)  # the pro's app fetches the thread
    caught_up = poll["newest_cursor"]
    poll = await listed(db_client, job, world.customer, after=caught_up)
    assert poll["items"] == []
    assert poll["receipts"] == [{"id": str(m1), "receipt": "delivered"}]

    response = await db_client.post(
        f"{messages_path(job.id)}/read", json={"up_to": str(m1)}, headers=world.pro.headers
    )
    assert response.status_code == 200, response.text
    poll = await listed(db_client, job, world.customer, after=caught_up)
    assert poll["items"] == []
    assert poll["receipts"] == [{"id": str(m1), "receipt": "seen"}]


async def test_poll_receipts_are_mine_newest_first_and_capped(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    mine = [
        await seed(db_session, job, world.customer, f"c{n}", at=T0 + minutes(n))
        for n in range(1, 26)
    ]
    for n in (5, 24):  # the pro's, between the customer's
        await seed(db_session, job, world.pro, f"p{n}", at=T0 + minutes(n + 0.5))
    await mark_read(db_client, job, world.pro, mine[7])  # c1..c8 seen
    await listed(db_client, job, world.pro, limit=3)  # c25, p24, c24: delivered to the pro

    poll = await listed(db_client, job, world.customer, after=_encode_cursor(mine[-1]), limit=20)

    assert poll["items"] == []
    expected = [
        (str(m.id), "delivered" if n >= 24 else "seen" if n <= 8 else "sent")
        for n, m in reversed(list(enumerate(mine, start=1)))
    ][:20]
    assert [(r["id"], r["receipt"]) for r in poll["receipts"]] == expected
    # Exactly as the items of a page show them.
    page = await listed(db_client, job, world.customer, limit=50)
    own = [(item["id"], item["receipt"]) for item in page["items"] if item["sender"] == "me"]
    assert own[:20] == expected


async def test_receipts_are_empty_without_after(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    for n in range(3):
        await seed(db_session, job, world.customer, f"c{n}", at=T0 + minutes(n))

    first = await listed(db_client, job, world.customer, limit=2)
    older = await listed(db_client, job, world.customer, cursor=first["next_cursor"])

    for page in (first, older):
        assert (page["receipts"], page["more_after"]) == ([], False)


# 7-9. Presence, unread, the photo


@pytest.fixture
def presence() -> InMemoryChatPresence:
    return InMemoryChatPresence(presence_seconds=15, cooldown_seconds=60)


@pytest.fixture
def queue(app: FastAPI, presence: InMemoryChatPresence) -> RecordingQueue:
    """The chat's notifier on the in-memory presence and a recording queue."""
    recorder = RecordingQueue()
    notifier = ChatNotifier(presence, recorder, enqueue_timeout_seconds=ENQUEUE_TIMEOUT)
    app.dependency_overrides[get_chat_notifier] = lambda: notifier
    return recorder


async def test_after_poll_counts_as_presence(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    queue: RecordingQueue,
    presence: InMemoryChatPresence,
    caplog: pytest.LogCaptureFixture,
) -> None:
    job = await make_job(db_session, world)
    start = await seed(db_session, job, world.customer, "earlier", at=T0 - timedelta(days=3650))

    await listed(db_client, job, world.pro, after=_encode_cursor(start))
    with caplog.at_level(logging.INFO):
        await send(db_client, job, world.customer, "are you close?")
    assert skipped(caplog) == ["present"]
    assert pushes(queue) == []
    # Once the poll stops, the next message pushes.
    presence.now += presence.presence_seconds
    later = await send(db_client, job, world.customer, "hello?")
    assert [push[1] for push in pushes(queue)] == [f"chat_message:{later}"]


async def test_unread_count_on_an_after_page_counts_the_whole_chat(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    p1 = await seed(db_session, job, world.pro, "p1", at=T0)
    p2 = await seed(db_session, job, world.pro, "p2", at=T0 + minutes(1))
    await seed(db_session, job, world.pro, "p3", at=T0 + minutes(2))

    poll = await listed(db_client, job, world.customer, after=_encode_cursor(p2))
    assert (bodies(poll), poll["unread_count"]) == (["p3"], 3)

    await mark_read(db_client, job, world.customer, p1)
    poll = await listed(db_client, job, world.customer, after=poll["newest_cursor"])
    assert (bodies(poll), poll["unread_count"]) == ([], 2)


@pytest.fixture
def photo_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each read of a party's photo ("read"), its signing ("sign") and each delivery write
    ("deliver"), in order."""
    calls: list[str] = []
    of_pros, of_customers = ProfilePhotoCopies.of_pros, ProfilePhotoCopies.of_customers
    url, mark_delivered = PartyPhotoSigner.url, ChatRepository.mark_delivered

    async def read_pros(
        self: ProfilePhotoCopies, user_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        calls.append("read")
        return await of_pros(self, user_ids)

    async def read_customers(
        self: ProfilePhotoCopies, user_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        calls.append("read")
        return await of_customers(self, user_ids)

    def sign(self: PartyPhotoSigner, key: str | None) -> str | None:
        calls.append("sign")
        return url(self, key)

    async def deliver(
        self: ChatRepository, user_id: uuid.UUID, message_ids: Collection[uuid.UUID]
    ) -> None:
        calls.append("deliver")
        await mark_delivered(self, user_id, message_ids)

    monkeypatch.setattr(ProfilePhotoCopies, "of_pros", read_pros)
    monkeypatch.setattr(ProfilePhotoCopies, "of_customers", read_customers)
    monkeypatch.setattr(PartyPhotoSigner, "url", sign)
    monkeypatch.setattr(ChatRepository, "mark_delivered", deliver)
    return calls


async def test_after_page_signs_the_photo_only_with_the_other_sides_items(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    photo_calls: list[str],
) -> None:
    job = await make_job(db_session, world)
    start = await seed(db_session, job, world.customer, "mine", at=T0)
    after = _encode_cursor(start)

    assert bodies(await listed(db_client, job, world.customer, after=after)) == []
    await seed(db_session, job, world.customer, "mine too", at=T0 + minutes(1))
    page = await listed(db_client, job, world.customer, after=after)
    assert [item["sender"] for item in page["items"]] == ["me"]
    assert photo_calls == []

    # One message of the other side: its photo read and signed once, before its delivery.
    await seed(db_session, job, world.pro, "theirs", at=T0 + minutes(2))
    page = await listed(db_client, job, world.customer, after=after)
    assert [item["sender"] for item in page["items"]] == ["pro", "me"]
    assert photo_calls == ["read", "sign", "deliver"]


# 10. Cost


async def test_an_empty_poll_costs_the_same_whatever_the_thread_length(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    sides = (world.customer, world.pro)
    newest = await seed(db_session, job, world.customer, "newest", at=T0)
    for n in range(1, 5):
        await seed(db_session, job, sides[n % 2], f"m{n}", at=T0 - minutes(n))
    after = _encode_cursor(newest)
    await listed(db_client, job, world.customer)  # the app opened the chat

    async def empty_poll() -> list[str]:
        db_session.expunge_all()  # nothing served from the identity map
        with counted_statements(db_session) as statements:
            page = await listed(db_client, job, world.customer, after=after)
        assert page["items"] == []
        assert page["receipts"]
        return statements

    five = await empty_poll()
    for n in range(5, 50):
        await seed(db_session, job, sides[n % 2], f"m{n}", at=T0 - minutes(n))
    await listed(db_client, job, world.customer)
    fifty = await empty_poll()

    assert len(five) == len(fifty)
    for statements in (five, fifty):
        assert no_changes(statements)
        # The poll's own read only: the receipts read selects ids and receipts.
        assert len([s for s in statements if "job_messages.body" in s]) == 1


# 11. Errors, access, closed chats


async def test_after_and_cursor_together_is_422(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    message = await seed(db_session, job, world.pro, "hi", at=T0)
    position = _encode_position(T0 - minutes(1), message.id)

    response = await db_client.get(
        messages_path(job.id),
        params={"after": position, "cursor": position},
        headers=world.customer.headers,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == VALIDATION
    assert await marker_rows(db_session) == 0


@pytest.mark.parametrize(
    "case", ["empty_after", "empty_after_with_a_cursor", "after_with_an_empty_cursor"]
)
async def test_a_supplied_empty_after_or_cursor_is_422_and_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, case: str
) -> None:
    """#747 B1: an empty value is supplied, not absent. Each case, read as absent, answered a
    page that delivered the pro's message to the customer."""
    job = await make_job(db_session, world)
    message = await seed(db_session, job, world.pro, "hi", at=T0)
    before_it = _encode_position(T0 - minutes(1), message.id)  # `after` it: the message
    past_it = _encode_position(T0 + minutes(1), message.id)  # `cursor` it: the message
    params = {
        "empty_after": {"after": ""},
        "empty_after_with_a_cursor": {"after": "", "cursor": past_it},
        "after_with_an_empty_cursor": {"after": before_it, "cursor": ""},
    }[case]

    with counted_statements(db_session) as statements:
        response = await db_client.get(
            messages_path(job.id), params=params, headers=world.customer.headers
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == VALIDATION
    assert no_changes(statements)
    assert await positions(db_session, job, world.customer) == (set(), None)
    assert await marker_rows(db_session) == 0


async def test_an_empty_cursor_alone_is_still_the_first_page(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    """The legacy page (#71): `cursor=` with nothing else answers as no cursor at all."""
    job = await make_job(db_session, world)
    await seed(db_session, job, world.pro, "p1", at=T0)
    await seed(db_session, job, world.pro, "p2", at=T0 + minutes(1))
    path, headers = messages_path(job.id), world.customer.headers

    plain = await db_client.get(path, headers=headers)
    empty = await db_client.get(path, params={"cursor": ""}, headers=headers)

    assert (plain.status_code, empty.status_code) == (200, 200)
    assert empty.json() == plain.json()
    assert bodies(empty.json()) == ["p2", "p1"]


@pytest.mark.parametrize(
    "after",
    [
        "not-base64!",
        _b64("not a cursor"),
        _b64("2030-01-15T15:00:00+00:00|not-a-uuid"),
        _b64(f"2030-01-15T15:00:00|{uuid.UUID(int=1)}"),
        _b64(f"2030-13-45T15:00:00+00:00|{uuid.UUID(int=1)}"),
        _b64(f"2030-01-15T15:00:00+00:00|{uuid.UUID(int=1)}") + "A" * 200,
    ],
    ids=["garbage", "no_separator", "bad_id", "naive_time", "bad_time", "too_long"],
)
async def test_a_tampered_after_is_422(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, after: str
) -> None:
    job = await make_job(db_session, world)
    await seed(db_session, job, world.pro, "hi", at=T0)

    response = await db_client.get(
        messages_path(job.id), params={"after": after}, headers=world.customer.headers
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == VALIDATION
    assert await marker_rows(db_session) == 0


async def test_after_never_leaves_the_job(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    mine = await make_job(db_session, world)
    other = await make_job(db_session, world, pro=world.other_pro)
    await seed(db_session, mine, world.pro, "mine, older", at=T0)
    theirs = await seed(db_session, other, world.other_pro, "other chat", at=T0 + minutes(1))
    await seed(db_session, mine, world.pro, "mine, newer", at=T0 + minutes(2))
    await seed(db_session, other, world.other_pro, "other chat, newer", at=T0 + minutes(3))

    page = await listed(db_client, mine, world.customer, after=_encode_cursor(theirs))

    assert bodies(page) == ["mine, newer"]


@pytest.mark.parametrize("caller", sorted(EXPECTED))
async def test_strangers_and_staff_with_after(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, caller: str
) -> None:
    job = await make_job(db_session, world)
    message = await seed(db_session, job, world.pro, "secret", at=T0 - minutes(1))
    expected = EXPECTED[caller][0]  # as the list without `after`

    response = await _call(
        db_client, "list_after", job.id, message.id, getattr(world, caller).headers
    )

    assert response.status_code == expected, response.text
    if expected == 404:
        assert response.json() == NOT_FOUND
    if expected == 403:
        assert response.json() == FORBIDDEN
    if expected == 200:
        assert response.json()["items"] == []
    assert (await _call(db_client, "list_after", job.id, message.id, None)).status_code == 401
    assert await marker_rows(db_session) == 0


@pytest.mark.parametrize("status", CLOSED)
async def test_closed_chat_still_answers_polls(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, status: JobStatus
) -> None:
    job = await make_job(db_session, world, status=status)
    start = await seed(db_session, job, world.customer, "thanks", at=T0)
    await seed(db_session, job, world.pro, "you're welcome", at=T0 + minutes(1))

    page = await listed(db_client, job, world.customer, after=_encode_cursor(start))

    assert bodies(page) == ["you're welcome"]


# 12-13. Existing clients and the contract


async def test_pages_without_after_are_unchanged(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    job = await make_job(db_session, world)
    p1 = await seed(db_session, job, world.pro, "p1", at=T0)
    p2 = await seed(db_session, job, world.pro, "p2", at=T0 + minutes(1))
    await seed(db_session, job, world.customer, "c1", at=T0 + minutes(2))
    p3 = await seed(db_session, job, world.pro, "p3", at=T0 + minutes(3))

    first = await listed(db_client, job, world.customer, limit=2)
    assert bodies(first) == ["p3", "c1"]
    assert [item["receipt"] for item in first["items"]] == [None, "sent"]
    assert first["unread_count"] == 3
    assert _decode_cursor(first["next_cursor"])[1] == uuid.UUID(first["items"][-1]["id"])
    assert (first["more_after"], first["receipts"]) == (False, [])
    assert await positions(db_session, job, world.customer) == ({p3.id}, None)

    older = await listed(db_client, job, world.customer, limit=2, cursor=first["next_cursor"])
    assert bodies(older) == ["p2", "p1"]
    assert older["next_cursor"] is None
    assert (older["newest_cursor"], older["more_after"], older["receipts"]) == (None, False, [])
    assert await positions(db_session, job, world.customer) == ({p1.id, p2.id, p3.id}, None)


def test_chat_page_new_fields_are_optional_in_openapi(app: FastAPI) -> None:
    schema = app.openapi()
    page = schema["components"]["schemas"]["ChatPage"]
    assert set(page["required"]) == {"items", "next_cursor", "unread_count"}
    assert {"newest_cursor", "more_after", "receipts"} <= set(page["properties"])
    receipt = schema["components"]["schemas"]["ChatReceiptOut"]
    assert set(receipt["required"]) == {"id", "receipt"}
    operation = schema["paths"]["/v1/jobs/{job_id}/messages"]["get"]
    after = next(p for p in operation["parameters"] if p["name"] == "after")
    assert (after["in"], after["required"]) == ("query", False)
    assert "`after`" in operation["description"]
    assert "422" in operation["description"]
