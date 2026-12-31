"""The text of a person's email answer, as the panel keeps it (#878): plain, inert, bounded.

Everything here takes text a stranger wrote and returns text. Nothing is rendered, fetched,
rewritten or interpreted: an HTML-only mail is reduced to its text nodes, a link keeps its words
and loses its address, an image leaves nothing.

`message_text`: the mail's own text (its `text` part; its `html` reduced, when it has no text
part), cleaned, without the quoted mail and the signature under it, and cut to a length. It says
too when there was nothing else in it (`MessageText.own`): a picture sent alone still comes with
the quote of our mail, or with the line a phone adds. What a mail app writes in a picture's place
("[image: IMG_2034.png]") is a file's name, or what Office sees in the picture, not the person's
words, and is taken out.

TAKING THE QUOTE OFF is best effort, and errs on keeping it: a quote left in is noise, a person's
sentence taken out is an answer nobody reads. So:
- the FIRST mail quoted decides, and goes only when it is one of THIS thread: ours, or the
  person's to the ticket's own address, token and all. Its author's address says whose it is, our
  name only when no address is shown (anyone can write our name, or our address as a name). A
  mail the person passes on stays, to its end. So does an exchange with a third person, and with
  it, when no ">" marks where it ends, the signature under it: it may be that person's. A list
  with "From: 12 Main St" is no mail;
- "On <date>, John Got It (...) wrote:" is a line that a person types too, to tell what happened.
  It is ours only when our name and our address, or one of them, stand right after what ends as a
  date does; or a short other name and our address as only mail apps write them;
- a quote with lines marked with ">" goes only when nothing was written under it or between its
  lines. One with none (Outlook, Yahoo) runs to the end of the mail. Either stays when the words
  above it say that the answer is below, or in another color (`_BELOW` has the ways to say it);
- when nothing is left, the whole text stays.
What no rule can tell, and is taken off:
- an answer typed inside a quote that is not marked, or on a marked line itself, when nothing above
  the quote says so;
- words typed under the signature, unless it is the HTML part that is read, and its app marks what
  its signature is;
- a mail of ours that Outlook forwards, or the person pastes, which looks like the quote of a reply;
- a stranger's mail that shows our exact name and no address;
- a sentence that is, word for word, what a mail app writes above a quote of ours;
- a marked quote of the person's own mail to somebody else, alone, in the form that does not say to
  whom ("On ..., Ana wrote:").
The whole mail is in the support mailbox for 30 days, and nowhere after that.

A quoted header may hold the ticket's reply address: its token, a secret, is taken out.

Every step is linear in the input: the start of a line, of a fixed length, is what is compared
with a mark; a pattern repeats one class of characters or a bounded number of times; HTML is
walked always forward, for its text and then for its signature; and the text, the markup and the
tags that are read are bounded.
"""

import html
import re
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import takewhile
from typing import Final, NamedTuple

from app.modules.support.addresses import (
    SEEN,
    UNSAFE_CHARACTERS,
    with_whole_addresses,
    without_cut_token,
    without_tokens,
)

# How much of a mail is read: the characters of its text and, of an HTML part, the characters of
# markup (a picture written into it apart) and the tags. It is done on the event loop, so the three
# together are how long one crafted mail stops every request: 0.2 to 0.4 s of CPU for the dearest
# one found. Far above what is kept, so a long quote under a short answer is still recognized; of
# 3,500 HTML parts of public lists, the longest has 247,000 characters, and 5,097 is the most tags
# in one. What is past a limit is dropped unread, and `MessageText.truncated` says so: with an empty
# `body` when nothing shows before it, for the answer may be in the rest. What is read for the
# signature has limits of its own, and adds less than 0.1 s to that.
PARSE_INPUT_MAX: Final = 50_000
MARKUP_INPUT_MAX: Final = 500_000
MARKUP_STEPS_MAX: Final = 10_000
# The characters of a line that are compared with a mark; `_mark` says when there are more.
_MARK_LINE_MAX: Final = 400

# What ends a line: besides the usual two, the breaks a pasted text may hold (a vertical tab, a
# form feed, NEL, U+2028, U+2029). Removed instead, they would join the numbers on their sides.
_LINE_BREAKS: Final = re.compile("\r\n|[\r\x0b\x0c\x85\u2028\u2029]")
# What a mail app writes in the text part in a picture's place: Gmail "[image: IMG_2034.png]" (the
# name may hold brackets of its own, and a long one is broken over two or three lines), Outlook
# "[cid:image001.png@01DB]", Apple U+FFFC.
_FILE_NAME: Final = r"(?:[^\[\]\n]|\[[^\[\]\n]{0,40}\])"
_PICTURE: Final = re.compile(
    rf"\ufffc|\[(?:image|cid):{_FILE_NAME}{{0,300}}(?:\n{_FILE_NAME}{{1,300}}){{0,2}}\]",
    re.IGNORECASE,
)
# Outlook also writes the name alone, "[IMG_2034.png]", or what Office says of a picture that nobody
# described, and Apple Mail "<lease.pdf>" where a quoted mail had a file. A person may type each of
# them in a sentence, so they are a mail app's only on a line with nothing else but a quote's marks.
_FILE_TYPE: Final = (
    r"\.(?:jpe?g|png|gif|hei[cf]|webp|tiff?|bmp|mov|mp4|m4[av]|3gp|webm|avi|mp3|wav|aac|ogg"
    r"|pdf|docx?|xlsx?|pptx?|odt|rtf|txt|csv|pages|numbers|zip|eml|vcf|ics)"
)
# How Office ends what it says of one, in its own letter case: "[A pipe under a sink  Description
# automatically generated with medium confidence]". Whole sentences, never a part of one: a person
# writes "[the price does not match the description generated]".
_BY_OFFICE: Final = "|".join(
    (
        "Description automatically generated(?: with (?:low|medium|high) confidence)?",
        "Description generated with (?:very )?high confidence",
        "Descripción generada automáticamente(?: con confianza (?:baja|media|alta))?",
        "Descripción generada con (?:mucha confianza|confianza (?:muy )?alta)",
        "Descrição gerada automaticamente(?: com confiança (?:baixa|média|alta))?",
        "Descrição gerada com confiança (?:muito )?(?:alta|elevada)",
        "Description générée automatiquement(?: avec une confiance (?:faible|moyenne|élevée))?",
        "Description générée avec un niveau de confiance (?:très )?élevé",
        r"AI-generated content may be incorrect\.?",
        r"El contenido generado por IA puede ser incorrecto\.?",
        r"O conteúdo gerado por IA pode estar incorreto\.?",
        r"Le contenu généré par l['\u2019]IA peut être incorrect\.?",
    )
)
_LINE_OF_PICTURES: Final = re.compile(
    r"^([> \t]*)(?:(?:"
    rf"\[[^\[\]\n/:;,?!$]{{1,120}}{_FILE_TYPE}\]|<[^<>\n/@]{{1,200}}{_FILE_TYPE}>"
    rf"|\[[^\s\[\]][^\[\]]{{0,400}}\s(?-i:{_BY_OFFICE})\]"
    r")[ \t]*)+$",
    re.IGNORECASE | re.MULTILINE,
)

