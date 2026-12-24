"""The text of a person's email answer, as the panel keeps it (#878): plain, inert, bounded.

Everything here takes text a stranger wrote and returns text. Nothing is rendered, fetched,
rewritten or interpreted: an HTML-only mail is reduced to its text nodes, a link keeps its words
and loses its address, an image leaves nothing.

`message_text`: the mail's own text (its `text` part; its `html` reduced, when it has no text
part), cleaned, without the quoted mail and the signature under it, and cut to a length. It says
too when there was nothing else in it (`MessageText.own`): a picture sent alone still comes with
the quote of our mail, or with the line a phone adds. What a mail app writes in a picture's place
("[image: IMG_2034.png]") is a file's name, not the person's words, and is taken out.

TAKING THE QUOTE OFF is best effort, and errs on keeping it: a quote left in is noise, a person's
sentence taken out is an answer nobody reads. So:
- only a mail of THIS thread goes: the line that opens the quote names us, or the person this
  mail is from. A forwarded mail, a third person's words, a list with "From: 12 Main St" stay;
- a quote with lines marked with ">" goes only when nothing was written under it or between its
  lines. One with none (Outlook, Yahoo) runs to the end of the mail. Either stays when the words
  above it say that the answer is below, or in another color;
- when nothing is left, the whole text stays.
What no rule can tell: an answer typed inside a quote that is not marked, with nothing above it
that says so. The whole mail is in the support mailbox.

A quoted header may hold the ticket's reply address: its token, a secret, is taken out.

Every step is linear in the input: lines are tested with `str` methods against short fixed marks,
a line longer than `_MARK_LINE_MAX` is only text, a pattern repeats one class of characters or a
bounded number of times, HTML is walked once with `str.find`, and both the text and the elements
read are bounded.
"""

import html
import re
import string
import unicodedata
from dataclasses import dataclass, field
from typing import Final

from app.modules.support.addresses import UNSAFE_CHARACTERS, without_tokens

# The characters of a mail's text that are parsed: far above the kept length, so a long quote
# under a short answer is still recognized; the rest is dropped unread.
PARSE_INPUT_MAX: Final = 200_000
# The elements of an HTML part that are walked: far above a real mail's few thousand.
MARKUP_STEPS_MAX: Final = 50_000
# A line longer than this is never compared with a mark: it is text, whatever it says.
_MARK_LINE_MAX: Final = 400

_BLANK_LINES: Final = re.compile(r"\n{3,}")
# What ends a line: besides the usual two, the breaks a pasted text may hold (a vertical tab, a
# form feed, NEL, U+2028, U+2029). Removed instead, they would join the numbers on their sides.
_LINE_BREAKS: Final = re.compile("\r\n|[\r\x0b\x0c\x85\u2028\u2029]")
# What a mail app writes in the text part in a picture's place: Gmail "[image: IMG_2034.png]" (the
# name may hold brackets of its own), Outlook "[cid:image001.png@01DB]", Apple U+FFFC.
_PICTURE: Final = re.compile(
    r"\ufffc|\[(?:image|cid):(?:[^\[\]\n]|\[[^\[\]\n]{0,40}\]){1,300}\]", re.IGNORECASE
)

