"""SUPPORT_INBOUND_ENABLED (#878). Off, the default: nothing of the feature is there, whatever its
other settings hold, and a staff reply goes out as before. On: the settings it needs are checked
when the app starts."""

import base64
import logging
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import SUPPORT_OWN_ADDRESSES_MAX, Settings
from app.integrations.resend_inbound import (
    ResendReceivedEmailReader,
    get_received_email_reader,
)
from app.modules.support.addresses import reads_as_ours, reply_address, reply_tokens
from app.modules.support.inbound import InboundConfig
from app.modules.support.models import SupportTicket, SupportTicketInboundMessage, TicketStatus
from app.rate_limit import get_rate_limiter
from tests.conftest import TEST_WEB_SERVICE_SETTINGS, InMemoryRateLimiter, make_settings
from tests.job_world import JobWorld
from tests.test_support_inbound_api import (
    KEY,
    PATH,
    REPLY_TO,
    SECRET,
    event,
    signed_headers,
)
from tests.test_support_replies_api import (
    STAFF,
    FakeSender,
    logged,
    reply,
    reply_path,
    sender,
    status_of,
    visitor_ticket,
    world,
)

__all__ = ["sender", "world"]  # fixtures, used by name

API_KEY: Final = "re_test_inbound_key_not_real"
TOKEN: Final = "0123456789abcdef0123456789abcdef"
ON: Final[dict[str, Any]] = {
    "support_inbound_enabled": True,
    "support_inbound_webhook_secret": SECRET,
    "support_inbound_api_key": API_KEY,
}


@pytest.fixture
def settings() -> Settings:
    """Off, with the secrets already set, as Cesar leaves them before he turns it on."""
    return make_settings(
        **TEST_WEB_SERVICE_SETTINGS,
        **{**ON, "support_inbound_enabled": False},
        support_reply_to=REPLY_TO,
    )


# --- 6. Off -----------------------------------------------------------------------------------


