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
- the FIRST mail quoted decides, and goes only when it is one of THIS thread: ours, or the
  person's to us. Its author's address says which, our name only when no address is shown (anyone
  can write our name). A mail the person forwards, a third person's with the person's own inside
  it, a list with "From: 12 Main St" stay whole;
- a quote with lines marked with ">" goes only when nothing was written under it or between its
  lines. One with none (Outlook, Yahoo) runs to the end of the mail. Either stays when the words
  above it say that the answer is below, or in another color;
- when nothing is left, the whole text stays.
What no rule can tell: an answer typed inside a quote that is not marked, with nothing above it
that says so; words typed under the signature; a mail of ours that Outlook forwards, which looks
like the quote of a reply. The whole mail is in the support mailbox.

A quoted header may hold the ticket's reply address: its token, a secret, is taken out.

Every step is linear in the input: only the first `_MARK_LINE_MAX` characters of a line are
compared with a mark, a pattern repeats one class of characters or a bounded number of times,
HTML is walked once with `str.find`, and both the text and the elements read are bounded.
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
# The characters of a line that are compared with a mark: longer, it is text.
_MARK_LINE_MAX: Final = 400

_BLANK_LINES: Final = re.compile(r"\n{3,}")
# What ends a line: besides the usual two, the breaks a pasted text may hold (a vertical tab, a
# form feed, NEL, U+2028, U+2029). Removed instead, they would join the numbers on their sides.
_LINE_BREAKS: Final = re.compile("\r\n|[\r\x0b\x0c\x85\u2028\u2029]")
# What a mail app writes in the text part in a picture's place: Gmail "[image: IMG_2034.png]" (the
# name may hold brackets of its own, and a long one is broken over two or three lines), Outlook
# "[cid:image001.png@01DB]" or "[IMG_2034.png]", Apple U+FFFC.
_FILE_NAME: Final = r"(?:[^\[\]\n]|\[[^\[\]\n]{0,40}\])"
_PICTURE: Final = re.compile(
    rf"\ufffc|\[(?:image|cid):{_FILE_NAME}{{0,300}}(?:\n{_FILE_NAME}{{1,300}}){{0,2}}\]"
    r"|\[[^\[\]\n/]{1,200}\.(?:jpe?g|png|gif|heic|webp)\]",
    re.IGNORECASE,
)

# "On Tue, 23 Dec 2026 at 10:00, Name <address> wrote:", as mail apps write it above a quote, in
# English, Spanish, Portuguese and French.
_ATTRIBUTION_STARTS: Final = ("on ", "el ", "em ", "le ")
_ATTRIBUTION_ENDS: Final = ("wrote:", "escribió:", "escribio:", "escreveu:", "a écrit :", "écrit:")
_ORIGINAL_MESSAGE: Final = ("original message", "mensaje original", "mensagem original")
# The header of a quoted mail: "From: ..." then "Sent: ..." and "To: ..." or "Subject: ...".
_HEADER_FROM: Final = ("from:", "de:", "de :")
_HEADER_WHEN: Final = (
    "sent:",
    "date:",
    "date :",
    "enviado:",
    "enviados:",
    "enviado el:",
    "enviado em:",
    "enviada em:",
    "fecha:",
    "data:",
    "envoyé :",
)
_HEADER_TO: Final = ("to:", "para:", "à :")
_HEADER_SUBJECT: Final = ("subject:", "asunto:", "assunto:", "objet :")
_HEADER_LINES: Final = 5
# A field of a header written on one line.
_HEADER_FIELD: Final = re.compile(
    r"(?<![a-z])(?:from|de|sent|date|enviado|fecha|data|to|para|subject|asunto|assunto) ?:"
)
# What a mail app writes above a mail that is passed on.
_FORWARDED: Final = (
    "forwarded message",
    "begin forwarded message",
    "mensaje reenviado",
    "inicio del mensaje reenviado",
    "mensagem encaminhada",
    "início da mensagem encaminhada",
    "message transféré",
)
# What says, above a quote, that the answer is inside it.
_COLORS: Final = "red|blue|green|yellow|orange|purple|bold|caps|capitals"
_COLORS_ES_PT: Final = (
    "roj[ao]s?|azul(?:es)?|verdes?|amarill[ao]s?|naranja|morado|negritas?|negrilla|vermelh[ao]s?"
    "|amarel[ao]s?|laranja|roxo|negrito"
)
_BELOW: Final = re.compile(
    r"\b(?:below|underneath|in[- ]?line|between the lines|capital letters|abajo|debajo"
    r"|a continuaci[oó]n|entre l[ií]neas|may[uú]sculas|abaixo|a seguir|entre as linhas"
    rf"|mai[uú]sculas|caixa alta|in (?:{_COLORS})"
    rf"|(?:en|em|color|cor|letras?) (?:{_COLORS_ES_PT}))\b",
    re.IGNORECASE,
)
# The signature delimiter (RFC 3676). Without its space, "--" is a line a person draws.
_SIGNATURE: Final = "-- "
_SIGNATURE_LINES_MAX: Final = 12
# What the line that a mail app draws above a quote is made of ("________").
_RULE: Final = "_-="
# The line a phone or a mail app adds under an answer, whole: with a word more ("Sent from my
# wife's phone, 305-555-0100", "Sent from my iPhone it is unit 402") it is the person's.
_PHONE: Final = (
    "iphone|ipad|ipod|mac|macbook|galaxy|samsung|android|pixel|google|motorola|moto|lg|huawei"
    "|xiaomi|redmi|oneplus|sony|xperia|nokia|blackberry|windows|verizon|t-mobile|at&t|cricket"
    "|claro|movistar|cell|phone|cellphone|smartphone|mobile|device|tablet|wireless|tel[eé]fono"
    r"|celular|m[oó]vil|dispositivo|aparelho|pro|max|plus|mini|ultra|note|edge|lte|[45]g"
    r"|[a-z]{0,2}\d{1,2}|an|de|with k-9 mail"
)
_DEVICE_LINE: Final = re.compile(
    "(?:(?:sent from my|sent via the|enviado desde mi|enviado do meu|envoyé de mon)"
    rf"(?:,? (?:{_PHONE})){{1,9}}(?:\. please excuse my brevity)?\.?"
    "|(?:get|obtener|obter o|obtenha o) outlook (?:for|para) (?:ios|android)"
    "|(?:sent from|enviado desde|enviado do)"
    " (?:outlook|mail|correo|yahoo mail|aol|proton ?mail|samsung mobile)"
    r"(?: (?:for|on|para|en) (?:ios|iphone|ipad|android|windows|mobile)(?: \d\d)?)?\.?"
    r"|sent with proton ?mail(?: secure email)?\.?)"
    "(?: ?<https?://[^<> ]{1,200}>)?"  # "Get Outlook for iOS<https://aka.ms/o0ukef>"
)
# What stands around an address in a header.
_AROUND_AN_ADDRESS: Final = str.maketrans(dict.fromkeys('<>()[]:;,"', " "))


