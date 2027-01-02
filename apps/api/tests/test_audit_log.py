"""audit_log (#58, Vault round 1 B2): append-only rows written by AuditService.record, and the
staff operator lookup. The scripts' own audit tests are in test_resolve_payment_intent.py and
test_resolve_payout_account.py. Staff actions the BDC takes too (#274) go through
record_staff_action."""

import threading
import uuid
from datetime import datetime
from typing import Final, Literal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit import service as audit_service
from app.modules.audit.models import AuditLog
from app.modules.audit.service import AuditService
from app.modules.audit.types import (
    ActorNotStaffError,
    AuditAction,
    AuditEntity,
    AuditEntityType,
    AuditValue,
    Operator,
    OperatorNotAdminError,
)
from app.modules.users.types import UserRole, UserStatus
from app.redaction import without_contacts
from tests.audit_helpers import OPERATOR_DOMAIN, OPERATOR_EMAIL, AuditRow, audit_rows, make_staff
from tests.conftest import Committed

ENTITY = AuditEntity(AuditEntityType.PAYMENT, uuid.UUID("3f0c6a2e-1111-4222-8333-444455556666"))
TICKET = AuditEntity(
    AuditEntityType.SUPPORT_TICKET, uuid.UUID("9b1d4c7e-2222-4333-8444-555566667777")
)
BEFORE: dict[str, AuditValue] = {"payment_intent_requested_at": "2026-11-05T10:00:00+00:00"}
AFTER: dict[str, AuditValue] = {"payment_intent_requested_at": None}


async def test_record_adds_one_row_in_the_callers_transaction(db_session: AsyncSession) -> None:
    admin = await make_staff(db_session)

    await AuditService(db_session).record(
        Operator(admin, "Ticket 1"), AuditAction.PAYMENT_INTENT_ALLOW_NEW, ENTITY, BEFORE, AFTER
    )

    assert await audit_rows(db_session) == [
        AuditRow(admin, "payment.allow_new_intent", "payment", ENTITY.id, BEFORE, AFTER, "Ticket 1")
    ]


Write = Literal["record", "record_outcome", "record_staff_action"]
WRITES: Final = pytest.mark.parametrize(
    "write", ["record", "record_outcome", "record_staff_action"]
)


ORDINARY: Final = "zq984 2 of 3 paid on 12/03 at 8:30: $350 back"
DIMENSION: Final = "zq984 replaced a 2\u00d74 stud \u2013 photos 2 and 3"


async def write_reason(session: AsyncSession, write: Write, reason: str | None) -> None:
    """A row with this reason, through the method `write` names."""
    admin, audit = await make_staff(session), AuditService(session)
    action = AuditAction.PAYMENT_INTENT_ALLOW_NEW
    if write == "record":
        await audit.record(Operator(admin, reason), action, ENTITY, BEFORE, AFTER)
    elif write == "record_outcome":
        await audit.record_outcome(admin, action, ENTITY, BEFORE, AFTER, reason=reason)
    else:
        await audit.record_staff_action(admin, action, ENTITY, BEFORE, AFTER, reason=reason)


@WRITES
@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        (
            "zq984 Ana wrote from ana@example.com and called from 305-555-0142",
            "zq984 Ana wrote from ••• and called from •••",
        ),
        (ORDINARY, ORDINARY),
        (DIMENSION, DIMENSION),
    ],
    ids=["with contacts", "ordinary", "with a dimension"],
)
@pytest.mark.usefixtures("readings")
async def test_a_reason_is_stored_with_its_contacts_masked(
    db_session: AsyncSession, write: Write, typed: str, stored: str
) -> None:
    """The log is never rewritten, so what staff type in it outlives the account it is about
    (#984). With no contact in it, the reason as typed."""
    await write_reason(db_session, write, typed)

    assert [row.reason for row in await audit_rows(db_session)] == [stored]