# "On Tue, 23 Dec 2026 at 10:00, Name <address> wrote:", as mail apps write it above a quote, in
# English, Spanish, Portuguese and French.
_ATTRIBUTION_STARTS: Final = ("on ", "el ", "em ", "le ")
_ATTRIBUTION_ENDS: Final = ("wrote:", "escribió:", "escribio:", "escreveu:", "a écrit :", "écrit:")
_ORIGINAL_MESSAGE: Final = ("original message", "mensaje original", "mensagem original")
# Outlook's header block above a quote: "From: ..." then "Sent: ..." and "To: ..." or "Subject:".
_BLOCK_FROM: Final = ("from:", "de:", "de :")
_BLOCK_WHEN: Final = (
    "sent:",
    "date:",
    "date :",
    "enviado:",
    "enviado el:",
    "enviado em:",
    "enviada em:",
    "fecha:",
    "data:",
    "envoyé :",
)
_BLOCK_WHO: Final = ("to:", "subject:", "para:", "asunto:", "assunto:", "à :", "objet :")
_BLOCK_LINES: Final = 5
# What says, above a quote, that the answer is inside it.
_BELOW: Final = re.compile(
    r"\b(?:below|inline|abajo|debajo|abaixo|in (?:red|blue|green|bold|caps)"
    r"|en (?:rojo|azul|verde|negrita)|em (?:vermelho|azul|verde|negrito))\b",
    re.IGNORECASE,
)
_BELOW_MAX: Final = 300
# The signature delimiter (RFC 3676). Without its space, "--" is a line a person draws.
_SIGNATURE: Final = "-- "
_SIGNATURE_LINES_MAX: Final = 12
# What the line that a mail app draws above a quote is made of ("________").
_RULE: Final = "_-="
# A line a mail app adds under an answer. Longer than the maximum, it may be a sentence ("Sent
# from my wife's phone, my number is ...").
_DEVICE_LINES: Final = (
    "sent from my ",
    "sent from mail for ",
    "sent from outlook",
    "sent from yahoo mail",
    "enviado desde mi ",
    "enviado desde outlook",
    "enviado desde yahoo mail",
    "enviado do meu ",
    "envoyé de mon ",
    "get outlook for ",
    "obtener outlook para ",
)
_DEVICE_LINE_MAX: Final = 40


@dataclass(frozen=True)
class Thread:
    """What a quoted mail of the thread is known by."""

    # Of those who write in it: ours, and the one this mail is from. Lower case.
    addresses: frozenset[str] = field(repr=False)
    name: str | None  # ours, as a mail app shows it (EMAIL_FROM's); lower case
    reply_to: str  # SUPPORT_REPLY_TO, which the tokens are added to

    def has_address(self, mark: str) -> bool:
        return any(address in mark for address in self.addresses)

    def has_author(self, mark: str) -> bool:
        return self.has_address(mark) or (self.name is not None and self.name in mark)


@dataclass(frozen=True)
class MessageText:
    body: str = field(repr=False)
    truncated: bool  # the mail's text was longer than what is kept
    # False when nothing was found but a quote of the thread, a signature or a phone's line: `body`
    # is then all of it, for the person may have written where no rule looks.
    own: bool


def message_text(
    text: str | None, html_body: str | None, *, thread: Thread, max_chars: int
) -> MessageText | None:
    """The person's words from a mail's `text` (or, without one, its `html`), at most `max_chars`
    characters; None when the mail has no words at all."""
    whole = _clean(text or "")
    if not _has_words(whole):
        whole = _clean(html_to_text(html_body or ""))
    if not _has_words(whole):
        return None
    whole = without_tokens(whole, thread.reply_to)
    own = "\n".join(_own_lines(whole.split("\n"), thread))
    has_own = _has_words(own)
    kept = _BLANK_LINES.sub("\n\n", own if has_own else whole).strip()
    return MessageText(body=kept[:max_chars].rstrip(), truncated=len(kept) > max_chars, own=has_own)


def _clean(text: str) -> str:
    text = _LINE_BREAKS.sub("\n", text[:PARSE_INPUT_MAX])
    return UNSAFE_CHARACTERS.sub("", _PICTURE.sub("", text))


def _has_words(text: str) -> bool:
    """Whether anything in `text` shows: a character that is not a space, a control or a format
    mark (a zero-width space is none of the first two and still shows nothing). One that this
    Python's Unicode does not know yet, a new emoji, shows."""
    return any(
        not char.isspace() and unicodedata.category(char) not in ("Cc", "Cf", "Cs") for char in text
    )


def _own_lines(lines: list[str], thread: Thread) -> list[str]:
    """`lines` without the quoted mail, the signature (under the quote or above it) and the line
    a phone adds."""
    lines = _without_signature(lines)
    start = _quote_start(lines, thread)
    if start < len(lines):
        lines = _trimmed(lines[:start], _RULE)
    lines = _without_signature(_trimmed(lines))
    if lines and _is_device_line(lines[-1]):
        lines = _trimmed(lines[:-1])
    return lines


