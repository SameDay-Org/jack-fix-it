"""The text of a person's email answer, as the panel keeps it (#878): plain, inert, bounded.

Everything here takes text a stranger wrote and returns text. Nothing is rendered, fetched,
rewritten or interpreted: an HTML-only mail is reduced to its text nodes, a link keeps its words
and loses its address, an image leaves nothing.

- `message_text`: the mail's own text (its `text` part; its `html` reduced, when it has no text
  part), cleaned, with the quoted history and the signature taken off as far as a few fixed
  marks allow, and cut to a length. BEST EFFORT, and never at the cost of the person's words: if
  taking the quote off leaves nothing (an answer written under the quote, or between its lines),
  the whole text is kept.
- `clean_line`: one line of a stranger's text (the sender's address) with nothing in it that
  could break out of a line.

Every step is linear in the input: lines are tested with `str` methods against short fixed marks
(no pattern with nested or unbounded repeats), a line longer than `_MARK_LINE_MAX` is never tested
at all, HTML is walked once with `str.find`, and the input is cut to `PARSE_INPUT_MAX` first.
"""

import html
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Final

# The characters of a mail that are parsed: far above the kept length, so a long quote under a
# short answer is still recognized; the rest is dropped unread.
PARSE_INPUT_MAX: Final = 200_000
# A line longer than this is never compared with a mark: it is text, whatever it says.
_MARK_LINE_MAX: Final = 400

# What never reaches the table or the panel: NUL (Postgres refuses it) and the other C0 and C1
# controls but tab and line feed, a lone surrogate (JSON can carry one, UTF-8 cannot), the
# direction overrides and isolates (they reorder what a reader sees) and the byte order mark.
_UNSAFE: Final = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069\ufeff]"
)
_BLANK_LINES: Final = re.compile(r"\n{3,}")

# "On Tue, 23 Dec 2026 at 10:00, Name <address> wrote:", as mail apps write it above a quote,
# in the languages the product speaks (and Portuguese, the BDC's).
_ATTRIBUTION_STARTS: Final = ("on ", "el ", "em ", "le ")
_ATTRIBUTION_ENDS: Final = ("wrote:", "escribió:", "escribio:", "escreveu:")
_ORIGINAL_MESSAGE: Final = (
    "original message",
    "mensaje original",
    "mensagem original",
    "forwarded message",
    "mensaje reenviado",
    "mensagem encaminhada",
)
# Outlook's header block above a quote: "From: ..." then "Sent: ..." and "To: ..." or "Subject:".
_BLOCK_FROM: Final = ("from:", "de:")
_BLOCK_WHEN: Final = ("sent:", "date:", "enviado:", "enviado el:", "fecha:", "data:")
_BLOCK_WHO: Final = ("to:", "para:", "subject:", "asunto:", "assunto:")
_BLOCK_LINES: Final = 5
# A line a phone adds under an answer.
_DEVICE_LINES: Final = (
    "sent from my ",
    "enviado desde mi ",
    "enviado do meu ",
    "get outlook for ",
    "obtener outlook para ",
)


@dataclass(frozen=True)
class MessageText:
    body: str = field(repr=False)
    truncated: bool  # the mail's text was longer than what is kept


def message_text(text: str | None, html_body: str | None, *, max_chars: int) -> MessageText | None:
    """The person's words from a mail's `text` (or, without one, its `html`), at most `max_chars`
    characters; None when the mail has no words at all."""
    source = text if text is not None and _has_words(text[:PARSE_INPUT_MAX]) else None
    if source is None and html_body is not None:
        source = html_to_text(html_body[:PARSE_INPUT_MAX])
    if source is None:
        return None
    whole = _clean(source[:PARSE_INPUT_MAX])
    own = _without_quote(whole)
    kept = own if _has_words(own) else whole
    kept = _BLANK_LINES.sub("\n\n", kept).strip()
    if not _has_words(kept):
        return None
    return MessageText(body=kept[:max_chars].rstrip(), truncated=len(kept) > max_chars)


def clean_line(value: str, *, max_chars: int) -> str:
    """`value` as one inert line: no control character, line break or direction override, its
    spaces collapsed, cut to `max_chars`."""
    return " ".join(_UNSAFE.sub("", value).split())[:max_chars]


def _clean(text: str) -> str:
    return _UNSAFE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def _has_words(text: str) -> bool:
    """Whether anything in `text` shows: a character that is not a space, a control or a format
    mark (a zero-width space is none of the first two and still shows nothing)."""
    return any(
        not char.isspace() and unicodedata.category(char) not in ("Cc", "Cf", "Cs", "Cn")
        for char in text
    )


