"""The addresses of a support ticket's email thread (#878): the Reply-To a staff reply carries
while email answers are taken, and the reply tokens found among a received mail's recipients.

The token is the ticket's (`support_tickets.reply_token`): 128 random bits in lower-case hex, a
secret. It rides in the local part after a plus, `<local>+<token>@<domain>` of SUPPORT_REPLY_TO,
which is how a mailbox is given a tag. Nothing here logs."""

import re
from collections.abc import Iterable
from email.utils import parseaddr
from typing import Final

from app.config import SUPPORT_REPLY_TOKEN_LENGTH
from app.modules.support.inbound_text import clean_line

_TOKEN: Final = re.compile(rf"[0-9a-f]{{{SUPPORT_REPLY_TOKEN_LENGTH}}}")
# The longest string looked at for an address: one is 254 characters at most (RFC 5321), a
# display name comes on top.
_ADDRESS_MAX: Final = 320


def reply_address(reply_to: str, token: str) -> str:
    """The Reply-To of a ticket's replies: SUPPORT_REPLY_TO with the token added to its local
    part after a plus (a local part that has a plus already keeps it)."""
    local, _, domain = reply_to.rpartition("@")
    return f"{local}+{token}@{domain}"


def reply_tokens(recipients: Iterable[str], reply_to: str) -> set[str]:
    """The reply tokens among `recipients`: of each address on SUPPORT_REPLY_TO's domain whose
    local part is SUPPORT_REPLY_TO's, a plus and a token. Letter case is ignored (a mail app may
    change it); anything else about the address must be exact."""
    local, _, domain = reply_to.lower().rpartition("@")
    prefix = f"{local}+"
    found: set[str] = set()
    for recipient in recipients:
        address = address_of(recipient)
        if address is None:
            continue
        name, _, host = address.lower().rpartition("@")
        if host == domain and name.startswith(prefix) and _TOKEN.fullmatch(name[len(prefix) :]):
            found.add(name[len(prefix) :])
    return found


def address_of(value: str) -> str | None:
    """The address alone in `value` ("a@b.c" or "Name <a@b.c>"), as written; None without one.
    A display name is dropped here and goes nowhere: it is a stranger's free text."""
    if len(value) > _ADDRESS_MAX:
        return None
    address = clean_line(parseaddr(value)[1], max_chars=_ADDRESS_MAX)
    return address if "@" in address and " " not in address else None
