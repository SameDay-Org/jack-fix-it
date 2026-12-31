"""The addresses of a support ticket's email thread (#878): the Reply-To a staff reply carries
while email answers are taken, and the reply tokens found among a received mail's recipients.

The token is the ticket's (`support_tickets.reply_token`): 128 random bits in lower-case hex, a
secret. It rides in the local part after a plus, `<local>+<token>@<domain>` of SUPPORT_REPLY_TO,
which is how a mailbox is given a tag. Nothing here logs."""

import re
import unicodedata
from collections.abc import Iterable
from typing import Final

from app.config import SUPPORT_REPLY_TOKEN_LENGTH

_TOKEN: Final = re.compile(rf"[0-9a-f]{{{SUPPORT_REPLY_TOKEN_LENGTH}}}")
# What never reaches the table or the panel: NUL (Postgres refuses it) and the other C0 and C1
# controls but tab and line feed, a lone surrogate (JSON can carry one, UTF-8 cannot), the
# direction overrides and isolates (they reorder what a reader sees) and the byte order mark.
UNSAFE_CHARACTERS: Final = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069\ufeff]"
)
# What a reader does not see, and is no space: what Unicode says is drawn as nothing
# (Default_Ignorable_Code_Point in https://www.unicode.org/Public/16.0.0/ucd/DerivedCoreProperties.txt:
# zero-width and format marks, but also a few that `unicodedata` calls letters or accents), the
# controls, lone surrogates, the marks of an annotation and the blank of Braille.
_UNSEEN: Final = (
    "\x00-\x1f\x7f-\x9f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f"
    "\u202a-\u202e\u2060-\u206f\u2800\u3164\ud800-\udfff\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb"
    "\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff"
)
_UNSEEN_CHARACTERS: Final = re.compile(f"[{_UNSEEN}]")
# A character that a reader sees; a new emoji that this Python does not know yet is one.
SEEN: Final = re.compile(rf"[^\s{_UNSEEN}]")
# The two letters that have a dot, without it.
_DOTLESS: Final = {0x0131: "i", 0x0237: "j"}
# An address, whole: one "@", no space and no bracket. The wide "@" and the small one read as it:
# "support@ours.com@theirs.com" would show our address.
_ADDRESS: Final = re.compile(r"[^\s<>@\uff20\ufe6b]+@[^\s<>@\uff20\ufe6b]+")
# What may stand between two characters of an address that a mail app broke: a line break with the
# marks of a quote, a soft break of quoted-printable, a character that does not show. That is
# whatever is not a-z or 0-9: a list of them is slow to compile, and each mail has its token.
_BROKEN: Final = "[^0-9a-z]*+"
# The same in another ticket's address, whose token nobody here knows: less, for what is taken out
# may be a person's words. What does not show, and a line break with the marks of a quote; a space
# alone is a person's.
_HIDDEN: Final = rf"(?!\s)[{_UNSEEN}]"
_WRAPPED: Final = rf"(?:{_HIDDEN}|=?\n[\s>]*+)*+"
_LINE_BREAKS_MAX: Final = 2  # in one address: numbers on a line each are no token
# At the end of a text that a limit cut, any of it.
_CUT: Final = rf"[\s>={_UNSEEN}]*+"
_FLAGS: Final = re.IGNORECASE


def reply_address(reply_to: str, token: str) -> str:
    """The Reply-To of a ticket's replies: SUPPORT_REPLY_TO with the token added to its local
    part after a plus (a local part that has a plus already keeps it)."""
    local, _, domain = reply_to.rpartition("@")
    return f"{local}+{token}@{domain}"


def reply_tokens(recipients: Iterable[str], reply_to: str) -> set[str]:
    """The reply tokens among `recipients`: of each address on SUPPORT_REPLY_TO's domain whose
    local part is SUPPORT_REPLY_TO's, a plus and a token. Letter case and what does not show are
    ignored (a mail app may change them); anything else about the address must be exact."""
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
    """The address alone in `value` ("a@b.c", "Name <a@b.c>" or the old "a@b.c (Name)"), as a
    reader sees it: as written, without what does not show, which would let a stranger's address
    read as another one, ours too. None without one. The display name, all that stands before the
    last "<", is dropped here and goes nowhere: it is a stranger's free text, whatever it holds (a
    line break, a comma, another address)."""
    line = clean_line(value, max_chars=len(value))
    if "<" in line:
        address = line.rpartition("<")[2].partition(">")[0].strip()
    else:
        address = line.partition(" (")[0]
    address = _UNSEEN_CHARACTERS.sub("", address)
    return address if _ADDRESS.fullmatch(address) else None