# "On Tue, 23 Dec 2026 at 10:00, Name <address> wrote:", as mail apps write it above a quote, in
# English, Spanish, Portuguese and French.
_ATTRIBUTION_STARTS: Final = ("on ", "el ", "em ", "le ")
_ATTRIBUTION_ENDS: Final = (
    "wrote:",
    "escribió:",
    "escribio:",
    "escreveu:",
    "a écrit :",
    "a écrit:",
)
_ATTRIBUTION_LINES: Final = 5  # the most it is broken into
# Yahoo's app for Android goes on, on the same line and after three spaces, with the quoted mail.
# (People type one after a colon, or two.)
_ATTRIBUTION_AND_QUOTE: Final = re.compile(
    r"^([^\S\n]*(?:on|el|em|le) [^\n]{1,300}<[^\s<>@]{1,100}@[^\s<>@]{1,100}>"
    r" (?:wrote|escribió|escreveu|a écrit[^\S\n]?):)[^\S\n]{3,}(?=\S)",
    re.IGNORECASE | re.MULTILINE,
)
_TIME: Final = re.compile(r"\d ?[:h] ?\d\d")
# Its author's address at the end: "<a@b.c>", "(<a@b.c>)" (Gmail in Spanish), "<mailto:a@b.c>" or
# "<a@b.c<mailto:a@b.c>>" (links that Exchange writes as text). The last bracket is lost when the
# line is broken before it: it is then taken for a quote's mark.
_IN_BRACKETS: Final = re.compile(
    r"< ?(?:mailto:)?[^\s<>()@]+@[^\s<>()@]+(?: ?<mailto:[^\s<>()]+>)?[ >)]*$"
)
# How its date ends: "2026", "10:00", "10:00 a. m.", "10:00:00 AM EST", "10:00:00 GMT-5",
# "-0500 (EST)", "10 h 00 min 00 s HNE" (Eastern time in Quebec); and with a short name after it.
_DATE: Final = r"(?:\d|(?<![a-zà-ÿ])[ap]\.? ?m\.?)(?: \(?[a-z]{1,4}t\)?| min \d\d s h[an][acepr])?"
_DATE_END: Final = re.compile(rf"{_DATE}$")
_DATE_AND_NAME_END: Final = re.compile(rf"{_DATE},?(?: [^\s\d]+){{1,4}}$")
# What may stand around our name: quotation marks, and the comma after the date.
_AROUND_OUR_NAME: Final = "\"'“”«» ,"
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
    "envoyé:",
)
_HEADER_TO: Final = ("to:", "para:", "à :", "à:")
_HEADER_SUBJECT: Final = ("subject:", "asunto:", "assunto:", "objet :", "objet:")
_HEADER_LINES: Final = 5
# How any line of a header starts ("Cc:", "Enviado el:", "Reply-To:"). One that does not is the
# rest of the line above it, a long one that the app broke ("From: Ana Lima", "[mailto:a@b.c]").
_HEADER_LINE: Final = re.compile(r"(?!mailto:)[a-zà-ÿ-]+(?: [a-zà-ÿ]{1,2})? ?:")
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
    "début du message transféré",
    "début du message réexpédié",
)
# What says, above a quote, that the answer is inside it.
_COLORS: Final = "red|blue|green|yellow|orange|purple|bold|caps|capitals"
_COLORS_ES_PT: Final = (
    "roj[ao]s?|azul(?:es)?|verdes?|amarill[ao]s?|naranja|morado|negritas?|negrilla|vermelh[ao]s?"
    "|amarel[ao]s?|laranja|roxo|negrito"
)
# "My answers are in your email", "I put my replies under each question".
_ANSWERS: Final = (
    "answers|answered|replies|replied|responses|my (?:answer|reply|response)"
    "|respuestas|respond[oií]|contest[oeé]|respostas|réponses|répondu|réponds"
)
_INSIDE: Final = (
    r"(?:in|en|no|dans)(?: (?:the|your|same|original|body of|el|su|tu|mismo|cuerpo del?"
    r"|seu|mesmo|corpo do|votre|même)){1,4} (?:e-?mail|message|text|correo|mensaje|texto|mensagem)"
    r"|(?:in|under|after|between|en|entre|despu[eé]s de|em|depois de|sous|après)"
    r"(?: (?:the|your|each|every|las|sus|cada|as|suas|vos|chaque)){1,2}"
    r" (?:question|pregunta|pergunta)s?"
)
_BELOW: Final = re.compile(
    r"\b(?:below|beneath|underneath|in[- ]?line|between the lines|capital letters|upper ?case"
    r"|abajo|debajo|a continuaci[oó]n|entre l[ií]neas|abaixo|embaixo|a seguir|entre as linhas"
    r"|may[uú]sculas?|mai[uú]sculas?|caixa alta|ci-dessous|majuscules?"
    r"|(?:inside|within) (?:the|your) (?:e-?mail|message)|dentro de(?:l| tu| su) (?:correo|mensaje)"
    r"|next to (?:each|every|the|your) questions?|al lado de cada pregunta"
    rf"|(?:{_ANSWERS})\b[^.!?]{{0,30}} (?:{_INSIDE})"
    rf"|in (?:all |dark |light |bright |the colou?r )?(?:{_COLORS})|in colou?r"
    rf"|in an? (?:{_COLORS}) (?:font|ink|text)|(?:another|other|different) colou?r"
    rf"|(?:en|em|color|cor|letras?) (?:{_COLORS_ES_PT})|en (?:rouge|bleu|vert)"
    r"|(?:otro|distinto|diferente|outra) (?:color|cor)|(?:color|cor) (?:distint[oa]|diferente))\b",
    re.IGNORECASE,
)
# The signature delimiter (RFC 3676). Without its space, "--" is a line a person draws.
_SIGNATURE: Final = "-- "
_SIGNATURE_LINES_MAX: Final = 12
# What the line that a mail app draws above a quote is made of ("________").
_RULE: Final = "_-="
# The line a phone or a mail app adds under an answer, whole: with a word more ("Sent from my
# wife's phone, 305-555-0100", "Sent from my iPhone it is unit 402") it is the person's. One short
# number may follow a device, as its model ("Galaxy S21").
_PHONE: Final = (
    "iphone|ipad|ipod|mac|macbook|galaxy|samsung|android|pixel|google|motorola|moto|lg|huawei"
    "|xiaomi|redmi|oneplus|sony|xperia|nokia|blackberry|windows|verizon|t-mobile|at&t|cricket"
    "|claro|movistar|cell|phone|cellphone|smartphone|mobile|device|tablet|wireless|tel[eé]fono"
    r"|celular|m[oó]vil|dispositivo|aparelho|pro|max|plus|mini|ultra|note|edge|lte|[45]g"
    "|an|de|with k-9 mail"
)
# "Get Outlook for iOS<https://aka.ms/o0ukef>", "Sent from Mail<https://...> for Windows 10".
_LINK: Final = "(?: ?<https?://[^<> ]{1,200}>)?"
_DEVICE_LINE: Final = re.compile(
    "(?:(?:sent from my|sent via the|enviado desde mi|enviado do meu|envoyé de mon)"
    rf"(?:,? (?:{_PHONE})(?: [a-z]{{0,2}}\d{{1,2}})?){{1,9}}(?:\. please excuse my brevity)?\.?"
    "|(?:get|obtener|obter o|obtenha o) outlook (?:for|para) (?:ios|android)"
    "|(?:sent from|enviado desde|enviado do)"
    " (?:outlook|mail|correo|yahoo mail|(?:the all new )?aol(?: app)?|proton ?mail|samsung mobile)"
    rf"{_LINK}(?: (?:for|on|para|en) (?:ios|iphone|ipad|android|windows|mobile)(?: \d\d)?)?\.?"
    r"|sent with proton ?mail(?: secure email)?\.?|yahoo mail: search, organize, conquer)"
    f"{_LINK}"
)
# What stands around an address in a header.
_AROUND_AN_ADDRESS: Final = str.maketrans(dict.fromkeys('<>()[]:;,"', " "))