@dataclass(frozen=True)
class _Opening:
    """What a mail app writes above a mail it quotes, in lower case."""

    length: int  # in lines
    author: str = field(repr=False)
    to: str | None = field(repr=False)  # None when it has no place for it ("On ..., ... wrote:")


@dataclass(frozen=True)
class Thread:
    """What a quoted mail of the thread is known by."""

    ours: frozenset[str]  # our addresses, in lower case
    name: str | None  # ours, as a mail app shows it (EMAIL_FROM's), in lower case
    person: str = field(repr=False)  # the address this mail is from, in lower case
    reply_to: str  # SUPPORT_REPLY_TO, which the tokens are added to
    token: str = field(repr=False)  # the ticket's

    def holds(self, opening: _Opening) -> bool:
        """Whether the mail under `opening` is one of the thread: ours, or the person's to us."""
        authors = _addresses(opening.author)
        if not authors:
            return self.name is not None and opening.author.strip("\"' ").endswith(self.name)
        if authors & self.ours:
            return True
        to_us = opening.to is None or not self.ours.isdisjoint(_addresses(opening.to))
        return self.person in authors and to_us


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
    whole = without_tokens(whole, thread.reply_to, thread.token)
    own = "\n".join(_own_lines(whole.split("\n"), thread))
    has_own = _has_words(own)
    kept = _BLANK_LINES.sub("\n\n", own if has_own else whole).strip()
    return MessageText(body=kept[:max_chars].rstrip(), truncated=len(kept) > max_chars, own=has_own)


def _clean(text: str) -> str:
    text = _LINE_BREAKS.sub("\n", text[:PARSE_INPUT_MAX])
    return _PICTURE.sub("", UNSAFE_CHARACTERS.sub("", text))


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
    start = _quote_start(lines, thread)
    if start < len(lines):
        lines = _trimmed(lines[:start], _RULE)
    return _without_ending(lines)


def _trimmed(lines: list[str], rule: str = "") -> list[str]:
    """`lines` without the blank ones at the end, and those of nothing but `rule`'s characters."""
    end = len(lines)
    while end and not lines[end - 1].strip().strip(rule):
        end -= 1
    return lines[:end]


def _without_ending(lines: list[str]) -> list[str]:
    """`lines` without the signature and the line a phone adds, at their end."""
    lines = _without_signature(_trimmed(lines))
    if lines and _is_device_line(lines[-1]):
        lines = _trimmed(lines[:-1])
    return lines