def _trimmed(lines: list[str], rule: str = "") -> list[str]:
    """`lines` without the blank ones at the end, and those of nothing but `rule`'s characters."""
    end = len(lines)
    while end and not lines[end - 1].strip().strip(rule):
        end -= 1
    return lines[:end]


def _without_signature(lines: list[str]) -> list[str]:
    """`lines` up to the delimiter of a signature: a few lines at the end."""
    first = max(0, len(lines) - 1 - _SIGNATURE_LINES_MAX)
    for index in range(len(lines) - 1, first - 1, -1):
        if lines[index] == _SIGNATURE:
            return _trimmed(lines[:index])
    return lines


def _is_device_line(line: str) -> bool:
    mark = _mark(line).partition("<http")[0]  # "Get Outlook for iOS<https://...>"
    return (
        len(mark) <= _DEVICE_LINE_MAX and mark.startswith(_DEVICE_LINES) and not mark.endswith(".")
    )


def _quote_start(lines: list[str], thread: Thread) -> int:
    """The index of the line that opens a quoted mail of the thread; len(lines) when none does,
    or when the person's words are, or may be, inside it."""
    last_marked = max((n for n, line in enumerate(lines) if _is_quoted(line)), default=-1)
    for index in range(len(lines)):
        length = _attribution_length(lines, index, thread)
        if length == 0 and not _opens_block(lines, index, thread):
            continue
        after = index + max(length, 1)
        by_mail_app = _quoted_next(lines, after) or thread.has_address(_joined(lines[index:after]))
        if length and not by_mail_app:
            continue  # "On Dec 20 John Got It wrote:" and no quote: a sentence of theirs
        # Marked anywhere: the person may have written right under the opening line.
        between = last_marked >= index and _has_own_words(lines[after:])
        return len(lines) if between or _says_below(lines[:index]) else index
    return len(lines)


def _attribution_length(lines: list[str], index: int, thread: Thread) -> int:
    """How many lines from `index` say "On <date>, <someone of the thread> wrote:" (a mail app
    breaks a long one in two); 0 when they do not."""
    first = _mark(lines[index])
    if not _starts_attribution(first):
        return 0
    if first.endswith(_ATTRIBUTION_ENDS):
        return 1 if thread.has_author(first) else 0
    whole = _joined(lines[index : index + 2])
    if not whole.endswith(_ATTRIBUTION_ENDS) or not thread.has_author(whole):
        return 0
    # The second line may be a whole one, right under a sentence ("On Monday 21 works for me.").
    return 0 if _starts_attribution(_mark(lines[index + 1])) else 2


def _starts_attribution(mark: str) -> bool:
    return mark.startswith(_ATTRIBUTION_STARTS) and any(char.isdigit() for char in mark)


def _quoted_next(lines: list[str], after: int) -> bool:
    """Whether the first line from `after` that is not blank is marked with ">"."""
    for number in range(after, len(lines)):
        if lines[number].strip():
            return _is_quoted(lines[number])
    return False


def _is_quoted(line: str) -> bool:
    return line.lstrip().startswith(">")


def _has_own_words(lines: list[str]) -> bool:
    return any(not _is_quoted(line) and _has_words(line) for line in lines)


def _says_below(lines: list[str]) -> bool:
    return _BELOW.search("\n".join(lines)[-_BELOW_MAX:]) is not None


def _opens_block(lines: list[str], index: int, thread: Thread) -> bool:
    """Whether the line at `index` opens the header of a quoted mail of the thread: "Original
    message", or "From: <someone of the thread>" with a date line and a recipient or subject
    line under it."""
    head = lines[index][:_MARK_LINE_MAX].lstrip("> \t").lower()
    if head.startswith("--") and head.strip("-_ ").startswith(_ORIGINAL_MESSAGE):
        # Samsung writes the header on the same line, others on the next ones.
        return thread.has_author(head) or thread.has_author(
            _joined(lines[index + 1 : index + 1 + _BLOCK_LINES])
        )
    mark = _mark(lines[index])
    if not mark.startswith(_BLOCK_FROM) or not thread.has_author(mark):
        return False
    under = [_mark(line) for line in lines[index + 1 : index + 1 + _BLOCK_LINES]]
    return any(line.startswith(_BLOCK_WHEN) for line in under) and any(
        line.startswith(_BLOCK_WHO) for line in under
    )