@dataclass(frozen=True)
class _Opening:
    """What a mail app writes above a mail it quotes, in lower case."""

    length: int  # in lines
    author: str = field(repr=False)  # with the date before it in "On ..., ... wrote:"
    to: str | None = field(repr=False)  # None when it has no place for it ("On ..., ... wrote:")
    # Of "On ..., ... wrote:", which a person may type too: whether it is surely a mail app's, and
    # whether a line marked with ">" comes next.
    sure: bool = True
    marked: bool = False


@dataclass(frozen=True)
class Thread:
    """What a quoted mail of the thread is known by."""

    ours: frozenset[str]  # our addresses, in lower case
    name: str | None  # ours, as a mail app shows it (EMAIL_FROM's), in lower case
    person: str = field(repr=False)  # the address this mail is from, in lower case
    reply_to: str  # SUPPORT_REPLY_TO, which the tokens are added to
    token: str = field(repr=False)  # the ticket's

    def holds(self, opening: _Opening) -> bool:
        """Whether the mail under `opening` is one of the thread: ours, or the person's to the
        ticket's address, which a mail app shows with its token and a typed heading does not."""
        # Every address shown counts: the name may be somebody else's.
        authors = _addresses(opening.author)
        if opening.to is not None:
            if authors:
                return authors <= self.ours or (
                    authors == {self.person} and self.token in opening.to
                )
            return opening.author.strip(_AROUND_OUR_NAME) == self.name and opening.to != ""
        said, named = _before_address(opening.author)
        if not opening.sure:
            return False
        if authors == {self.person}:  # it does not say to whom: with no mark, it is not taken off
            return opening.marked and said != opening.author
        if not authors <= self.ours:
            return False
        # A sentence shows our address too: of ours, nothing but our name stands after the date.
        said = said.rstrip(_AROUND_OUR_NAME)
        date = said.removesuffix(self.name or "").rstrip(_AROUND_OUR_NAME)
        if _DATE_END.search(date) is not None:
            return bool(authors) or date != said
        # The name may be another one: what the person's contacts have.
        return named and _DATE_AND_NAME_END.search(said) is not None


@dataclass(frozen=True)
class MessageText:
    # Empty only with `truncated`: nothing shows in what was read of the mail, and it goes on.
    body: str = field(repr=False)
    truncated: bool  # the mail's text was longer than what is kept, or than what is read
    # False when all of it was read and nothing was found but a quote of the thread, a signature or
    # a phone's line: `body` is then all of it, for the person may have written where no rule looks.
    own: bool


def message_text(
    text: str | None, html_body: str | None, *, thread: Thread, max_chars: int
) -> MessageText | None:
    """The person's words from a mail's `text` (or, without one, its `html`), at most `max_chars`
    characters. None when the mail was read to its end and has no words at all. When a limit left
    a part of it unread and nothing shows before that, a text that was cut, with nothing in it:
    never None, which would say that the person wrote nothing."""
    text = text or ""
    unread = len(text) > PARSE_INPUT_MAX
    whole = _clean(text)
    text_cut = False
    signed = None
    if not _has_words(whole):
        # The HTML part is read in its place.
        text_cut = unread
        text, cut = html_to_text(html_body or "", thread)
        # A line of it ends in a space only where a character was taken out: that is no "-- ".
        whole = "\n".join(map(str.rstrip, _clean(text).split("\n")))
        unread = cut or len(text) > PARSE_INPUT_MAX
        signed = None if unread else _html_signature(html_body or "")
    lines = _own_lines(whole.split("\n"), thread)
    if signed is not None:
        lines = _without_html_signature(lines, *signed)
    own = _without_tokens("\n".join(lines), thread)
    has_own = _has_words(own)
    # A text part that was cut still counts, unless the HTML part holds words of the person's: that
    # part, whole, is then the mail. With nothing in it, or only a signature that is known, a
    # phone's line or the quote of our mail, the person's words may be in what was not read of the
    # text part.
    unread = unread or (text_cut and not has_own)
    kept = own if has_own else _without_tokens(whole, thread)
    if unread:
        # What is read may end inside a token: the ticket's own, wherever it is, in capitals and
        # broken too (fewer than eight characters are nobody's key); or another's, in its address.
        places = [match.start() for match in re.finditer("[0-9A-Za-z]", kept)]
        places = places[-len(thread.token) + 1 :]
        end = "".join(kept[place] for place in places).lower()
        for length in range(len(end), 7, -1):
            if end.endswith(thread.token[:length]):
                kept = kept[: places[-length]]
                break
        kept = without_cut_token(kept, thread.reply_to)
    first = SEEN.search(kept)
    if first is None:
        return MessageText(body="", truncated=True, own=True) if unread else None
    # From the first character that shows: what is cut to a length must not be a blank.
    kept = _folded(kept[first.start() :])
    return MessageText(
        body=kept[:max_chars].rstrip(),
        truncated=unread or len(kept) > max_chars,
        own=has_own or unread,
    )


