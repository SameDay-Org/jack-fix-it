"""The text kept of a person's email answer, and the addresses of its thread (#878):
`support.inbound_text` and `support.addresses`, alone. A stranger writes every input here."""

import time

import pytest

from app.modules.support.addresses import address_of, reply_address, reply_tokens
from app.modules.support.inbound_text import (
    PARSE_INPUT_MAX,
    clean_line,
    html_to_text,
    message_text,
)

MAX = 10_000
TOKEN = "0123456789abcdef0123456789abcdef"
OTHER_TOKEN = "fedcba9876543210fedcba9876543210"
REPLY_TO = "help@support.example.com"
# Far above what any of these takes (a few milliseconds): only a step that is not linear in
# its input gets near it.
LINEAR_SECONDS = 5.0


def body_of(text: str | None, html: str | None = None, *, max_chars: int = MAX) -> str | None:
    kept = message_text(text, html, max_chars=max_chars)
    return None if kept is None else kept.body


# --- The quote and the signature ------------------------------------------------------------


@pytest.mark.parametrize(
    ("mail", "kept"),
    [
        (
            "Thanks, that worked!\n\nOn Tue, Dec 23, 2026 at 10:00 AM Support "
            "<no-reply@example.com> wrote:\n> Hello\n> more",
            "Thanks, that worked!",
        ),
        (  # Gmail breaks a long line before "wrote:"
            "Yes please.\n\nOn Tue, Dec 23, 2026 at 10:00 AM Support <no-reply@example.com>\n"
            "wrote:\n\n> Hello",
            "Yes please.",
        ),
        (
            "Gracias!\n\nEl mar, 23 dic 2026 a las 10:00, Soporte (<no-reply@example.com>) "
            "escribió:\n> Hola",
            "Gracias!",
        ),
        ("Obrigada.\n\nEm ter., 23 de dez. de 2026 às 10:00, Suporte escreveu:\n> Oi", "Obrigada."),
        (
            "Still broken.\r\n\r\n________________________________\r\nFrom: Support "
            "<no-reply@example.com>\r\nSent: Tuesday, December 23, 2026 10:00 AM\r\nTo: "
            "me@example.com\r\nSubject: Re: Your account\r\n\r\nHello",
            "Still broken.",
        ),
        (
            "Sigue igual.\n\nDe: Soporte <no-reply@example.com>\nEnviado: martes, 23 de "
            "diciembre de 2026 10:00\nPara: yo@example.com\nAsunto: Re: Tu cuenta\n\nHola",
            "Sigue igual.",
        ),
        ("ok\n\n-----Original Message-----\nFrom: x\nstuff", "ok"),
        ("vale\n\n----- Mensaje original -----\nDe: x", "vale"),
        ("Call me.\n-- \nAna\n555-0100", "Call me."),
        ("Call me.\n--\nAna", "Call me."),
        (
            "Fine.\n\nSent from my iPhone\n\n> On Dec 23, 2026, at 10:00 AM, Support "
            "<no-reply@example.com> wrote:\n> \n> Hello",
            "Fine.",
        ),
        ("Listo.\n\nEnviado desde mi iPhone", "Listo."),
        ("First line\n\n\n\n\nSecond line", "First line\n\nSecond line"),
    ],
)
def test_the_quote_and_the_signature_are_taken_off(mail: str, kept: str) -> None:
    assert body_of(mail) == kept


@pytest.mark.parametrize(
    "mail",
    [
        # An answer written under the quote: taking the quote off would leave nothing.
        "On Tue, Dec 23, 2026 at 10:00 AM Support <no-reply@example.com> wrote:\n> Hello\n\n"
        "My answer is below the quote",
        # Only a quote, with the answer between its lines.
        "> Did it work?\nNo.\n> Which phone?\nA Pixel.",
        # A sentence of the person's own that ends like an attribution, with no date or address.
        "On Monday my plumber wrote:\nthe pipe is fine",
        # "From:" in the person's own text, with no header block after it.
        "From: my neighbour I heard you fix sinks.\nIs that right?",
        # A dash line that is not the signature's.
        "Options:\n--- a\n--- b",
    ],
)
def test_the_persons_own_words_are_never_taken_off(mail: str) -> None:
    assert body_of(mail) == mail


def test_a_line_too_long_to_be_a_mark_is_text() -> None:
    line = "On 1 " + "x" * 500 + " wrote:"
    assert body_of(f"{line}\nafter") == f"{line}\nafter"


# --- No words, too many words ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "html"),
    [
        (None, None),
        ("", None),
        ("   \n\t\r\n", None),
        ("\u200b\u200d\ufeff \u00a0\u2003", None),  # zero-width and wide spaces: nothing shows
        ("\x00\x01\x1b", None),
        (None, "<html><body><p>  </p><script>alert(1)</script></body></html>"),
        (None, "<img src='https://example.com/pixel.png'>"),
        ("  ", "<style>p{}</style>"),
    ],
)
def test_a_mail_with_no_words_has_no_text(text: str | None, html: str | None) -> None:
    assert message_text(text, html, max_chars=MAX) is None


