"""Every write of a staff reply's row is guarded by the claim it belongs to (#797 B6).

A late answer of an older claim must never overwrite what a newer claim did, so each UPDATE of
`support_ticket_replies` compares the claim token (`claim_seq`) in its WHERE. This test is the
tripwire for the class: a new UPDATE of the reply row anywhere in `app/` without the guard (or
a new place that assigns `email_status` on a loaded reply) fails here, and must be reasoned about
and listed in the PR's table of writers.
"""

import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
STATEMENT = re.compile(r"update\(\s*SupportTicketReply\s*\)(.*?)\.execution_options", re.DOTALL)
# The statements of the one repository that writes the row, by the method that holds them.
GUARDED = {"mark_unconfirmed", "claim_attempt", "finish_attempt"}


def python_files() -> list[Path]:
    return [path for path in APP.rglob("*.py") if "__pycache__" not in path.parts]


def test_every_update_of_the_reply_row_compares_the_claim() -> None:
    found: dict[str, int] = {}
    for path in python_files():
        text = path.read_text(encoding="utf-8")
        for match in STATEMENT.finditer(text):
            statement = match.group(1)
            method = re.findall(r"async def (\w+)\(", text[: match.start()])[-1]
            found[f"{path.name}:{method}"] = found.get(f"{path.name}:{method}", 0) + 1
            assert "SupportTicketReply.claim_seq ==" in statement, (
                f"{path.name}:{method} updates a reply without comparing its claim"
            )
            assert "SupportTicketReply.send_attempts ==" in statement, (
                f"{path.name}:{method} updates a reply without comparing its attempt"
            )
    assert found == {f"repository.py:{name}": 1 for name in GUARDED}


def test_no_one_assigns_the_status_of_a_loaded_reply() -> None:
    """The ORM would write a plain `UPDATE ... WHERE id`: no claim in it."""
    offenders = [
        f"{path.name}:{number}"
        for path in python_files()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(
            r"\b(reply|stored|row|earlier|winner)\.(email_status|claim_seq|send_attempts)\s*=[^=]",
            line,
        )
    ]
    assert offenders == []