def _folded(text: str) -> str:
    """`text` with one blank line at most between two others, and none at the end. In a blank line
    nothing shows: mail apps write a space, or a zero-width mark, between two paragraphs."""
    lines: list[str] = []
    for line in text.split("\n"):
        if _has_words(line):
            lines.append(line)
        elif lines and lines[-1]:
            lines.append("")
    return "\n".join(lines).rstrip()


def _without_tokens(text: str, thread: Thread) -> str:
    return without_tokens(text, thread.reply_to, thread.token)


def _clean(text: str) -> str:
    return _ATTRIBUTION_AND_QUOTE.sub(r"\1\n", _shown_text(text[:PARSE_INPUT_MAX]))


def _shown_text(text: str) -> str:
    """`text` without what is not the person's words: a character that is not stored, and what a
    mail app writes in a picture's place."""
    text = _LINE_BREAKS.sub("\n", text)
    text = _PICTURE.sub("", UNSAFE_CHARACTERS.sub("", text))
    return _LINE_OF_PICTURES.sub(r"\1", text)


def _has_words(text: str) -> bool:
    return SEEN.search(text) is not None


def _own_lines(lines: list[str], thread: Thread) -> list[str]:
    """`lines` without the quoted mail, the signature (under the quote or above it) and the line
    a phone adds."""
    first = _first_mail(lines, thread)
    if first is not None:
        index, opening = first
        if opening is not None and _goes(lines, index, opening, thread):
            lines = _trimmed(lines[:index], _RULE)
        elif opening is None or not _quoted_next(lines, index + opening.length):
            return _trimmed(lines)  # what ends the mail that stays may be its own author's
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
    return _DEVICE_LINE.fullmatch(_mark(line)) is not None


def _first_mail(lines: list[str], thread: Thread) -> tuple[int, _Opening | None] | None:
    """Where the first mail in `lines` starts, with its opening: None for one that is passed on,
    whoever wrote it. None alone when there is no mail in them."""
    for index, line in enumerate(lines):
        if _mark(line).lstrip("-_ ").startswith(_FORWARDED):
            return index, None
        opening = _mail(lines, index, thread)
        if opening is not None:
            return index, opening
    return None


def _goes(lines: list[str], index: int, opening: _Opening, thread: Thread) -> bool:
    """Whether the mail that `opening` opens at `index` is taken off, with all that is under it:
    it is of the thread, and none of the person's words are, or may be, inside it."""
    if not thread.holds(opening) or _says_below(lines[:index]):
        return False
    under = lines[index + opening.length :]
    # "On ..., Ana wrote:" does not say to whom. With a third person's mail inside, it was to them.
    if opening.to is None and thread.person in _addresses(opening.author):
        inside = (_mail(under, number, thread) for number in range(len(under)))
        if not all(mail is None or thread.holds(mail) for mail in inside):
            return False
    # Marked anywhere: the person may have written right under the opening line.
    marked = any(map(_is_quoted, lines[index:]))
    return not (marked and _has_own_words(_without_ending(under)))


def _mail(lines: list[str], index: int, thread: Thread) -> _Opening | None:
    """The opening of a quoted mail that starts at `index`. An "On ..., ... wrote:" that shows our
    address or the person's, nobody else's, and is not one of the thread's is no mail: it may be a
    sentence of the person's ("On Monday I wrote to help@... and you wrote:")."""
    opening = _opening(lines, index)
    if opening is None or opening.to is not None or thread.holds(opening):
        return opening
    authors = _addresses(opening.author)
    return None if authors and authors <= thread.ours | {thread.person} else opening


def _opening(lines: list[str], index: int) -> _Opening | None:
    """The opening of a quoted mail, whoever wrote it, that starts at `index`."""
    if not lines[index]:  # a mail may be fifty thousand empty lines
        return None
    return _attribution(lines, index) or _header(lines, index)


def _attribution(lines: list[str], index: int) -> _Opening | None:
    """ "On <date>, <author> wrote:", which a mail app breaks over a few lines when it is long. A
    person writes sentences like it. This one is surely a mail app's when it shows the address as
    only mail apps write it, and says the time or has a marked line next; or, with the marked line
    alone, when it is on two lines at most. Any other counts only when it shows an address: it may
    be a third person's."""
    said, length = _mark(lines[index]), 1
    if not _starts_attribution(said):
        return None
    while not said.endswith(_ATTRIBUTION_ENDS):
        under = "".join(lines[index + length : index + length + 1])
        if (
            said.endswith(" @")  # `_mark`'s: a line longer than any mail app writes
            or length == _ATTRIBUTION_LINES
            or not under.strip()
            or _starts_attribution(_mark(under))
        ):
            return None  # a sentence ("On Monday 21 works for me."), maybe right above a whole one
        said, length = f"{said} {_mark(under)}", length + 1
    author = said.removesuffix(next(end for end in _ATTRIBUTION_ENDS if said.endswith(end)))
    author = author.rstrip(", ")
    _, named = _before_address(author)
    marked = _quoted_next(lines, index + length)
    timed = _TIME.search(author) is not None
    sure = (named and (timed or marked)) or (marked and length <= 2)
    if not sure and not _addresses(author):
        return None
    return _Opening(length, author, to=None, marked=marked, sure=sure)


def _starts_attribution(mark: str) -> bool:
    return mark.startswith(_ATTRIBUTION_STARTS) and any(char.isdigit() for char in mark)