@WRITES
async def test_a_reason_is_masked_off_the_event_loop(
    db_session: AsyncSession, write: Write, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As on the reads (#528), and a row with no reason has nothing to mask."""
    masked: list[tuple[str, int]] = []

    def recording(reason: str) -> str:
        masked.append((reason, threading.get_ident()))
        return without_contacts(reason)

    monkeypatch.setattr(audit_service, "without_contacts", recording)
    await write_reason(db_session, write, "Ticket 1")

    [(reason, thread)] = masked
    assert reason == "Ticket 1"
    assert thread != threading.get_ident()


async def test_a_row_with_no_reason_has_none(db_session: AsyncSession) -> None:
    await write_reason(db_session, "record", None)

    assert [row.reason for row in await audit_rows(db_session)] == [None]


async def test_of_two_changes_at_once_the_one_made_last_has_the_later_time(
    committed: Committed,
) -> None:
    """A transaction begins before it waits for the row it changes. Of two at once, the one that
    began first can be the one that waits, and so the one made last: the log's time says so too
    (#871), and so does its number (#981). Two real transactions, neither committed: a row of the
    log could never be deleted."""
    made: list[tuple[datetime, int | None]] = []
    async with committed.sessions() as began_first, committed.sessions() as began_last:
        for session in (began_first, began_last):
            await session.execute(select(func.now()))
        for session in (began_last, began_first):
            await AuditService(session).record_system_event(
                AuditAction.SUPPORT_TICKET_INBOUND_MESSAGE, TICKET, {}, {}
            )
            statement = select(AuditLog.created_at, AuditLog.written_order).where(
                AuditLog.entity_id == TICKET.id
            )
            time, number = (await session.execute(statement)).one()
            made.append((time, number))

    [(first_time, first), (last_time, last)] = made
    assert first_time < last_time
    assert first is not None
    assert last is not None
    assert first < last


@pytest.mark.parametrize("who", ["unknown", "agent", "suspended admin"])
async def test_record_refuses_an_operator_who_is_no_longer_an_active_admin(
    db_session: AsyncSession, who: str
) -> None:
    """Checked again at the write: an admin demoted or suspended since the script's check."""
    if who == "unknown":
        user_id = uuid.uuid4()
    elif who == "agent":
        user_id = await make_staff(db_session, role=UserRole.AGENT)
    else:
        user_id = await make_staff(db_session, status=UserStatus.SUSPENDED)

    with pytest.raises(OperatorNotAdminError):
        await AuditService(db_session).record(
            Operator(user_id), AuditAction.PAYMENT_INTENT_ALLOW_NEW, ENTITY, BEFORE, AFTER
        )

    assert await audit_rows(db_session) == []


@pytest.mark.parametrize("role", [UserRole.AGENT, UserRole.ADMIN])
async def test_record_staff_action_takes_an_agent_or_an_admin(
    db_session: AsyncSession, role: UserRole
) -> None:
    staff = await make_staff(db_session, role=role)

    await AuditService(db_session).record_staff_action(
        staff,
        AuditAction.SUPPORT_TICKET_SET_STATUS,
        TICKET,
        {"status": "open"},
        {"status": "closed"},
    )

    assert await audit_rows(db_session) == [
        AuditRow(
            staff,
            "support_ticket.set_status",
            "support_ticket",
            TICKET.id,
            {"status": "open"},
            {"status": "closed"},
            None,
        )
    ]


@pytest.mark.parametrize("who", ["unknown", "customer", "pro", "suspended agent"])
async def test_record_staff_action_refuses_anyone_who_is_not_active_staff(
    db_session: AsyncSession, who: str
) -> None:
    """Checked again at the write: an account demoted or suspended since the route's check."""
    if who == "unknown":
        user_id = uuid.uuid4()
    elif who == "suspended agent":
        user_id = await make_staff(db_session, role=UserRole.AGENT, status=UserStatus.SUSPENDED)
    else:
        user_id = await make_staff(db_session, role=UserRole(who))

    with pytest.raises(ActorNotStaffError):
        await AuditService(db_session).record_staff_action(
            user_id,
            AuditAction.SUPPORT_TICKET_SET_STATUS,
            TICKET,
            {"status": "open"},
            {"status": "closed"},
        )

    assert await audit_rows(db_session) == []


@pytest.mark.parametrize(
    "statement",
    ["UPDATE audit_log SET reason = 'edited'", "DELETE FROM audit_log", "TRUNCATE audit_log"],
)
async def test_rows_are_append_only(db_session: AsyncSession, statement: str) -> None:
    admin = await make_staff(db_session)
    await AuditService(db_session).record(
        Operator(admin),
        AuditAction.PAYOUT_ACCOUNT_ADOPT,
        AuditEntity(AuditEntityType.PRO_PROFILE, uuid.uuid4()),
        {"stripe_account_id": None},
        {"stripe_account_id": "acct_auditfixture"},
    )
    before = await audit_rows(db_session)

    with pytest.raises(DBAPIError, match="audit_log is append-only") as error:
        async with db_session.begin_nested():
            await db_session.execute(text(statement))

    assert getattr(error.value.orig, "sqlstate", None) == "42501"
    assert await audit_rows(db_session) == before


async def test_admin_operator_is_an_active_admin_only(db_session: AsyncSession) -> None:
    admin = await make_staff(db_session)
    await make_staff(db_session, email=f"agent{OPERATOR_DOMAIN}", role=UserRole.AGENT)
    await make_staff(db_session, email=f"off{OPERATOR_DOMAIN}", status=UserStatus.SUSPENDED)
    audit = AuditService(db_session)

    assert await audit.admin_operator(f"  {OPERATOR_EMAIL.upper()}") == admin
    for other in ("agent", "off", "nobody"):
        assert await audit.admin_operator(f"{other}{OPERATOR_DOMAIN}") is None