def _without_quote(text: str) -> str:
    """`text` up to the first mark of a quoted mail or of a signature, without the quoted lines
    and the device line left at its end."""
    lines = text.split("\n")
    kept = lines[: _first_mark(lines)]
    while kept and (_is_filler(kept[-1]) or kept[-1].lstrip().startswith(">")):
        kept.pop()
    if kept and _marked(kept[-1]).startswith(_DEVICE_LINES):
        kept.pop()
    return "\n".join(kept)


def _is_filler(line: str) -> bool:
    """A blank line, or a rule a mail app draws above a quote ("________")."""
    return not line.strip("_-=* \t")


def _first_mark(lines: list[str]) -> int:
    """The index of the first line that starts a quote or a signature; len(lines) without one."""
    for index, line in enumerate(lines):
        mark = _marked(line)
        if not mark:
            continue
        if line.rstrip("\n") in ("-- ", "--"):  # the signature delimiter (RFC 3676)
            return index
        if mark.startswith("--") and mark.strip("-_ ").startswith(_ORIGINAL_MESSAGE):
            return index
        following = _marked(lines[index + 1]) if index + 1 < len(lines) else ""
        if _is_attribution(mark) or (following and _is_attribution(f"{mark} {following}")):
            return index
        if mark.startswith(_BLOCK_FROM) and _is_header_block(lines, index):
            return index
    return len(lines)


def _marked(line: str) -> str:
    """The line as the marks are compared with it: trimmed, lower case; empty when it is too
    long to be a mark."""
    return line.strip().lower() if len(line) <= _MARK_LINE_MAX else ""


def _is_attribution(mark: str) -> bool:
    """ "On <date>, <someone> wrote:": it starts and ends as one, and names a date or an address
    (a sentence of the person's own that happens to end in "wrote:" has neither)."""
    return (
        len(mark) <= _MARK_LINE_MAX
        and mark.startswith(_ATTRIBUTION_STARTS)
        and mark.endswith(_ATTRIBUTION_ENDS)
        and ("@" in mark or any(char.isdigit() for char in mark))
    )


def _is_header_block(lines: list[str], start: int) -> bool:
    """Whether the "From:" line at `start` opens a quoted mail's header: a date line and a
    recipient or subject line follow within a few lines."""
    block = [_marked(line) for line in lines[start + 1 : start + 1 + _BLOCK_LINES]]
    return any(line.startswith(_BLOCK_WHEN) for line in block) and any(
        line.startswith(_BLOCK_WHO) for line in block
    )


# The elements whose content is not text a person wrote.
_UNREAD: Final = ("script", "style", "head", "title", "template")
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


def html_to_text(markup: str) -> str:
    """The text nodes of `markup`, one line per block, a quoted block's lines starting with
    ">". One pass, every search moving forward from the last, so the time grows with the length
    whatever the markup is (nothing closed, a thousand comments, a tag that never ends). Markup
    that is wrong costs tidiness at most: what comes out is text either way."""
    lines: list[str] = []
    line: list[str] = []
    quoted = 0

    def end_line() -> None:
        words = " ".join(html.unescape("".join(line)).split())
        line.clear()
        if words:
            lines.append(f"> {words}" if quoted else words)
        elif lines and lines[-1]:
            lines.append("")

    position, length = 0, len(markup)
    while position < length:
        opening = markup.find("<", position)
        if opening == -1:
            line.append(markup[position:])
            break
        line.append(markup[position:opening])
        if markup.startswith("<!--", opening):
            closing = markup.find("-->", opening + 4)
            position = length if closing == -1 else closing + 3
            continue
        closing = markup.find(">", opening + 1)
        if closing == -1:
            break  # a tag that never ends: the rest is markup
        position = closing + 1
        tag = markup[opening + 1 : closing]
        named = _TAG_NAME.match(tag)
        if named is None:
            continue  # "<!doctype", "<?xml", "< 3": not an element
        name, is_end = named.group(1).lower(), tag.startswith("/")
        if name in _UNREAD_END and not is_end:
            end = _UNREAD_END[name].search(markup, position)
            position = length if end is None else end.end()
        elif name in _BLOCKS:
            end_line()
            if name == "blockquote":
                quoted = max(0, quoted - 1) if is_end else quoted + 1
    end_line()
    return "\n".join(lines)
