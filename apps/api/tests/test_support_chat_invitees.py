"""The live support chat and an invited agent who never accepted the invite (#736, the
Gatekeeper's review of #839). Their account is active, but they are not a team member yet
(#722: their password is one nobody knows; InviteAcceptanceService.never_accepted), so they are
never an assignee: a hand-over to them and their own accept are 422 invalid_assignee and write
nothing, and an admin's badge counts a chat assigned to them as one nobody attends. Accepting
the invite, through the real flow, makes them a team member like any other."""

import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.modules.users.types import UserRole
from tests.conftest import make_settings
from tests.job_world import Party, headers_for
from tests.test_staff_deactivation_api import sender
from tests.test_staff_invites_api import (
    PANEL,
    FakeSender,
    invite_agent,
    link_token,
)
from tests.test_staff_invites_api import accept as accept_invite
from tests.test_support_chat_actions_api import (
    INVALID_ASSIGNEE,
    accept,
    fresh,
    reassign,
    snapshot,
)
from tests.test_support_chat_api import OPEN, REQUESTED
from tests.test_support_chat_inbox_api import (
    Team,
    chat_of,
    clock,
    pros,
    summary,
    team,
    write,
)

__all__ = ["sender", "team"]  # fixtures, used by name


@pytest.fixture
def settings() -> Settings:
    return make_settings(panel_invite_url=PANEL)


async def invited(client: httpx.AsyncClient, team: Team, sender: FakeSender) -> tuple[Party, str]:
    """An agent Rosa (an admin) invited through the panel, who has not accepted yet: the agent,
    with a token as an accepted one would hold, and the invite link's token."""
    response = await invite_agent(client, team.rosa.headers)
    assert response.status_code == 201, response.text
    agent_id = uuid.UUID(response.json()["id"])
    return Party(id=agent_id, headers=headers_for(agent_id, UserRole.AGENT)), link_token(
        sender.sent[-1]
    )


async def test_a_hand_over_to_an_invitee_who_never_accepted_is_422_and_writes_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, sender: FakeSender
) -> None:
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, OPEN, at=at(0), agent=team.lucia)
    invitee, _ = await invited(db_client, team, sender)
    before = await snapshot(db_session, chat.id)

    response = await reassign(db_client, team.rosa, chat.id, invitee.id)

    assert (response.status_code, response.json()) == (422, INVALID_ASSIGNEE)
    assert await snapshot(db_session, chat.id) == before  # the chat, its messages, its audit


async def test_an_invitee_who_never_accepted_does_not_accept_a_chat(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, sender: FakeSender
) -> None:
    """The accept assigns the chat to the caller, so the caller must be one who may be an
    assignee."""
    at = await clock(db_session)
    [pro] = await pros(db_session, 1)
    chat = await chat_of(db_session, pro, REQUESTED, at=at(0))
    invitee, _ = await invited(db_client, team, sender)
    before = await snapshot(db_session, chat.id)

    response = await accept(db_client, invitee, chat.id)

    assert (response.status_code, response.json()) == (422, INVALID_ASSIGNEE)
    assert await snapshot(db_session, chat.id) == before


async def test_an_invitees_chat_reaches_the_admins_badge_until_they_accept_the_invite(
    db_client: httpx.AsyncClient, db_session: AsyncSession, team: Team, sender: FakeSender
) -> None:
    """A chat assigned to an invitee who never accepted (set in the database: no route assigns
    one) is one nobody attends: the pro's message reaches the admin's badge, not an agent's.
    Once the invitee accepts the invite, the chat is theirs, and they may be an assignee."""
    at = await clock(db_session)
    first, second, third = await pros(db_session, 3)
    invitee, token = await invited(db_client, team, sender)
    theirs = await chat_of(db_session, first, OPEN, at=at(0), agent=invitee)
    await write(db_session, theirs, first, 1, team=False)
    tomas = await chat_of(db_session, second, OPEN, at=at(0), agent=team.tomas)
    waiting = await chat_of(db_session, third, REQUESTED, at=at(0))

    assert await summary(db_client, team.rosa) == {"requested": 1, "unread_chats": 1}
    assert await summary(db_client, team.lucia) == {"requested": 1, "unread_chats": 0}
    refused = await reassign(db_client, team.rosa, tomas.id, invitee.id)
    assert (refused.status_code, refused.json()) == (422, INVALID_ASSIGNEE)

    assert (await accept_invite(db_client, token)).status_code == 204

    assert await summary(db_client, team.rosa) == {"requested": 1, "unread_chats": 0}
    assert await summary(db_client, invitee) == {"requested": 1, "unread_chats": 1}
    handed = await reassign(db_client, team.rosa, tomas.id, invitee.id)
    assert handed.status_code == 200, handed.text
    assert (await fresh(db_session, tomas.id)).assigned_agent_id == invitee.id
    accepted = await accept(db_client, invitee, waiting.id)
    assert accepted.status_code == 200, accepted.text
    assert (await fresh(db_session, waiting.id)).assigned_agent_id == invitee.id