async def test_switch_off_is_404_and_reads_counts_and_stores_nothing(
    app: FastAPI,
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    limiter = InMemoryRateLimiter()
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    ticket = await visitor_ticket(db_session, status=TicketStatus.IN_PROGRESS)
    ticket_id = ticket.id
    await db_session.execute(
        update(SupportTicket).where(SupportTicket.id == ticket_id).values(reply_token=TOKEN)
    )
    await db_session.commit()
    body = httpx.Request(
        "POST", "http://x", json=event(f"help-878+{TOKEN}@support.example.com")
    ).content
    caplog.set_level(logging.DEBUG)

    # A delivery signed with the very secret that is set, and one that is not signed.
    signed = await db_client.post(PATH, content=body, headers=signed_headers(body, key=KEY))
    unsigned = await db_client.post(PATH, content=b"{}")
    unknown = await db_client.post("/v1/webhooks/resend/no-such-route", content=b"{}")

    assert (signed.status_code, unsigned.status_code) == (404, 404)
    # The same answer as a path that does not exist.
    assert signed.json()["error"]["code"] == unknown.json()["error"]["code"] == "not_found"
    assert await db_session.scalar(select(func.count(SupportTicketInboundMessage.id))) == 0
    assert await status_of(db_session, ticket_id) is TicketStatus.IN_PROGRESS
    assert [key for key in limiter.counts if "inbound" in key] == []
    # The provider's reader, which needs the API key, was never made.
    assert getattr(app.state, "received_email_reader", None) is None
    assert "support_inbound" not in logged(caplog)


async def test_switch_off_outbound_reply_to_is_the_plain_mailbox_and_no_token_is_made(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    world: JobWorld,
    sender: FakeSender,
) -> None:
    ticket = await visitor_ticket(db_session)
    ticket_id = ticket.id

    assert (await reply(db_client, world.agent, ticket_id)).status_code == 201

    assert [message.reply_to for message in sender.sent] == [REPLY_TO]
    token = select(SupportTicket.reply_token).where(SupportTicket.id == ticket_id)
    assert await db_session.scalar(token) is None

    # Turned off after it was on: a ticket that has a token is answered with the plain mailbox
    # too, by a new reply and by a resend, so no answer goes where nobody reads it.
    await db_session.execute(
        update(SupportTicket).where(SupportTicket.id == ticket_id).values(reply_token=TOKEN)
    )
    await db_session.commit()
    from app.integrations.email import EmailRefusedError

    sender.error = EmailRefusedError()
    failed = await reply(db_client, world.agent, ticket_id)
    sender.error = None
    resent = await db_client.post(
        f"{reply_path(ticket_id)}/{failed.json()['id']}/resend", headers=world.agent.headers
    )
    assert resent.status_code == 200, resent.text
    assert (await reply(db_client, world.agent, ticket_id)).status_code == 201
    assert [message.reply_to for message in sender.sent] == [REPLY_TO] * 3


async def test_switch_off_the_answers_already_stored_still_show(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld
) -> None:
    ticket = await visitor_ticket(db_session)
    db_session.add(
        SupportTicketInboundMessage(
            ticket_id=ticket.id,
            provider_email_id="email-off",
            sender_email="person@example.com",
            body="Stored while it was on.",
            received_at=func.now(),
        )
    )
    await db_session.commit()

    shown = await db_client.get(f"{STAFF}/{ticket.id}", headers=world.agent.headers)

    assert [m["body"] for m in shown.json()["inbound_messages"]] == ["Stored while it was on."]
    assert shown.json()["needs_reply"] is True


# --- The settings -----------------------------------------------------------------------------


def test_the_switch_is_off_by_default_and_needs_nothing() -> None:
    settings = make_settings()
    assert settings.support_inbound_enabled is False
    assert settings.support_inbound_webhook_secret is None
    assert settings.support_inbound_api_key is None


def test_off_nothing_of_it_is_checked() -> None:
    settings = make_settings(
        support_inbound_webhook_secret="not a signing secret",
        support_reply_to=f"{'x' * 60}@example.com",
        support_inbound_fetch_hourly_cap=1,
    )
    assert settings.support_inbound_enabled is False


def test_on_with_what_it_needs_it_starts() -> None:
    settings = make_settings(**ON)
    assert settings.support_inbound_enabled is True
    # The suggested caps (#878), and a delivery's five minutes.
    assert settings.support_inbound_max_per_ticket_per_day == 20
    assert settings.support_inbound_hourly_cap == 60
    assert settings.support_inbound_webhook_tolerance_seconds == 300
    for secret in (SECRET, API_KEY):
        assert secret not in repr(settings)


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"support_inbound_webhook_secret": None}, "SUPPORT_INBOUND_WEBHOOK_SECRET"),
        ({"support_inbound_webhook_secret": ""}, "SUPPORT_INBOUND_WEBHOOK_SECRET"),
        ({"support_inbound_webhook_secret": "zq-not-whsec"}, "SUPPORT_INBOUND_WEBHOOK_SECRET"),
        ({"support_inbound_webhook_secret": "whsec_zq!!"}, "SUPPORT_INBOUND_WEBHOOK_SECRET"),
        (
            {"support_inbound_webhook_secret": "whsec_" + base64.b64encode(b"short").decode()},
            "SUPPORT_INBOUND_WEBHOOK_SECRET",
        ),
        ({"support_inbound_api_key": None}, "SUPPORT_INBOUND_API_KEY"),
        ({"support_inbound_api_key": ""}, "SUPPORT_INBOUND_API_KEY"),
        ({"support_reply_to": f"{'x' * 32}@example.com"}, "SUPPORT_REPLY_TO"),
        (
            {
                "support_inbound_max_per_ticket_per_day": 41,
                "support_inbound_fetch_max_per_ticket_per_day": 40,
            },
            "SUPPORT_INBOUND_FETCH_MAX_PER_TICKET_PER_DAY",
        ),
        (
            {"support_inbound_hourly_cap": 121, "support_inbound_fetch_hourly_cap": 120},
            "SUPPORT_INBOUND_FETCH_HOURLY_CAP",
        ),
        ({"support_inbound_max_per_ticket_per_day": 0}, "support_inbound_max_per_ticket_per_day"),
        (
            {"support_inbound_webhook_tolerance_seconds": 0},
            "support_inbound_webhook_tolerance_seconds",
        ),
    ],
)
def test_on_without_what_it_needs_the_app_does_not_start(
    changes: dict[str, Any], named: str
) -> None:
    with pytest.raises(ValidationError, match=named) as refused:
        make_settings(**{**ON, **changes})
    # The error names the setting, and never shows a secret.
    messages = " ".join(error["msg"] for error in refused.value.errors())
    for secret in (SECRET, API_KEY, "zq-not-whsec", "whsec_zq!!"):
        assert secret not in messages


# --- SUPPORT_OWN_ADDRESSES (#986) ----------------------------------------------------------------


def test_no_further_address_is_ours_by_default_and_an_empty_value_lists_none() -> None:
    assert make_settings().support_own_addresses == []
    for empty in ("", " ", ",", " , ,"):
        assert make_settings(support_own_addresses=empty).support_own_addresses == []