def _header(lines: list[str], index: int) -> _Opening | None:
    """A quoted mail's header: "Original message" and its "From:"; or, with nothing above it, a
    "From:" with a date line and a subject line under it, or a recipient's when it shows an
    address ("From: 12 Main St", "To: 45 Oak Ave", "Date: Friday" is a list), before any other
    "From:": what is under that one is of its own header."""
    mark = _mark(lines[index])
    under = lines[index + 1 : index + 1 + _HEADER_LINES]
    if mark.startswith("--") and mark.strip("-_ ").startswith(_ORIGINAL_MESSAGE):
        # Samsung writes the header on the same line, others on the next ones.
        fields = _HEADER_FIELD.sub(r"\n\g<0>", mark).split("\n") + [_mark(line) for line in under]
    elif mark.startswith(_HEADER_FROM):
        rest = takewhile(lambda line: not line.startswith(_HEADER_FROM), map(_mark, under))
        fields = [mark, *rest]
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
    """What the first of `fields` that starts with one of `names` says, with the rest of it on the
    lines under it: a name alone would hide the address that an app put on the next line."""
    start = next((number for number, line in enumerate(fields) if line.startswith(names)), None)
    if start is None:
        return None
    rest = takewhile(lambda line: line and not _HEADER_LINE.match(line), fields[start + 1 :])
    return " ".join([fields[start].partition(":")[2], *rest]).strip()


def _before_address(author: str) -> tuple[str, bool]:
    """What `author` says before the address that it ends with; and whether that is as only mail
    apps write it: "Name <a@b.c>", or "a la(s) 10:00, Name (a@b.c)" (Gmail in Latin American
    Spanish, which breaks a long line after the bracket). People type "a@b.c" or "(a@b.c)", and
    their app may make it a link: "(a@b.c <a@b.c>)" in Gmail, "a@b.c<mailto:a@b.c>" in Outlook."""
    found = _IN_BRACKETS.search(author)
    words = author[: found.start() if found else None].rstrip(" (").split(" ")
    if "@" in words[-1]:
        return " ".join(words[:-1]).rstrip(" ("), "a la(s)" in author
    return " ".join(words), found is not None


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
    # On one line, its spaces made single: an app breaks "in red" in two, or joins it for good.
    return _BELOW.search(" ".join(" ".join(lines).split())) is not None


def _mark(line: str) -> str:
    """The start of the line as the marks are compared with it: without a quote's ">" and the
    stars of bold text, its spaces (a no-break one too) made single, in lower case. When the line
    goes on, an "@" at the end: what is not read may be an address, and nobody's name is alone."""
    read = " ".join(line[:_MARK_LINE_MAX].lstrip("> \t").replace("*", "").split()).lower()
    return read if len(line) <= _MARK_LINE_MAX else f"{read} @"


# HTML is read as its standard reads it (https://html.spec.whatwg.org/multipage/parsing.html,
# "Tokenization"), as a mail app does: what it shows is text, and nothing else is. What never ends
# (a tag, a comment, a quoted value) takes the rest of the markup, and shows nothing.
_SPACE: Final = r"\t\n\f\r "
# A tag, up to the ">" that ends it: its name, then its attributes. A ">" in a quoted value is part
# of the value. A quote opens a value only after an attribute's "=", and is a character like any
# other elsewhere ("<p don't>"). Every part is possessive ("*+", "++"): what is read stays read.
_TAG: Final = re.compile(
    rf"""
    <(?P<end>/?)(?P<name>[A-Za-z][^{_SPACE}/>]*+)
    (?:
        [{_SPACE}/]++(?P<closed>(?<=/)(?=>))?+           # between two attributes; "/" at the end
      | [^{_SPACE}/>][^{_SPACE}/>=]*+                    # an attribute's name, and its value
        (?:[{_SPACE}]*+=[{_SPACE}]*+(?:"[^"]*+"?+|'[^']*+'?+|[^{_SPACE}>]*+))?+
    )*+
    """,
    re.VERBOSE,
)
# What else a "<" opens, and shows nothing: a comment ("<!-->" is a whole one, and "--!>" ends one
# too); a CDATA section with no markup in it, which is XML's; anything else that starts with "<!",
# "<?" or "</", up to the first ">", quoted or not. Any other "<" is text ("under <$100").
_UNSHOWN: Final = re.compile(
    r"<!--(?:-?>|.*?(?:--!?>|\Z))|<!\[CDATA\[[^<]*?\]\]>|<(?:[!?]|/(?!\Z))[^>]*+(?:>|\Z)", re.DOTALL
)
# The elements whose content is not shown and is no markup: it is skipped whole, whatever it looks
# like, up to the first end tag of theirs. (Not `head`: its end tag is optional.) A template's is
# not shown either, but is markup, so it is walked.
_UNREAD_END: Final = {
    name: re.compile(rf"</{name}(?=[{_SPACE}/>])", re.IGNORECASE | re.ASCII)
    for name in ("script", "style", "title", "iframe", "noembed", "noframes")
}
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
# The elements that leave their words on the line that they are in, unless their style takes them
# out of it. So do those with a ":" in their name, which are Office's ("o:p"). Any other that is not
# in `_BLOCKS` may end a line: a "center", a picture as wide as the window, a name of nobody's.
_IN_LINE: Final = frozenset(
    {
        "a",
        "abbr",
        "acronym",
        "b",
        "bdi",
        "bdo",
        "big",
        "cite",
        "code",
        "data",
        "del",
        "dfn",
        "em",
        "font",
        "i",
        "ins",
        "kbd",
        "label",
        "mark",
        "nobr",
        "q",
        "s",
        "samp",
        "small",
        "span",
        "strike",
        "strong",
        "sub",
        "sup",
        "time",
        "tt",
        "u",
        "var",
        "wbr",
    }
)
_OUT_OF_LINE: Final = re.compile(
    r"display\s*:(?!\s*inline\s*[;!\"'])|float\s*:(?!\s*none)|position\s*:(?!\s*static)",
    re.IGNORECASE,
)
# Where a tag may start a line, until it is known whether it does: a character that is no text's.
_MAY_BREAK: Final = "\uffff"
# One such place, or more with nothing between them but a line of the source: one line ends there.
_LINE_MAY_END: Final = re.compile(rf"{_MAY_BREAK}++(?:[ \t]*+\n?+[ \t]*+{_MAY_BREAK}++)*+")
# The data of a picture that is written into the markup, on one line or on many: it shows no words,
# and is often longer than all the rest of the mail. No word is as long as a piece of it.
_PICTURE_DATA: Final = re.compile(r";base64,(?:\s*+[A-Za-z0-9+/=%]{40,}+)++")
# A numeric reference with more digits than any character has: `html.unescape` raises on one of
# thousands (Python bounds what `int` reads). A character takes its place: without one, what is
# around it could form another.
_LONG_REFERENCE: Final = re.compile(r"&#[0-9]{8,};?")


