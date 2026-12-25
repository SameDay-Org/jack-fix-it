"""scripts/agent_permissions.py: the agents with no permission stored, and giving one of them the
defaults (#724, staff.backfill). What such an agent is refused until then is in
tests/test_staff_route_permissions.py."""

import asyncio
import io
import json
import logging
import re
import uuid
from collections.abc import Callable, Collection, Coroutine, Iterator
from datetime import UTC, datetime
from typing import Any, Final

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.db import create_session_factory
from app.modules.audit.repository import AuditRepository
from app.modules.audit.service import AuditService
from app.modules.audit.types import REASON_MAX_LENGTH, Operator
from app.modules.staff.backfill import (
    NOT_AN_AGENT,
    TAKEN_AWAY,
    BackfillRefusedError,
    PermissionBackfill,
)
from app.modules.staff.types import DEFAULT_AGENT_PERMISSIONS, Permission
from app.modules.users.models import User
from app.modules.users.service import UserService
from app.modules.users.types import UserRole, UserStatus
from app.observability import JsonFormatter
from scripts.agent_permissions import Io, run
from scripts.staff_operator import NOT_AN_ADMIN
from tests.audit_helpers import (
    OPERATOR_DOMAIN,
    OPERATOR_EMAIL,
    AuditRow,
    audit_rows,
    make_staff,
)
from tests.conftest import API_DIR, Committed, backend_pid, wait_until_blocked
from tests.job_world import headers_for
from tests.staff_helpers import grant
from tests.test_create_staff_user import sessions_of
from tests.test_staff_permissions_api import committed_admin as committed_admin
from tests.test_staff_permissions_api import stored, stored_names

EMAIL_DOMAIN: Final = "@agents724.example.invalid"
REASON: Final = "Made while the zq723 release went out."
DEFAULTS: Final = "approve_pros, edit_pro_fee, manage_requests, review_documents, support_chat"
DEFAULT_NAMES: Final = DEFAULTS.split(", ")
MADE: Final = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
SOME_ID: Final = "0198f000-0000-7000-8000-000000000724"


@pytest.fixture(autouse=True)
async def operator(db_session: AsyncSession) -> uuid.UUID:
    """The active admin every grant names with --operator."""
    return await make_staff(db_session)


class Terminal:
    """Scripted answers for input(), and the captured output. `while_asked` runs while the
    prompt waits (the script asks from a worker thread)."""

    def __init__(self, *answers: str, while_asked: Callable[[], None] | None = None) -> None:
        self.answers: Iterator[str] = iter(answers)
        self.while_asked = while_asked
        self.prompts: list[str] = []
        self.out = io.StringIO()
        self.io = Io(prompt=self._prompt, out=self.out)

    def _prompt(self, question: str) -> str:
        self.prompts.append(question)
        if self.while_asked is not None:
            self.while_asked()
        answer = next(self.answers, None)
        if answer is None:
            raise EOFError
        return answer

    @property
    def text(self) -> str:
        return self.out.getvalue()


