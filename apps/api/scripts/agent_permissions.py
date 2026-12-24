"""The agents with no permission stored, and giving one of them the defaults (#724).

Run as `uv run python -m scripts.agent_permissions`.

The API refuses an agent every panel route whose permission they do not hold (403
permission_required). An agent made while #723's release was going out, by the API of before,
has none stored and is locked out of nearly the whole panel. Run `check` before the merge that
deploys #724 (docs/railway.md, "Deploys"), and `grant` for each agent it says to.

- `check`: says which database it read and lists the agents with no permission stored, by user
  id, with the account's status and the day it was made. One whose permissions an admin turned
  off is listed apart: nothing to repair. Reads only, and takes no operator.
- `grant --agent <user id> --operator <admin email>`: gives that agent the permissions a new one
  starts with. Refused for an account that is not an agent and for an agent whose permissions
  an admin turned off. An agent with a permission stored already is left as they are, so running
  it again changes nothing.

--operator is an active admin account, else refused before anything else. A grant writes one
audit_log row (operator, before and after, the optional --reason) in the same transaction as the
permissions (app.modules.staff.backfill); a refusal or an unconfirmed run writes nothing. It
prints what it will do and asks to confirm (--yes skips that, non-interactive).

Prints user ids, statuses, days and, once it has answered, the database's address: never an
email, a name or the database's user or password.
"""

import argparse
import re
import sys
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import NoReturn, TextIO

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import create_engine, create_session_factory
from app.modules.audit.types import OperatorNotAdminError
from app.modules.staff.backfill import (
    AgentWithoutPermissions,
    BackfillRefusedError,
    PermissionBackfill,
)
from app.modules.staff.types import DEFAULT_AGENT_PERMISSIONS, sorted_permissions
from app.observability import configure_logging
from scripts.staff_operator import (
    NOT_AN_ADMIN,
    add_operator_arguments,
    confirm_off_loop,
    load_settings,
    operator_of,
    report_failure,
    run_to_exit,
)

_DEFAULTS = ", ".join(
    permission.value for permission in sorted_permissions(DEFAULT_AGENT_PERMISSIONS)
)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@dataclass
class Io:
    """The terminal, replaceable in tests."""

    prompt: Callable[[str], str] = input
    out: TextIO = field(default_factory=lambda: sys.stdout)


# What the parser may say as it is: these name flags, never what was typed.
_NAMES_FLAGS_ONLY = re.compile(
    r"the following arguments are required: [a-z|, -]+"
    r"|argument --[a-z]+: "
    r"(expected one argument|not a user id \(a UUID\)|at most \d+ characters)"
)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse repeats most of what it cannot take, and any of it could be an email.
        if _NAMES_FLAGS_ONLY.fullmatch(message) is None:
            message = "something was typed that does not go there (it could be an email: not shown)"
        super().error(message)


def _user_id(raw: str) -> uuid.UUID:
    """argparse prints a type error's message, not the value: it could be an email."""
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise argparse.ArgumentTypeError("not a user id (a UUID)") from None


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = _Parser(
        prog="python -m scripts.agent_permissions",
        description="List the agents with no permission stored, or give one the defaults.",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="check|grant")
    commands.add_parser(
        "check",
        help="List the agents with no permission stored. Reads only.",
        allow_abbrev=False,
    )
    grant = commands.add_parser(
        "grant",
        help="Give one agent with none the permissions a new agent starts with.",
        allow_abbrev=False,
    )
    grant.add_argument(
        "--agent", required=True, type=_user_id, metavar="USER_ID", help="The agent's user id."
    )
    add_operator_arguments(grant)
    grant.add_argument("--yes", action="store_true", help="Non-interactive: skip the prompt.")
    return parser.parse_args(argv)