def html_to_text(markup: str, thread: Thread | None = None) -> tuple[str, bool]:
    """The text nodes of `markup`, one line per block, a quoted block's lines starting with ">":
    at most PARSE_INPUT_MAX characters of them, from at most MARKUP_INPUT_MAX of markup and
    MARKUP_STEPS_MAX tags; and whether more was left unread. One pass, always forward, so the time
    grows with the length whatever the markup is (nothing closed, a thousand comments, a tag that
    never ends).

    A block may hold a quote typed with its ">" and the answers to it, each on a line of its own. In
    a block with such a line, a line of the source is one here too, as in a text part, and so is
    what follows a tag that may start one. Such a tag may stand inside a ticket's address, which
    `thread` knows: it stays on one line, with its token, that says whose a quoted mail is.

    An element that closes itself ("<title/>", as XML writes it) holds nothing. HTML, outside an
    SVG, reads it as an open one, which would take all the words after it.

    Not with Python's `html.parser`: that of 3.12.10 takes more than six seconds over 20,000
    characters of hostile markup, and gives a comment or a tag that is broken as text; that of a
    later version does not, and which one runs differs by machine."""
    lines: list[str] = []
    line: list[str] = []  # its texts, and `_MAY_BREAK` where a tag may start one of its own
    # For the end tags: whether a style took each open element out of the line, by its name.
    out_of_line: defaultdict[str, list[bool]] = defaultdict(list)
    quoted = templates = gathered = position = 0
    if len(markup) > MARKUP_INPUT_MAX:
        markup = _PICTURE_DATA.sub("", markup)
    unread, cut = False, len(markup) > MARKUP_INPUT_MAX
    markup = markup[:MARKUP_INPUT_MAX]

    def end_line() -> None:
        texts = "".join(line)
        line.clear()
        rows = [texts.replace(_MAY_BREAK, "")]
        if not quoted and ">" in texts:
            texts = _shown_text(texts)
            if thread is not None:
                texts = with_whole_addresses(texts, thread.reply_to, mark=_MAY_BREAK)
            apart = _LINE_MAY_END.sub("\n", texts).strip().split("\n")
            if any(map(_is_quoted, apart)):
                rows = apart
        for row in rows:
            words = " ".join(row.split())
            if words:
                lines.append(f"> {words}" if quoted else words)
            elif lines and lines[-1]:
                lines.append("")

    for _ in range(MARKUP_STEPS_MAX):
        opening = markup.find("<", position)
        if not templates:
            text_end = len(markup) if opening == -1 else opening
            text = markup[position : min(text_end, position + PARSE_INPUT_MAX - gathered)]
            # Each text on its own: one that ends in "&#x" makes no reference with the next one's.
            line.append(html.unescape(_LONG_REFERENCE.sub("\ufffd", text)))
            gathered += len(text)
            unread = len(text) < text_end - position
        if opening == -1 or unread:
            break
        tag = _TAG.match(markup, opening)
        if tag is None:
            unshown = _UNSHOWN.match(markup, opening)
            if unshown is None and not templates:
                line.append("<")
                gathered += 1
            position = opening + 1 if unshown is None else unshown.end()
            continue
        position = tag.end() + 1
        name, is_end = tag["name"].lower(), bool(tag["end"])
        is_start = not is_end and tag["closed"] is None
        if name in _UNREAD_END and is_start:
            end = _UNREAD_END[name].search(markup, position)
            if end is None:
                break
            position = end.start()
        elif name == "template":
            templates = max(0, templates + is_start - is_end)
        elif name in _BLOCKS and not templates:
            end_line()
            if name == "blockquote":
                quoted = max(0, quoted + is_start - is_end)
        elif not templates:
            if is_end:
                is_out = bool(out_of_line[name]) and out_of_line[name].pop()
            else:
                is_out = _may_leave_its_line(tag[0])
                out_of_line[name].append(is_out)
            if is_out or (name not in _IN_LINE and ":" not in name):
                line.append(_MAY_BREAK)
    else:
        unread = position < len(markup)
    end_line()
    return "\n".join(lines), unread or cut


def _may_leave_its_line(tag: str) -> bool:
    """Whether the style in this start tag may put the element's words on another line. It is read
    as a browser does, its references first; a comment or an escape in it leaves that open."""
    if "style" not in tag.lower():
        return False
    if "&" in tag:
        tag = html.unescape(_LONG_REFERENCE.sub(r"\\", tag))  # a long one is any character
    return "\\" in tag or "/*" in tag or _OUT_OF_LINE.search(tag) is not None