def test_own_addresses_are_read_from_the_variable_as_a_csv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUPPORT_OWN_ADDRESSES", " Support@Example.org,team-878@example.org ,")

    assert make_settings().support_own_addresses == ["Support@Example.org", "team-878@example.org"]
    monkeypatch.setenv("SUPPORT_OWN_ADDRESSES", "")  # as apps/api/.env.example has it
    assert make_settings().support_own_addresses == []

    most = ",".join(f"a{number}@example.org" for number in range(SUPPORT_OWN_ADDRESSES_MAX))
    listed = make_settings(support_own_addresses=most).support_own_addresses
    assert len(listed) == SUPPORT_OWN_ADDRESSES_MAX


@pytest.mark.parametrize(
    "value",
    [
        "Support <a@example.org>",
        "a@example.org; b@example.org",
        "a@example.org b@example.org",
        "a@example.org\nb@example.org",
        "a@example.org,not-an-address",
        "a@example.org,b@",
        "a@example.org,@example.org",
        'a@example.org,"b,c"@example.org',
        "a@example.org,j\u0430ck@example.org",
        "a@example.org,b\u200b@example.org",
        f"a@example.org,{'b' * 65}@example.org",
        ",".join(f"a{number}@example.org" for number in range(SUPPORT_OWN_ADDRESSES_MAX + 1)),
    ],
    ids=[
        "a_display_name",
        "semicolons",
        "spaces",
        "a_line_break",
        "no_domain_at_all",
        "no_domain",
        "no_local_part",
        "a_quoted_comma",
        "a_look_alike_letter",
        "a_character_that_does_not_show",
        "a_local_part_of_65",
        "one_more_than_the_most",
    ],
)
def test_a_bad_own_address_stops_startup_with_the_switch_on_or_off(value: str) -> None:
    """An entry that is no address would never match a mail: the mailbox it was meant for would
    pass for a person's, and nothing would say so. The message names the setting, no entry."""
    for switch in ({}, ON):
        with pytest.raises(ValidationError, match="SUPPORT_OWN_ADDRESSES must be") as refused:
            make_settings(**switch, support_own_addresses=value)
        assert "example.org" not in str(refused.value)


def test_the_accounts_own_resend_address_takes_the_token_and_the_public_mailbox_is_ours() -> None:
    """Resend gives an account a receiving domain of its own, "<account>.resend.app", that takes
    any local part. SUPPORT_REPLY_TO may be an address there, as production has it (#986), with
    the public mailbox, which the API then receives nothing for, listed as ours."""
    settings = make_settings(
        **ON,
        support_reply_to="support@wilunlioi.resend.app",
        support_own_addresses="support@johngotit.com",
        email_from="John Got It <no-reply@mail.example.com>",
    )
    config = InboundConfig.from_settings(settings)

    address = reply_address(config.reply_to, TOKEN)
    assert address == f"support+{TOKEN}@wilunlioi.resend.app"
    assert reply_tokens([address], config.reply_to) == {TOKEN}
    # As a mail app may write it back: with a name, in another letter case.
    again = f"Support <SUPPORT+{TOKEN}@Wilunlioi.Resend.App>"
    assert reply_tokens(["someone@else.example", again], config.reply_to) == {TOKEN}
    # Another account's domain there, the bare one, or the public mailbox with a token: no ticket.
    for other in (
        "other.resend.app",
        "resend.app",
        "wilunlioi.resend.app.example.com",
        "johngotit.com",
    ):
        assert reply_tokens([f"support+{TOKEN}@{other}"], config.reply_to) == set()

    assert config.own_addresses == {
        "support@wilunlioi.resend.app",
        "support@johngotit.com",
        "no-reply@mail.example.com",
    }
    for ours in (
        "support@johngotit.com",
        "Support@JohnGotIt.com",
        address,
        "support@wilunlioi.resend.app",
    ):
        assert reads_as_ours(ours, config.own_addresses)
    for theirs in (
        "support@other.resend.app",
        "person@wilunlioi.resend.app",
        "support@johngotit.co",
    ):
        assert not reads_as_ours(theirs, config.own_addresses)


def test_the_longest_reply_to_that_leaves_room_for_the_token_starts() -> None:
    settings = make_settings(**ON, support_reply_to=f"{'x' * 31}@example.com")
    assert len(settings.support_reply_to.partition("@")[0]) + 1 + 32 == 64


def test_the_reader_is_made_once_with_the_inbound_key_and_not_the_sending_one(
    app: FastAPI,
) -> None:
    """The key that reads received mail is its own setting: the sending key can only send."""
    app.state.settings = make_settings(**ON, resend_api_key="re_sending_not_real")
    request: Any = type("Request", (), {"app": app})()

    made = get_received_email_reader(request)

    assert isinstance(made, ResendReceivedEmailReader)
    assert get_received_email_reader(request) is made
    assert "re_sending_not_real" not in repr(vars(made))
    with pytest.raises(RuntimeError, match="SUPPORT_INBOUND_API_KEY"):
        ResendReceivedEmailReader.from_settings(make_settings())