def test_a_long_text_is_cut_and_says_so() -> None:
    kept = message_text("word " * 5_000, None, max_chars=MAX)
    assert kept is not None
    assert (len(kept.body), kept.truncated) == (MAX - 1, True)  # the cut's last space is trimmed
    exact = message_text("x" * MAX, None, max_chars=MAX)
    assert exact is not None
    assert (len(exact.body), exact.truncated) == (MAX, False)


def test_what_is_past_the_parsed_length_is_never_read() -> None:
    kept = message_text("a" * PARSE_INPUT_MAX + "TAIL", None, max_chars=PARSE_INPUT_MAX * 2)
    assert kept is not None
    assert "TAIL" not in kept.body
    assert len(kept.body) == PARSE_INPUT_MAX


# --- Inert text ------------------------------------------------------------------------------


def test_what_cannot_be_stored_or_reorders_a_line_is_removed() -> None:
    mail = "a\x00b \x1b[31mred\x07 \u202egnp.exe\u202c \ud800 \u2066x\u2069 \ufeffend\x85"
    assert body_of(mail) == "ab [31mred gnp.exe  x end"


def test_markup_in_a_text_part_stays_text() -> None:
    mail = '<script>alert(1)</script><img src=x onerror=alert(2)> {{7*7}} ${x} <a href="x">y</a>'
    assert body_of(mail) == mail


def test_an_html_only_mail_keeps_its_text_nodes_alone() -> None:
    html = (
        "<html><head><style>p{color:red}</style><title>t</title></head><body>"
        "<p>Hi <b>there</b> &amp; thanks &lt;3</p><script>alert(1)</script>"
        "<div>line2<br>line3</div><blockquote>old<div>older</div></blockquote>"
        "<img src='https://example.com/a.png' onerror='x()'>"
        "<a href='https://evil.example/login'>click here</a><!-- hidden --></body></html>"
    )
    kept = body_of(None, html)
    assert kept == "Hi there & thanks <3\n\nline2\nline3\n\n> old\n> older\n\nclick here"
    for gone in ("alert", "color:red", "https://", "onerror", "hidden", "<", "href"):
        assert gone not in kept.replace("<3", "")


def test_a_quoted_block_at_the_end_of_an_html_mail_is_taken_off() -> None:
    html = "<div>Works now, thanks.</div><blockquote><p>Hello</p><p>earlier</p></blockquote>"
    assert body_of(None, html) == "Works now, thanks."


def test_a_text_part_wins_over_the_html_part() -> None:
    assert body_of("from text", "<p>from html</p>") == "from text"
    assert body_of("  \n", "<p>from html</p>") == "from html"


@pytest.mark.parametrize(
    "markup",
    [
        "<p>unclosed",
        "text <",
        "a < b and c > d",
        "<!-- never closed",
        "<script>never closed",
        "<a title='x>y'>z</a>",
        "<<<>>>",
        "</p></p></blockquote>after",
        "<!doctype html><?xml version='1.0'?>x",
    ],
)
def test_markup_that_is_wrong_still_gives_text(markup: str) -> None:
    assert isinstance(html_to_text(markup), str)
    assert "<script" not in html_to_text(markup)