async def an_agent(
    session: AsyncSession,
    *,
    role: UserRole = UserRole.AGENT,
    status: UserStatus = UserStatus.ACTIVE,
    permissions: Collection[Permission] = (),
    day: int = 20,
) -> uuid.UUID:
    """A committed account made on that day of December, an active agent with no permission
    stored unless told otherwise."""
    user_id = await make_staff(
        session, email=f"{uuid.uuid4().hex}{EMAIL_DOMAIN}", role=role, permissions=permissions
    )
    await session.execute(
        update(User)
        .where(User.id == user_id)
        .values(
            created_at=MADE.replace(day=day),
            status=status,
            deleted_at=MADE if status is UserStatus.DELETED else None,
        )
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return user_id


async def toggle(
    client: httpx.AsyncClient,
    admin_id: uuid.UUID,
    agent_id: uuid.UUID,
    granted: bool,
    permission: Permission = Permission.SUPPORT_CHAT,
) -> None:
    """What an admin does in the panel, through its own route."""
    response = await client.put(
        f"/v1/admin/agents/{agent_id}/permissions/{permission.value}",
        json={"granted": granted},
        headers=headers_for(admin_id, UserRole.ADMIN),
    )
    assert response.status_code == 200, response.text


async def script(
    session: AsyncSession, terminal: Terminal, caplog: pytest.LogCaptureFixture, *argv: str
) -> tuple[int, list[dict[str, Any]]]:
    """Runs the script; asserts that neither its output nor its logs hold an email or the
    reason, and returns the exit code and the script's own log lines."""
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        code = await run(list(argv), sessions_of(session), terminal.io)
    formatter = JsonFormatter()
    lines = [formatter.format(record) for record in caplog.records]
    for shown in (terminal.text, *lines):
        for private in (OPERATOR_DOMAIN, EMAIL_DOMAIN, "zq723"):
            assert private not in shown, shown
    logs = [json.loads(line) for line in lines]
    return code, [log for log in logs if str(log["message"]).startswith("staff_")]


def grant_to(agent_id: uuid.UUID, *extra: str) -> tuple[str, ...]:
    return ("grant", "--agent", str(agent_id), "--operator", OPERATOR_EMAIL, *extra)


def reading(session: AsyncSession) -> str:
    """The first line of a check: the database it read, as the test's session does."""
    url = session.get_bind().engine.url
    return f"Read from postgresql://{url.host}:{url.port}/{url.database}.\n"


async def everything(session: AsyncSession) -> tuple[int, int, list[AuditRow]]:
    """What a run could change: the grants, the accounts' last change, and the audit log."""
    grants = await session.scalar(text("SELECT count(*) FROM staff_permissions"))
    accounts = await session.scalar(
        text("SELECT md5(string_agg(u::text, '' ORDER BY id)) FROM users u")
    )
    return grants, accounts, await audit_rows(session)


# --- check -------------------------------------------------------------------------------------


async def test_check_lists_the_agents_with_no_permission_stored(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    operator: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The oldest first, an agent whose permissions an admin turned off apart; nobody else, and
    nothing is written."""
    newer = await an_agent(db_session, day=22)
    older = await an_agent(db_session, day=21, status=UserStatus.SUSPENDED)
    on_purpose = await an_agent(db_session, permissions=[Permission.SUPPORT_CHAT], day=23)
    await toggle(db_client, operator, on_purpose, False)
    # Not listed: one who holds a single permission, and who is not an agent (any more).
    await an_agent(db_session, permissions=[Permission.FINANCIAL_ACTIONS])
    for role in (UserRole.ADMIN, UserRole.PRO, UserRole.CUSTOMER):
        await an_agent(db_session, role=role)
    await an_agent(db_session, status=UserStatus.DELETED)
    before = await everything(db_session)
    terminal = Terminal()

    code, logs = await script(db_session, terminal, caplog, "check")

    assert (code, logs, terminal.prompts) == (0, [], [])
    assert terminal.text == reading(db_session) + (
        "Agents with no permission stored: 2. The API refuses them every panel route that asks "
        f"for one. Give each the ones a new agent starts with ({DEFAULTS}):\n"
        f"  {older}  suspended  made 2026-12-21\n"
        f"  {newer}  active  made 2026-12-22\n"
        "  python -m scripts.agent_permissions grant --agent <user id> --operator <admin email>\n"
        "Agents whose permissions an admin turned off: 1. Nothing to repair:\n"
        f"  {on_purpose}  active  made 2026-12-23\n"
    )
    assert await everything(db_session) == before


async def test_check_says_when_there_is_nothing_to_do(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    await an_agent(db_session, permissions=DEFAULT_AGENT_PERMISSIONS)
    terminal = Terminal()

    code, _ = await script(db_session, terminal, caplog, "check")

    assert code == 0
    assert terminal.text == (
        reading(db_session) + "No agent is missing their permissions: nothing to do.\n"
    )


async def test_a_check_that_fails_says_that_nothing_changed_and_shows_no_address(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """There is no agent to go and look at. The password here has an @ nobody escaped, so it
    ends there for the parser and the rest of it is the database's name."""
    engine = create_async_engine(
        "postgresql+asyncpg://zq-user:zq-one@127.0.0.1:1/zq-two@db.invalid/zq-base?ssl=disable"
    )
    assert "zq-two" in str(engine.url.database)
    terminal = Terminal()
    try:
        with caplog.at_level(logging.DEBUG):
            code = await run(["check"], create_session_factory(engine), terminal.io)
    finally:
        await engine.dispose()

    assert code == 1
    assert re.fullmatch(
        r"Error: the run failed \(error_class=\w+\)\. It only reads: nothing changed\.\n",
        terminal.text,
    ), terminal.text
    assert "zq-" not in caplog.text


async def test_check_misses_nobody_past_the_team_lists_limit(db_session: AsyncSession) -> None:
    """The panel's team list stops at 500 accounts; an agent made after them is listed here."""
    db_session.add_all(
        User(email=f"{n}{EMAIL_DOMAIN}", password_hash="x", role=UserRole.ADMIN) for n in range(501)
    )
    await db_session.commit()
    last = await an_agent(db_session, day=31)
    await db_session.execute(update(User).where(User.id != last).values(created_at=MADE))
    await db_session.commit()

    assert [agent.id for agent in await PermissionBackfill(db_session).agents_without_any()] == [
        last
    ]


async def test_only_a_permission_turned_off_leaves_nothing_to_repair(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    operator: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The audit log tells the agents an admin left with no permission from the ones to repair,
    by that one action (#909): an agent an admin deactivated and brought back has rows of
    others, and is still one to repair, for the script and for the documented query."""
    agent_id = await an_agent(db_session, day=21)
    for action in ("deactivate", "reactivate"):
        response = await db_client.post(
            f"/v1/admin/agents/{agent_id}/{action}", headers=headers_for(operator, UserRole.ADMIN)
        )
        assert response.status_code == 200, response.text
    about_them = [row.action for row in await audit_rows(db_session) if row.entity_id == agent_id]
    assert about_them == ["staff.deactivate", "staff.reactivate"]
    terminal = Terminal()

    code, _ = await script(db_session, terminal, caplog, "check")
    rows = (await db_session.execute(text(documented_query()))).all()

    assert code == 0
    assert "Agents with no permission stored: 1." in terminal.text
    assert f"  {agent_id}  active  made 2026-12-21\n" in terminal.text
    assert "Nothing to repair" not in terminal.text
    assert [(row.id, row.turned_off_by_an_admin) for row in rows] == [(agent_id, False)]


def documented_query() -> str:
    """The statement docs/railway.md gives for the same question, for any SQL console."""
    page = (API_DIR.parents[1] / "docs" / "railway.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```sql\n(.*?)```", page, flags=re.DOTALL)
    [query] = [block for block in blocks if "staff_permissions" in block]
    return str(query)


async def test_the_documented_query_and_check_find_the_same_agents(
    db_client: httpx.AsyncClient, db_session: AsyncSession, operator: uuid.UUID
) -> None:
    missed = await an_agent(db_session, day=21)
    suspended = await an_agent(db_session, day=22, status=UserStatus.SUSPENDED)
    on_purpose = await an_agent(db_session, day=23)
    await toggle(db_client, operator, on_purpose, True)
    await toggle(db_client, operator, on_purpose, False)
    await an_agent(db_session, permissions=[Permission.SUPPORT_CHAT])
    await an_agent(db_session, status=UserStatus.DELETED)
    for role in (UserRole.ADMIN, UserRole.PRO):
        await an_agent(db_session, role=role)

    rows = (await db_session.execute(text(documented_query()))).all()
    found = await PermissionBackfill(db_session).agents_without_any()

    assert [(row.id, row.status, row.made, row.turned_off_by_an_admin) for row in rows] == [
        (missed, "active", MADE.replace(day=21).date(), False),
        (suspended, "suspended", MADE.replace(day=22).date(), False),
        (on_purpose, "active", MADE.replace(day=23).date(), True),
    ]
    assert [
        (agent.id, agent.status.value, agent.created_at.date(), agent.taken_away) for agent in found
    ] == [tuple(row) for row in rows]


# --- grant -------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [UserStatus.ACTIVE, UserStatus.SUSPENDED])
async def test_grant_gives_the_defaults_in_one_audited_change(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    operator: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
    status: UserStatus,
) -> None:
    """The whole repair: an agent refused the queue before it is served after it."""
    agent_id, other = await an_agent(db_session, status=status), await an_agent(db_session)
    headers = headers_for(agent_id, UserRole.AGENT)
    refused = await db_client.get("/v1/admin/requests", headers=headers)
    terminal = Terminal("y")

    code, logs = await script(db_session, terminal, caplog, *grant_to(agent_id, "--reason", REASON))

    assert code == 0
    assert terminal.prompts == ["Proceed? [y/N] "]
    assert terminal.text == (
        f"Will give agent {agent_id} the permissions a new agent starts with: {DEFAULTS}.\n"
        f"Agent {agent_id} now has them.\n"
    )
    rows = await stored(db_session, agent_id)
    assert [row.permission.value for row in rows] == DEFAULT_NAMES
    assert {row.granted_by for row in rows} == {operator}
    assert await audit_rows(db_session) == [
        AuditRow(
            actor_user_id=operator,
            action="staff.set_permission",
            entity_type="user",
            entity_id=agent_id,
            before={"permissions": ""},
            after={"permissions": ",".join(DEFAULT_NAMES)},
            reason=REASON,
        )
    ]
    [log] = logs
    assert (log["message"], log["user_id"], log["admin_id"]) == (
        "staff_default_permissions_granted",
        str(agent_id),
        str(operator),
    )
    # Nobody else's.
    assert await stored_names(db_session, other) == []
    served = await db_client.get("/v1/admin/requests", headers=headers)
    active = status is UserStatus.ACTIVE
    assert (refused.status_code, served.status_code) == ((403, 200) if active else (401, 401))


async def test_grant_again_changes_nothing(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    agent_id = await an_agent(db_session)
    await script(db_session, Terminal(), caplog, *grant_to(agent_id, "--yes"))
    before = await everything(db_session)
    terminal = Terminal()

    code, logs = await script(db_session, terminal, caplog, *grant_to(agent_id))

    assert (code, logs, terminal.prompts) == (0, [], [])
    assert terminal.text == f"Agent {agent_id} has permissions stored already: nothing to do.\n"
    assert await everything(db_session) == before


async def test_grant_never_adds_to_what_an_agent_holds(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """One permission is what an admin chose for them: they are not missing the others."""
    agent_id = await an_agent(db_session, permissions=[Permission.RESOLVE_DISPUTES])

    code, _ = await script(db_session, Terminal(), caplog, *grant_to(agent_id, "--yes"))

    assert code == 0
    assert await stored_names(db_session, agent_id) == ["resolve_disputes"]
    assert await audit_rows(db_session) == []


@pytest.mark.parametrize("who", ["admin", "customer", "pro", "deleted agent", "nobody"])
async def test_grant_is_for_agents_only(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture, who: str
) -> None:
    if who == "nobody":
        account_id = uuid.uuid4()
    elif who == "deleted agent":
        account_id = await an_agent(db_session, status=UserStatus.DELETED)
    else:
        account_id = await an_agent(db_session, role=UserRole(who))
    before = await everything(db_session)
    terminal = Terminal("y")

    code, logs = await script(db_session, terminal, caplog, *grant_to(account_id))

    assert (code, logs, terminal.prompts) == (1, [], [])
    assert terminal.text == f"Error: {NOT_AN_AGENT}\n"
    assert await everything(db_session) == before


async def test_grant_never_undoes_what_an_admin_turned_off(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    operator: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    agent_id = await an_agent(db_session, permissions=[Permission.SUPPORT_CHAT])
    await toggle(db_client, operator, agent_id, False)
    before = await everything(db_session)
    terminal = Terminal("y")

    code, _ = await script(db_session, terminal, caplog, *grant_to(agent_id, "--yes"))

    assert (code, terminal.prompts) == (1, [])
    assert terminal.text == f"Error: {TAKEN_AWAY}\n"
    assert await everything(db_session) == before


@pytest.mark.parametrize("who", ["nobody", "an agent", "a suspended admin", "a customer"])
async def test_grant_needs_an_active_admin(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture, who: str
) -> None:
    agent_id = await an_agent(db_session)
    email = f"other{EMAIL_DOMAIN}"
    if who != "nobody":
        role = {"an agent": UserRole.AGENT, "a customer": UserRole.CUSTOMER}.get(
            who, UserRole.ADMIN
        )
        status = UserStatus.SUSPENDED if who == "a suspended admin" else UserStatus.ACTIVE
        await make_staff(db_session, email=email, role=role, status=status)
    before = await everything(db_session)
    terminal = Terminal("y")

    code, logs = await script(
        db_session, terminal, caplog, "grant", "--agent", str(agent_id), "--operator", email
    )

    assert (code, logs, terminal.prompts) == (1, [], [])
    assert terminal.text == f"Error: {NOT_AN_ADMIN}\n"
    assert await everything(db_session) == before


@pytest.mark.parametrize("answer", ["n", "", "yes please", None], ids=lambda a: repr(a))
async def test_grant_asks_first(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture, answer: str | None
) -> None:
    """None: no terminal to answer (a piped run)."""
    agent_id = await an_agent(db_session)
    before = await everything(db_session)
    terminal = Terminal() if answer is None else Terminal(answer)

    code, logs = await script(db_session, terminal, caplog, *grant_to(agent_id))

    assert (code, logs, len(terminal.prompts)) == (1, [], 1)
    assert terminal.text.endswith("Error: Not confirmed; nothing changed.\n")
    assert await everything(db_session) == before


async def test_grant_with_yes_does_not_ask(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    agent_id = await an_agent(db_session)
    terminal = Terminal()

    code, _ = await script(db_session, terminal, caplog, *grant_to(agent_id, "--yes"))

    assert (code, terminal.prompts) == (0, [])
    assert await stored_names(db_session, agent_id) == DEFAULT_NAMES


@pytest.mark.parametrize(
    ("meanwhile", "code", "said", "holds"),
    [
        ("the operator is suspended", 1, f"Error: {NOT_AN_ADMIN}", []),
        ("the agent is made an admin", 1, f"Error: {NOT_AN_AGENT}", []),
        ("an admin turns one on", 0, "has permissions stored already", ["support_chat"]),
        ("an admin turns one on and off", 1, f"Error: {TAKEN_AWAY}", []),
    ],
)
async def test_what_changed_while_the_operator_read_the_prompt_is_seen(
    db_client: httpx.AsyncClient,
    db_session: AsyncSession,
    operator: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
    meanwhile: str,
    code: int,
    said: str,
    holds: list[str],
) -> None:
    """Everything is checked again before the write."""
    agent_id = await an_agent(db_session)
    colleague = await make_staff(db_session, email=f"colleague{EMAIL_DOMAIN}")

    async def change() -> None:
        if meanwhile == "the operator is suspended":
            statement = update(User).where(User.id == operator).values(status=UserStatus.SUSPENDED)
            await db_session.execute(statement.execution_options(synchronize_session=False))
        elif meanwhile == "the agent is made an admin":
            statement = update(User).where(User.id == agent_id).values(role=UserRole.ADMIN)
            await db_session.execute(statement.execution_options(synchronize_session=False))
        else:
            await toggle(db_client, colleague, agent_id, True)
            if meanwhile.endswith("off"):
                await toggle(db_client, colleague, agent_id, False)
        await db_session.commit()

    terminal = Terminal("y", while_asked=on_this_loop(change))

    exit_code, logs = await script(db_session, terminal, caplog, *grant_to(agent_id))

    assert exit_code == code
    assert terminal.prompts == ["Proceed? [y/N] "]
    assert said in terminal.text.splitlines()[-1]
    assert "staff_default_permissions_granted" not in {log["message"] for log in logs}
    assert await stored_names(db_session, agent_id) == holds
    assert {row.actor_user_id for row in await audit_rows(db_session)} <= {colleague}


def on_this_loop(change: Callable[[], Coroutine[Any, Any, None]]) -> Callable[[], None]:
    """`change` for the prompt's thread to run: on the test's loop, waited for."""
    loop = asyncio.get_running_loop()
    return lambda: asyncio.run_coroutine_threadsafe(change(), loop).result(timeout=30)


async def test_a_grant_that_cannot_be_audited_does_not_happen(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_id = await an_agent(db_session)

    async def refused(self: AuditRepository, **row: object) -> None:
        # A real refusal of Postgres, whose text holds the statement and its values.
        await self._session.execute(text("SELECT CAST('zq-secret' AS integer)"))

    monkeypatch.setattr(AuditRepository, "add", refused)
    terminal = Terminal()

    code, logs = await script(db_session, terminal, caplog, *grant_to(agent_id, "--yes"))
    await db_session.rollback()  # as the run's own session does when it closes

    assert code == 1
    assert "Error: the run failed (" in terminal.text
    assert "check the agent before running this again" in terminal.text
    assert "now has them" not in terminal.text
    assert "zq-secret" not in terminal.text + json.dumps(logs)
    assert [log["message"] for log in logs] == ["staff_script_failed"]
    assert await stored_names(db_session, agent_id) == []


# --- the flags ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["grant"],
        ["grant", "--agent", SOME_ID],
        ["grant", "--operator", OPERATOR_EMAIL],
        # An email can be typed anywhere: for an id, as a word too many, after a flag that
        # takes no value or does not exist, before the command, instead of it.
        ["grant", "--agent", f"nora{EMAIL_DOMAIN}", "--operator", OPERATOR_EMAIL],
        ["grant", f"nora{EMAIL_DOMAIN}", "--agent", SOME_ID, "--operator", "x"],
        ["grant", "--agent", SOME_ID, "--operator", "x", f"--yes={OPERATOR_EMAIL}"],
        ["grant", "--agent", SOME_ID, "--operator", "x", f"--to=nora{EMAIL_DOMAIN}"],
        ["check", "--operator", OPERATOR_EMAIL],
        ["check", f"nora{EMAIL_DOMAIN}"],
        ["--operator", OPERATOR_EMAIL, "grant", "--agent", SOME_ID],
        [f"--operator={OPERATOR_EMAIL}", "check"],
        [f"nora{EMAIL_DOMAIN}"],
    ],
    ids=lambda argv: " ".join(argv).replace(SOME_ID, "ID") or "nothing",
)
async def test_a_wrong_command_line_runs_nothing_and_repeats_no_email(
    db_session: AsyncSession, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    terminal = Terminal("y")

    with pytest.raises(SystemExit) as stopped:
        await run(argv, sessions_of(db_session), terminal.io)

    assert stopped.value.code == 2
    shown = capsys.readouterr()
    assert "usage:" in shown.err
    for private in (EMAIL_DOMAIN, OPERATOR_DOMAIN):
        assert private not in shown.out + shown.err + terminal.text


@pytest.mark.parametrize(
    ("argv", "told"),
    [
        ([], "the following arguments are required: check|grant"),
        (["grant"], "the following arguments are required: --agent, --operator"),
        (["grant", "--agent"], "argument --agent: expected one argument"),
        (["grant", "--agent", "nora"], "argument --agent: not a user id (a UUID)"),
        (
            ["grant", "--reason", "x" * (REASON_MAX_LENGTH + 1)],
            f"argument --reason: at most {REASON_MAX_LENGTH} characters",
        ),
        (["check", "--yes"], "something was typed that does not go there "),
    ],
)
async def test_a_wrong_command_line_still_says_what_is_wrong(
    db_session: AsyncSession,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    told: str,
) -> None:
    with pytest.raises(SystemExit):
        await run(argv, sessions_of(db_session), Terminal().io)

    assert f"error: {told}" in capsys.readouterr().err


# --- real commits: beside a toggle, another run and another admin ------------------------------


@pytest.fixture
async def admin_id(committed: Committed, committed_admin: dict[str, str]) -> uuid.UUID:
    """The committed operator (committed_admin records the audit writes, never writing one)."""
    async with committed.sessions() as session:
        found = await session.scalar(select(User.id).where(User.email == committed.email))
    assert found is not None
    return found


@pytest.fixture
async def committed_without(committed: Committed, committed_admin: dict[str, str]) -> uuid.UUID:
    """A committed agent with no permission stored; committed_admin deletes them after."""
    async with committed.sessions() as session:
        return await make_staff(
            session,
            email=f"{uuid.uuid4().hex}.723.concurrent@example.com",
            role=UserRole.AGENT,
            permissions=(),
        )


async def test_two_runs_at_once_write_one_grant_and_one_audit_row(
    committed: Committed,
    admin_id: uuid.UUID,
    committed_without: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agent's row is locked first: the others wait, then find the rows there."""
    audited: list[object] = []

    async def recorded(self: AuditService, *args: object) -> None:
        audited.append(args)

    monkeypatch.setattr(AuditService, "record", recorded)

    async def one() -> bool:
        async with committed.sessions() as session:
            return await PermissionBackfill(session).grant_defaults(
                committed_without, Operator(admin_id, None)
            )

    results = await asyncio.gather(*(one() for _ in range(5)))

    assert sorted(results) == [False, False, False, False, True]
    assert len(audited) == 1
    async with committed.sessions() as session:
        assert await stored_names(session, committed_without) == DEFAULT_NAMES


async def test_a_grant_waits_for_a_toggle_and_decides_on_what_it_left(
    committed: Committed, admin_id: uuid.UUID, committed_without: uuid.UUID
) -> None:
    async with committed.sessions() as toggling, committed.sessions() as granting:
        # What set_permission does, stopped before its commit.
        await UserService(toggling).get_for_status_change(committed_without)
        await grant(toggling, committed_without, permissions=[Permission.SUPPORT_CHAT])
        holder, waiter = await backend_pid(toggling), await backend_pid(granting)
        run_now = asyncio.create_task(
            PermissionBackfill(granting).grant_defaults(committed_without, Operator(admin_id, None))
        )
        await wait_until_blocked(committed.sessions, waiter=waiter, holder=holder)
        await toggling.commit()

        assert await run_now is False
    async with committed.sessions() as session:
        assert await stored_names(session, committed_without) == ["support_chat"]


async def test_an_admin_named_as_the_agent_is_refused_without_waiting_for_their_row(
    committed: Committed, admin_id: uuid.UUID
) -> None:
    """Two admins who named each other would each hold their own row and wait for the
    other's (PR #877): who is not an agent is refused before any lock."""
    async with committed.sessions() as busy, committed.sessions() as granting:
        await busy.execute(select(User).where(User.id == admin_id).with_for_update())

        with pytest.raises(BackfillRefusedError, match="no agent has this id"):
            async with asyncio.timeout(10):
                await PermissionBackfill(granting).grant_defaults(
                    admin_id, Operator(admin_id, None)
                )