def reads_as_ours(address: str, ours: Iterable[str]) -> bool:
    """Whether a reader may take `address` for one of `ours`, alone or with a tag after a plus (a
    ticket's address is one): it has the same letters and digits in the same order. Not a letter
    that only looks like one of ours, of another alphabet say: whoever shows an address says that
    nobody verified it."""
    name, _, host = _letters(address).rpartition("@")
    for own in ours:
        own_name, _, own_host = _letters(own).rpartition("@")
        if host == own_host and f"{name}+".startswith(f"{own_name}+"):
            return True
    return False


def _letters(address: str) -> str:
    """The letters and digits of `address`, with its "+" and "@": in lower case, without accents
    (an "i" has its dot, or not), and plain, for Unicode has whole alphabets that read the same
    (the mathematical ones). Left out is what a reader may not notice: a dot, a quote, which of a
    dozen hyphens it is."""
    plain = unicodedata.normalize("NFKD", address).lower().translate(_DOTLESS)
    return "".join(char for char in plain if char.isalnum() or char in "+@")


def without_tokens(text: str, reply_to: str, token: str) -> str:
    """`text` without the reply tokens a mail app copies into it (a quoted mail's "To:" line):
    of any ticket, after SUPPORT_REPLY_TO's local part, which stays, whatever comes next (some
    apps show that part alone, as the name) and however `_WRAPPED` breaks it; and `token`, the
    ticket's own, wherever it is and however `_BROKEN` breaks it. Letter case is ignored."""
    whole = SUPPORT_REPLY_TOKEN_LENGTH
    tagged = rf"{_tagged(reply_to, (whole, whole), between=_WRAPPED)}(?![0-9a-f])"
    text = re.sub(tagged, _without_tag, text, flags=_FLAGS)
    own = re.compile(_BROKEN.join(token), re.IGNORECASE)
    # Again, with a mark in its place: one typed around another closed up when that one went.
    return own.sub("\ufffd", own.sub("", text))


def _without_tag(found: re.Match[str]) -> str:
    return found[0] if found[0].count("\n") > _LINE_BREAKS_MAX else found[1]


def without_cut_token(text: str, reply_to: str) -> str:
    """`text`, which a limit cut, without the start of a token that it ends with, after
    SUPPORT_REPLY_TO's local part. (Fewer than eight characters are nobody's key.)"""
    start = _tagged(reply_to, (8, SUPPORT_REPLY_TOKEN_LENGTH - 1), between=_CUT)
    return re.sub(rf"{start}{_CUT}\Z", r"\1", text, flags=_FLAGS)


def with_whole_addresses(text: str, reply_to: str, *, mark: str) -> str:
    """`text` without the `mark`s, a character, that stand inside a ticket's address, alone or
    beside what does not show. For whoever makes a line break of a mark: in two lines the address
    says no more whose a quoted mail is."""
    if mark not in text:
        return text
    whole, between = SUPPORT_REPLY_TOKEN_LENGTH, rf"(?:{re.escape(mark)}|{_HIDDEN})*+"
    host = between.join(map(re.escape, f"@{reply_to.rpartition('@')[2]}"))
    address = rf"{_tagged(reply_to, (whole, whole), between=between)}(?:{between}{host})?"
    return re.sub(address, lambda found: found[0].replace(mark, ""), text, flags=_FLAGS)


def _tagged(reply_to: str, digits: tuple[int, int], *, between: str = "") -> str:
    """The pattern of SUPPORT_REPLY_TO's local part, its group, with a plus and from so many to so
    many `digits` of a token. `between` is what may stand between any two of the characters."""
    plus = rf"(?:\+|%{between}2{between}b)"  # as in an address, or in a link to one
    local = between.join(
        plus if char == "+" else re.escape(char) for char in reply_to.rpartition("@")[0]
    )
    least, most = digits
    return rf"({local}){between}{plus}(?:{between}[0-9a-f]){{{least},{most}}}"


def clean_line(value: str, *, max_chars: int) -> str:
    """`value` as one inert line: no control character, line break or direction override, its
    spaces collapsed, cut to `max_chars`."""
    return " ".join(UNSAFE_CHARACTERS.sub("", value).split())[:max_chars]