@pytest.mark.parametrize(
    "markup",
    [
        "<" * PARSE_INPUT_MAX,
        "<!--" * (PARSE_INPUT_MAX // 4),
        "&" * PARSE_INPUT_MAX,
        "&#" * (PARSE_INPUT_MAX // 2),
        "<script>" * (PARSE_INPUT_MAX // 8),
        "<div>" * (PARSE_INPUT_MAX // 5),
        "<![CDATA[" * (PARSE_INPUT_MAX // 9),
        "<blockquote>x" * (PARSE_INPUT_MAX // 13),
        "<a " + "b" * PARSE_INPUT_MAX,
        "</" * (PARSE_INPUT_MAX // 2),
    ],
    ids=[
        "opening",
        "comments",
        "ampersands",
        "references",
        "scripts",
        "blocks",
        "cdata",
        "quotes",
        "endless_tag",
        "closings",
    ],
)
def test_no_markup_costs_more_than_its_length(markup: str) -> None:
    started = time.perf_counter()
    message_text(None, markup, max_chars=MAX)
    assert time.perf_counter() - started < LINEAR_SECONDS


@pytest.mark.parametrize(
    "text",
    [
        "a" * PARSE_INPUT_MAX,  # one giant line
        "On 1 x wrote:\n" * (PARSE_INPUT_MAX // 14),
        "From: x\n" * (PARSE_INPUT_MAX // 8),
        ">\n" * (PARSE_INPUT_MAX // 2),
        "-- \n" * (PARSE_INPUT_MAX // 4),
        " " * PARSE_INPUT_MAX,
        "\n" * PARSE_INPUT_MAX,
        ("On " + "1 " * 190 + "\n") * 500,
    ],
    ids=[
        "giant_line",
        "attributions",
        "header_lines",
        "quote_marks",
        "signature_marks",
        "spaces",
        "line_breaks",
        "near_attributions",
    ],
)
def test_no_text_costs_more_than_its_length(text: str) -> None:
    started = time.perf_counter()
    message_text(text, None, max_chars=MAX)
    assert time.perf_counter() - started < LINEAR_SECONDS


def test_a_giant_line_is_kept_as_text_up_to_the_cut() -> None:
    kept = message_text("a" * 50_000, None, max_chars=MAX)
    assert kept is not None
    assert (kept.body, kept.truncated) == ("a" * MAX, True)


# --- One inert line --------------------------------------------------------------------------


def test_a_line_keeps_nothing_that_breaks_out_of_it() -> None:
    line = clean_line("  Evil\r\nBcc: x@y.z\t<a@b.co>\x00\u202e\u2028 ", max_chars=254)
    assert line == "Evil Bcc: x@y.z <a@b.co>"
    assert clean_line("a" * 300, max_chars=254) == "a" * 254


# --- Addresses -------------------------------------------------------------------------------


def test_the_reply_address_adds_the_token_after_a_plus() -> None:
    assert reply_address(REPLY_TO, TOKEN) == f"help+{TOKEN}@support.example.com"
    # A local part that has a plus already keeps it.
    assert reply_address("help+es@example.com", TOKEN) == f"help+es+{TOKEN}@example.com"


@pytest.mark.parametrize(
    "recipient",
    [
        f"help+{TOKEN}@support.example.com",
        f"HELP+{TOKEN.upper()}@Support.Example.COM",
        f"Support Team <help+{TOKEN}@support.example.com>",
        f"  help+{TOKEN}@support.example.com  ",
    ],
)
def test_a_reply_address_among_the_recipients_gives_its_token(recipient: str) -> None:
    assert reply_tokens(["someone@else.example", recipient], REPLY_TO) == {TOKEN}


@pytest.mark.parametrize(
    "recipient",
    [
        "help@support.example.com",  # the plain mailbox
        f"help+{TOKEN}@example.com",  # another domain
        f"help+{TOKEN}@evil.support.example.com",
        f"help+{TOKEN}@support.example.com.evil.example",
        f"other+{TOKEN}@support.example.com",  # another mailbox
        f"xhelp+{TOKEN}@support.example.com",
        f"help+{TOKEN[:-1]}@support.example.com",  # a character short
        f"help+{TOKEN}0@support.example.com",  # one too many
        f"help+{TOKEN[:-1]}g@support.example.com",  # not hex
        f"help+x+{TOKEN}@support.example.com",  # a tag that is not ours
        f"help-{TOKEN}@support.example.com",
        f"help+{TOKEN}",
        f"help+{TOKEN}@",
        f"{TOKEN}@support.example.com",
        f"help+{TOKEN}@support.example.com\nBcc: x@y.z",
        "",
        "x" * 400,
    ],
    ids=lambda value: f"{len(value)}:{value[:40]!r}",
)
def test_anything_but_the_exact_reply_address_gives_no_token(recipient: str) -> None:
    assert reply_tokens([recipient], REPLY_TO) == set()


def test_every_distinct_token_among_the_recipients_is_found() -> None:
    recipients = [
        f"help+{TOKEN}@support.example.com",
        f"HELP+{TOKEN}@support.example.com",
        f"help+{OTHER_TOKEN}@support.example.com",
    ]
    assert reply_tokens(recipients, REPLY_TO) == {TOKEN, OTHER_TOKEN}


def test_a_reply_to_with_a_plus_is_matched_whole() -> None:
    reply_to = "help+es@example.com"
    assert reply_tokens([f"help+es+{TOKEN}@example.com"], reply_to) == {TOKEN}
    assert reply_tokens([f"help+{TOKEN}@example.com"], reply_to) == set()


@pytest.mark.parametrize(
    ("value", "address"),
    [
        ("a@b.co", "a@b.co"),
        ("Ana Lima <Ana.Lima@Example.com>", "Ana.Lima@Example.com"),
        ('"Evil\r\nBcc: x@y.z" <a@b.co>', None),  # a line break in a sender: refused whole
        ("no address here", None),
        ("", None),
        ("a b@c.d", None),
        ("x" * 321, None),
    ],
    ids=["bare", "named", "injection", "none", "empty", "spaced", "too_long"],
)
def test_the_address_alone_is_taken_from_a_sender(value: str, address: str | None) -> None:
    assert address_of(value) == address