def _mark(line: str) -> str:
    """The line as the marks are compared with it: without a quote's ">" and the stars of bold
    text, its spaces (a no-break one too) made single, in lower case; empty when it is too long
    to be a mark."""
    if len(line) > _MARK_LINE_MAX:
        return ""
    return " ".join(line.lstrip("> \t").replace("*", "").split()).lower()


def _joined(lines: list[str]) -> str:
    return " ".join(_mark(line) for line in lines)


# The elements whose content is not text a person wrote. (Not `head`: its end tag is optional.)
_UNREAD: Final = ("script", "style", "title", "template")
_UNREAD_END: Final = {name: re.compile(rf"</{name}\s*>", re.IGNORECASE) for name in _UNREAD}
# The elements that end a line.
_BLOCKS: Final = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
)
_TAG_NAME: Final = re.compile(r"/?\s*([A-Za-z][A-Za-z0-9]{0,31})")
# What makes a "<" the start of markup. Before anything else it is text ("under <$100").
_MARKUP_AFTER: Final = frozenset(string.ascii_letters + "/!?")
# A numeric reference with more digits than any character has: `html.unescape` raises on one of
# thousands (Python bounds what `int` reads).
_LONG_REFERENCE: Final = re.compile(r"&#[0-9]{8,};?")


def html_to_text(markup: str) -> str:
    """The text nodes of `markup`, one line per block, a quoted block's lines starting with ">":
    at most PARSE_INPUT_MAX characters of them, from at most MARKUP_STEPS_MAX elements. One
    pass, every search moving forward from the last, so the time grows with the length whatever
    the markup is (nothing closed, a thousand comments, a tag that never ends). Markup that is
    wrong costs tidiness at most: what comes out is text either way."""
    lines: list[str] = []
    line: list[str] = []
    quoted = gathered = position = 0

    def end_line() -> None:
        # A character in its place: without one, what is around it could form another.
        decoded = html.unescape(_LONG_REFERENCE.sub("\ufffd", "".join(line)))
        words = " ".join(decoded.split())
        line.clear()
        if words:
            lines.append(f"> {words}" if quoted else words)
        elif lines and lines[-1]:
            lines.append("")

    for _ in range(MARKUP_STEPS_MAX):
        opening = markup.find("<", position)
        text_end = len(markup) if opening == -1 else opening
        text = markup[position : min(text_end, position + PARSE_INPUT_MAX - gathered)]
        line.append(text)
        gathered += len(text)
        if opening == -1 or gathered >= PARSE_INPUT_MAX:
            break
        if markup[opening + 1 : opening + 2] not in _MARKUP_AFTER:
            line.append("<")
            gathered += 1
            position = opening + 1
            continue
        if markup.startswith("<!--", opening):
            closing = markup.find("-->", opening + 4)
            if closing == -1:
                break
            position = closing + 3
            continue
        closing = markup.find(">", opening + 1)
        if closing == -1:
            break  # a tag that never ends: the rest is markup
        position = closing + 1
        named = _TAG_NAME.match(markup, opening + 1, closing)
        if named is None:
            continue  # "<!doctype", "<?xml", "</>": not an element
        name, is_end = named.group(1).lower(), markup.startswith("/", opening + 1)
        if name in _UNREAD_END and not is_end:
            end = _UNREAD_END[name].search(markup, position)
            if end is None:
                break
            position = end.end()
        elif name in _BLOCKS:
            end_line()
            if name == "blockquote":
                quoted = max(0, quoted - 1) if is_end else quoted + 1
    end_line()
    return "\n".join(lines)