# The signature of an HTML mail. What `html_to_text` gives does not tell it from the person's words:
# its delimiter has lost its space, one blank line stands for any number of them, and a `pre` is one
# line. So the lines that a browser shows are read apart, and only as far as they are sure: up to
# the first thing that is not named here. Any other thing may give words a line of their own, hide
# them or put them beside others, and no list of those would be whole. These are the ones that real
# signatures are made of; before one more is named, look at what a browser does with it. A signature
# that is not found stays with the person's words, as it was read: that is noise.
# The third ones hold no words, or the whole mail: where they end says nothing.
_PLAIN_BLOCKS: Final = frozenset({"blockquote", "div", "p", "pre"})
_PLAIN_WORDS: Final = frozenset({"a", "b", "em", "font", "i", "span", "strong", "u"})
_NOT_FOLLOWED: Final = frozenset({"body", "br", "head", "html", "meta"})
# A tag with any other character may not be what it looks like: a form feed ends a value that has no
# quotes, and the sign of the kelvin is a "k" in small letters.
_TAG_CHARACTERS: Final = re.compile("[\t\n -~]+")
_ATTRIBUTE: Final = re.compile(
    r"""[ \t\n]++([A-Za-z][\w.:-]*+)(?:=(?:"([^"]*+)"|'([^']*+)'|([^ \t\n"'>]++)))?+"""
)
_PLAIN_ATTRIBUTES: Final = re.compile(  # one with a "-" or a ":" in its name is an app's own
    r"charset|class|clear|color|cols|content|dir|face|href|id|target|type|[a-z]+[-:][\w.:-]*"
)
_FONT_SIZES: Final = frozenset("1234")
# How an app marks the element of its signature, in small letters: "gmail_signature", "zm-_id_-sgn"
# (Zoho), "__sig_pre__" (Zimbra), "_rc_sig" (Roundcube), "bloop_sign" (Airmail). An iPhone's
# "linebreakatbeginningofsignature" is a "br": it does not say which words are.
_SIGN: Final = "s(?:(?<!ofs)ignature|(?<![a-z]s)(?:ign?|gn)(?![a-z]))"
_MARKED: Final = re.compile(
    rf"""\s(?:class|id|data-[\w-]+)=(?:"[^"<>]*{_SIGN}|'[^'<>]*{_SIGN}|[^\s"'<>]*{_SIGN})"""
)
# A declaration of a style, whole and in small letters. The letters are of 8 to 24 pixels, so that
# they are seen, and a line of a text part is about one of a window; nothing has room at its sides.
# A line break in the quotes of a font's name spoils all that comes after it.
_FONT: Final = r"""(?:[\w\s-]++|"[\w -]++"|'[\w -]++')"""
_PLAIN_STYLE: Final = re.compile(
    rf"""\s*+(?:
        (?:background-)?color\s*+:\s*+(?:\#[\da-f]{{6}}|rgb\(\s*+\d++(?:\s*+,\s*+\d++){{2}}\s*+\))
      | font-family\s*+:\s*+{_FONT}(?:\s*+,\s*+{_FONT})*+
      | font-size\s*+:\s*+(?:(?:x-)?(?:small|large)|medium
          |(?:[89]|1\d|2[0-3])(?:\.\d+)?px|(?:[6-9]|1[0-7])(?:\.\d+)?pt)
      | (?:font-(?:style|weight)|(?:-webkit-)?line-break|(?:overflow|word)-wrap|-webkit-nbsp-mode)
        \s*+:[\w\s-]*+
      | (?:margin|padding)(?:-(?:bottom|left|right|top))?\s*+:(?:\s*+0(?:px)?)++
      | (?P<keeps>white-space)\s*+:\s*+pre(?:-line|-wrap)?  # the line breaks of the source
    )?\s*+""",
    re.VERBOSE,
)
# How many elements may be open at once, the mail itself being the first: past 512 a browser puts
# one beside its parent. And how much of a mail is read for its signature, in lines and in
# characters of markup: far more than any answer has, and little of what one mail may cost.
_OPEN_MAX: Final = 100
_SHOWN_LINES_MAX: Final = 1_000
_SHOWN_MARKUP_MAX: Final = 50_000
# What is for the whole mail, the words above it too: a style sheet; a `body` whose attributes a
# browser gives to the one that it is in; a `template` that may stand for all of its parent.
_FOR_ALL: Final = re.compile("<(?:body|html|link|style|template)", re.IGNORECASE)
# The characters that are taken out of a text, or that may end a line. A reference to one more of
# them is nothing for `html.unescape`.
_ODD: Final = re.compile(f"{UNSAFE_CHARACTERS.pattern}|[\u2028\u2029]")
_REFERENCE: Final = re.compile(r"&#(?:[0-9]+|[xX][0-9a-fA-F]+);?")
_WHITE_SPACE: Final = re.compile("[ \t\n]+")
# An address as an app shows it above a quoted mail, in any language, on a line with a ":". A
# signature may have one too, without it ("Ana Lima <a@b.c>") or without brackets.
_ADDRESS_IN_A_LINE: Final = re.compile(r"[<\[][^\s<>@\[\]]+@[^\s<>@\[\]]+[>\]]")
# How an app breaks a long line of a text part: between two words, and a longer word in it.
_TEXT_LINE: Final = re.compile(r".{1,72}(?: |$)|.{72}")


def _html_signature(markup: str) -> tuple[list[str], list[str]] | None:
    """Of a mail whose person's words end in a signature: the lines above its delimiter, and the
    ones under it. None when it has none, or in doubt. There is no doubt when only lines of words
    stand under the delimiter, up to the end of the mail or to the line that an app writes above a
    quoted one; and nothing says that the person typed any of them. So the signature under a quote
    is not found."""
    markup = markup.replace("\r\n", "\n").replace("\r", "\n")
    shown, stop = _shown_lines(markup)
    lines = shown.lines
    if len(lines) > _SHOWN_LINES_MAX:
        return None
    end = next((place for place in range(len(lines)) if _may_quote(lines, place)), len(lines))
    sure = stop is None if end == len(lines) else _opening(lines, end) is not None
    if not sure or (stop is not None and _FOR_ALL.search(markup, stop) is not None):
        return None
    start = end  # of the lines under the delimiter
    while start and "".join(SEEN.findall(lines[start - 1])) != "--":
        start -= 1
    if lines[start - 1 : start] != [_SIGNATURE]:  # no dashes, or two that a person drew
        return None
    above = lines[: start - 1]
    # The person typed some of them: what is above says so; or the app marks its signature, here or
    # anywhere else in the mail, and they are out of it.
    others = any(start <= place < end for place in shown.unsigned)
    if _says_below(above) or (others and _MARKED.search(markup.lower()) is not None):
        return None
    return above, _trimmed(lines[start:end])


def _may_quote(lines: list[str], place: int) -> bool:
    """Whether a mail is quoted from this line on, or may be, in a way that the rules do not know:
    the line says who wrote it, or shows an address in a field ("Von: Luis <a@b.c>")."""
    line = lines[place]
    mark = _mark(line)
    return (
        _is_quoted(line)
        or _opening(lines, place) is not None
        or mark.startswith(_HEADER_FROM)
        or mark.endswith(_ATTRIBUTION_ENDS)
        or mark.lstrip("-_ ").startswith((*_FORWARDED, *_ORIGINAL_MESSAGE))
        or (":" in mark and _ADDRESS_IN_A_LINE.search(line) is not None)
    )


def _without_html_signature(lines: list[str], above: list[str], under: list[str]) -> list[str]:
    """`lines`, what is kept of an HTML mail, without the signature that they end with. They must
    be, but for their spaces, what stands `above` its delimiter, the delimiter and what is `under`
    it: so nothing else goes, but for a phone's line. One with too many lines stays, written line
    under line as in a text part."""
    for signature in (under, _without_ending(under)):  # a phone's line may have been taken off
        ending = f"--{_unspaced(signature)}"
        if _unspaced(lines) != _unspaced(above) + ending:
            continue
        place, length = len(lines), 0
        while length < len(ending):
            place -= 1
            length += len(_unspaced(lines[place : place + 1]))
        if length > len(ending):
            break  # its delimiter is inside a line, as in a `pre` with the person's words
        if sum(len(_TEXT_LINE.findall(line)) or 1 for line in under) <= _SIGNATURE_LINES_MAX:
            return _without_ending(lines[:place])
        return [*lines[:place], _SIGNATURE, *(" ".join(line.split()) for line in signature)]
    return lines