def _without_signature(lines: list[str]) -> list[str]:
    """`lines` up to the delimiter of a signature: a few lines at the end, with no quoted mail
    among them. Above one, everything after the signature would go with it: the quote, and the
    answers in it."""
    first = max(0, len(lines) - 1 - _SIGNATURE_LINES_MAX)
    for index in range(len(lines) - 1, first - 1, -1):
        if lines[index] == _SIGNATURE:
            return _trimmed(lines[:index])
        if _is_quoted(lines[index]) or _opening(lines, index) is not None:
            return lines
    return lines


def _is_device_line(line: str) -> bool:
    return len(line) <= _MARK_LINE_MAX and _DEVICE_LINE.fullmatch(_mark(line)) is not None


def _quote_start(lines: list[str], thread: Thread) -> int:
    """The index of the line that opens a quoted mail of the thread; len(lines) when none does,
    when the first mail in it is another one, or when the person's words are, or may be, inside
    the quote."""
    for index, line in enumerate(lines):
        if _mark(line).lstrip("-_ ").startswith(_FORWARDED):
            break
        opening = _opening(lines, index)
        if opening is None:
            continue
        if not thread.holds(opening) or _says_below(lines[:index]):
            break
        # Marked anywhere: the person may have written right under the opening line.
        marked = any(_is_quoted(quoted) for quoted in lines[index:])
        if marked and _has_own_words(_without_ending(lines[index + opening.length :])):
            break
        return index
    return len(lines)


def _opening(lines: list[str], index: int) -> _Opening | None:
    """The opening of a quoted mail, whoever wrote it, that starts at `index`."""
    return _attribution(lines, index) or _header(lines, index)


def _attribution(lines: list[str], index: int) -> _Opening | None:
    """ "On <date>, <author> wrote:", which a mail app breaks in two when it is long. A person
    writes sentences like it: this one is a mail app's, for a marked line comes next, or the
    author's address stands in brackets right before the verb."""
    said, length = _mark(lines[index]), 1
    if not _starts_attribution(said):
        return None
    if not said.endswith(_ATTRIBUTION_ENDS):
        under = "".join(_mark(line) for line in lines[index + 1 : index + 2])
        if _starts_attribution(under):
            return None  # a whole one, right under a sentence ("On Monday 21 works for me.")
        said, length = f"{said} {under}", 2
    verb = next((end for end in _ATTRIBUTION_ENDS if said.endswith(end)), None)
    if verb is None:
        return None
    author = said.removesuffix(verb).rstrip(", ")
    in_brackets = author.endswith((">", ")")) and bool(_addresses(author))
    if not in_brackets and not _quoted_next(lines, index + length):
        return None
    return _Opening(length, author, to=None)


def _starts_attribution(mark: str) -> bool:
    return mark.startswith(_ATTRIBUTION_STARTS) and any(char.isdigit() for char in mark)


def _header(lines: list[str], index: int) -> _Opening | None:
    """A quoted mail's header: "Original message" and its "From:"; or, with nothing above it, a
    "From:" with a date line and a subject line under it, or a recipient's when it shows an
    address ("From: 12 Main St", "To: 45 Oak Ave", "Date: Friday" is a list)."""
    mark = _mark(lines[index])
    under = lines[index + 1 : index + 1 + _HEADER_LINES]
    if mark.startswith("--") and mark.strip("-_ ").startswith(_ORIGINAL_MESSAGE):
        # Samsung writes the header on the same line, others on the next ones.
        fields = _HEADER_FIELD.sub(r"\n\g<0>", mark).split("\n") + [_mark(line) for line in under]
    elif mark.startswith(_HEADER_FROM):
        fields = [mark, *(_mark(line) for line in under)]
        subject, to = _field(fields, _HEADER_SUBJECT), _field(fields, _HEADER_TO)
        if _field(fields, _HEADER_WHEN) is None or (
            subject is None and (to is None or not _addresses(mark))
        ):
            return None
    else:
        return None
    author = _field(fields, _HEADER_FROM)
    if author is None:
        return None
    return _Opening(1, author, to=_field(fields, _HEADER_TO) or "")


def _field(fields: list[str], names: tuple[str, ...]) -> str | None:
    """What the first of `fields` that starts with one of `names` says."""
    found = next((line for line in fields if line.startswith(names)), None)
    return None if found is None else found.partition(":")[2].strip()


def _addresses(said: str) -> set[str]:
    """The email addresses in `said`, each one whole (some apps show 'one@example.com')."""
    words = said.translate(_AROUND_AN_ADDRESS).split()
    return {word.strip("'") for word in words if "@" in word}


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
    return _BELOW.search("\n".join(lines)) is not None


def _mark(line: str) -> str:
    """The start of the line as the marks are compared with it: without a quote's ">" and the
    stars of bold text, its spaces (a no-break one too) made single, in lower case."""
    return " ".join(line[:_MARK_LINE_MAX].lstrip("> \t").replace("*", "").split()).lower()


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