async def run(argv: Sequence[str], sessions: SessionFactory, io: Io) -> int:
    """0 when the list was printed or the agent has their permissions, 1 on a refusal or a
    failure (printed). Raises SystemExit on bad flags."""
    args = parse_args(argv)
    reads_only = args.command == "check"
    try:
        async with sessions() as session:
            if reads_only:
                agents = await PermissionBackfill(session).agents_without_any()
                print(f"Read from {_address(session)}.", file=io.out)
                _print_check(agents, io.out)
                return 0
            return await _grant(session, args, io)
    except BackfillRefusedError as refusal:
        print(f"Error: {refusal}", file=io.out)
    except OperatorNotAdminError:
        # Before any change, or (demoted or suspended during the prompt) with none made.
        print(f"Error: {NOT_AN_ADMIN}", file=io.out)
    except Exception as error:  # noqa: BLE001 - the boundary: a summary only (report_failure)
        report_failure(error, io.out, entity="agent", reads_only=reads_only)
    return 1


def _address(session: AsyncSession) -> URL:
    """The database the session has read: a checkout falls back to the developer's own, where
    nobody is missing anything either. Only for one that answered: a DATABASE_URL with an
    unescaped @ in its password is cut there, and what is left of the password would show as
    its host or its name."""
    url = session.get_bind().engine.url
    return URL.create("postgresql", host=url.host, port=url.port, database=url.database)


async def _grant(session: AsyncSession, args: argparse.Namespace, io: Io) -> int:
    agent_id: uuid.UUID = args.agent
    backfill = PermissionBackfill(session)
    # Before anything else: an unknown or non-admin operator changes nothing.
    try:
        operator = await operator_of(session, args)
        needed = await backfill.needs_defaults(agent_id)
    finally:
        await session.rollback()
    if needed:
        print(
            f"Will give agent {agent_id} the permissions a new agent starts with: {_DEFAULTS}.",
            file=io.out,
        )
        # Off the event loop: no row is locked while the operator reads, and the grant checks
        # everything again.
        if not (args.yes or await confirm_off_loop(lambda: _confirmed(io))):
            raise BackfillRefusedError("Not confirmed; nothing changed.")
        needed = await backfill.grant_defaults(agent_id, operator)
    if needed:
        print(f"Agent {agent_id} now has them.", file=io.out)
    else:
        print(f"Agent {agent_id} has permissions stored already: nothing to do.", file=io.out)
    return 0


def _print_check(agents: Sequence[AgentWithoutPermissions], out: TextIO) -> None:
    missed = [agent for agent in agents if not agent.taken_away]
    on_purpose = [agent for agent in agents if agent.taken_away]
    if missed:
        print(
            f"Agents with no permission stored: {len(missed)}. The API refuses them every panel "
            "route that asks for one. Give each the ones a new agent starts with "
            f"({_DEFAULTS}):",
            file=out,
        )
        for agent in missed:
            print(_line(agent), file=out)
        print(
            "  python -m scripts.agent_permissions grant --agent <user id> "
            "--operator <admin email>",
            file=out,
        )
    else:
        print("No agent is missing their permissions: nothing to do.", file=out)
    if on_purpose:
        print(
            f"Agents whose permissions an admin turned off: {len(on_purpose)}. Nothing to repair:",
            file=out,
        )
        for agent in on_purpose:
            print(_line(agent), file=out)


def _line(agent: AgentWithoutPermissions) -> str:
    return f"  {agent.id}  {agent.status.value}  made {agent.created_at.date().isoformat()}"


def _confirmed(io: Io) -> bool:
    try:
        return io.prompt("Proceed? [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:  # no terminal to answer (a piped run): not confirmed
        return False


async def _main(argv: Sequence[str]) -> int:
    settings = load_settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)
    try:
        return await run(argv, create_session_factory(engine), Io())
    finally:
        await engine.dispose()


def main() -> None:
    argv = sys.argv[1:]
    reads_only = argv[:1] == ["check"]
    sys.exit(run_to_exit(lambda: _main(argv), entity="agent", reads_only=reads_only))


if __name__ == "__main__":
    main()