def _unspaced(lines: list[str]) -> str:
    return "".join("".join(lines).split())


class _Element(NamedTuple):
    name: str
    names: frozenset[str]  # its own, and those of all that it is in
    keeps: bool  # the line breaks of the source show in it
    signs: bool  # the app marks it as its signature, or one that it is in


class _Shown:
    """The lines that a browser shows of a mail made of plain things, each closed where its own end
    tag is. In them a delimiter is "-- ", and what is in a quote is marked with ">"."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.unsigned: set[int] = set()  # the ones with words out of what the app marks
        self._line: list[str] = []  # what shows on this line, if anything does
        self._before = ""  # a space of the source before it, which does not show
        self._open = [_Element("", frozenset(), keeps=False, signs=False)]

    def write(self, text: str) -> None:
        if self._open[-1].keeps:
            lines = text.expandtabs().split("\n", _SHOWN_LINES_MAX)
        else:
            # Any white space shows as one space. A "\t" is one that ends no delimiter: a line
            # break, or more than a space.
            text = _WHITE_SPACE.sub(
                lambda run: " " if run[0].partition("\n")[0] == " " else "\t", text
            )
            if not self._line:
                self._before = " " if text.startswith(" ") else self._before
                text = text.lstrip(" \t")
            lines = [text]
        for number, line in enumerate(lines):
            if number:
                self._end_line()
            if line:
                self._line.append(line)
            if _has_words(line) and not self._open[-1].signs:
                self.unsigned.add(len(self.lines))

    def _end_line(self) -> None:
        words = self._before + "".join(self._line).strip("\t").replace("\t", " ")
        if "blockquote" in self._open[-1].names:
            words = f"> {words}"
        self.lines.append(_SIGNATURE if words == "--\xa0" else words)
        self._line, self._before = [], ""

    def end_block(self) -> None:
        if self._line:
            self._end_line()
        self._before = ""

    def read(self, tag: re.Match[str]) -> bool:
        """Whether this tag is plain; and what it does. One that says something unknown ends no
        line, for a browser may go on with it; a quote's leaves its ">"."""
        name, is_end = tag["name"].lower(), bool(tag["end"])
        keeps = _keeps_lines(name, tag)
        if keeps is None:
            if name == "blockquote":
                self.lines.append(">")
            return False
        if name == "br":
            self._end_line()
        if name in _NOT_FOLLOWED:
            return not keeps and (not is_end or name in ("body", "head", "html"))
        parent, is_block = self._open[-1], name in _PLAIN_BLOCKS
        if is_end and name != parent.name:
            return False
        if is_block:
            self.end_block()
        if is_end:
            self._open.pop()
            return True
        # A browser closes a `p` where a block starts, and an `a` where another one does. And an end
        # tag out of its place, far below, takes a block out of an element of words: the line breaks
        # that show for that one would no longer show in the block.
        closes = "a" if name == "a" else "p" if is_block else None
        stays = closes not in parent.names and not (
            is_block and parent.keeps and parent.name in _PLAIN_WORDS
        )
        signs = parent.signs or _MARKED.search(tag[0].lower()) is not None
        self._open.append(_Element(name, parent.names | {name}, parent.keeps or keeps, signs))
        return stays and tag["closed"] is None and len(self._open) <= _OPEN_MAX


def _keeps_lines(name: str, tag: re.Match[str]) -> bool | None:
    """Whether the line breaks of the source show in the element of this tag; None when the tag is
    not plain."""
    if name not in _PLAIN_BLOCKS | _PLAIN_WORDS | _NOT_FOLLOWED:
        return None
    if _TAG_CHARACTERS.fullmatch(tag[0]) is None:
        return None
    keeps, place, keys = name == "pre", tag.end("name"), set[str]()
    while attribute := _ATTRIBUTE.match(tag.string, place, tag.end()):
        place = attribute.end()
        key, value = attribute[1].lower(), attribute[2] or attribute[3] or attribute[4] or ""
        if key == "style":
            value = value.replace("&quot;", '"').replace("&#39;", "'").lower()
            styles = [_PLAIN_STYLE.fullmatch(declaration) for declaration in value.split(";")]
            plain = None not in styles
            keeps = any(known is not None and known["keeps"] for known in styles) or keeps
        elif key == "size" and name == "font":
            plain = value in _FONT_SIZES
        elif key == "http-equiv":  # another one may be a policy that takes every style away
            plain = value.lower() == "content-type"
        else:
            plain = _PLAIN_ATTRIBUTES.fullmatch(key) is not None
        if not plain or key in keys:  # of two with the same name a browser reads the first
            return None
        keys.add(key)
    # The ">" that ends the tag comes next: a mail may end before it.
    rest = tag.string[place : tag.end() + 1]
    return keeps if rest.strip(" \t\n/") == ">" else None


def _shown_lines(markup: str) -> tuple[_Shown, int | None]:
    """What a browser shows of `markup`, up to the first thing that is not plain or to the limits;
    and where that is, None at the end of the mail."""
    shown = _Shown()
    is_cut, markup = len(markup) > _SHOWN_MARKUP_MAX, markup[:_SHOWN_MARKUP_MAX]
    position, pre_start = 0, -1
    while len(shown.lines) <= _SHOWN_LINES_MAX:
        opening = markup.find("<", position)
        if opening == -1 and is_cut:
            break
        source = markup[position : None if opening == -1 else opening]
        text = "\0" if _LONG_REFERENCE.search(source) else html.unescape(source)
        if _ODD.search(text) or not all(map(html.unescape, _REFERENCE.findall(source))):
            break
        # A line break right after "<pre>" does not show.
        shown.write(text.removeprefix("\n") if position == pre_start else text)
        if opening == -1:
            shown.end_block()
            return shown, None
        position = opening
        tag = _TAG.match(markup, position)
        if tag is not None:
            if not shown.read(tag):
                break
            position = tag.end() + 1
            if tag["name"].lower() == "pre" and not tag["end"]:
                pre_start = position
        else:
            unshown = _UNSHOWN.match(markup, position)
            if unshown is None or unshown[0].startswith("<![CDATA["):
                break
            position = unshown.end()
    return shown, position
