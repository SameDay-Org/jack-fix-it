"""The text kept of a person's email answer, and the addresses of its thread (#878):
`support.inbound_text` and `support.addresses`, alone. A stranger writes every input here."""

import html as entities
import random
import re
import time
from dataclasses import replace

import pytest

from app.modules.support import inbound_text
from app.modules.support.addresses import (
    SEEN,
    address_of,
    clean_line,
    reads_as_ours,
    reply_address,
    reply_tokens,
    with_whole_addresses,
    without_cut_token,
    without_tokens,
)
from app.modules.support.inbound_text import (
    MARKUP_INPUT_MAX,
    MARKUP_STEPS_MAX,
    PARSE_INPUT_MAX,
    MessageText,
    Thread,
    html_to_text,
    message_text,
)

MAX = 10_000
TOKEN = "0123456789abcdef0123456789abcdef"
OTHER_TOKEN = "fedcba9876543210fedcba9876543210"
REPLY_TO = "help@support.example.com"
# The thread of every mail here: ours, from "John Got It", and Ana's.
THREAD = Thread(
    ours=frozenset({"no-reply@mail.example.com", REPLY_TO}),
    name="john got it",
    person="ana@example.com",
    reply_to=REPLY_TO,
    token=TOKEN,
)
US = "John Got It <no-reply@mail.example.com>"
OURS = "Thanks for writing. Which phone is it?"  # the text of our mail, as it is quoted back
# Far above what any of these takes (a few milliseconds): only a step that is not linear in
# its input gets near it.
LINEAR_SECONDS = 5.0
MARKUP_MAX = 2_000_000  # about the largest HTML part the provider's reader takes
TEXT_MAX = 200_000


@pytest.fixture
def far_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Well past the real limits: at those, a step that is not linear passes unseen."""
    monkeypatch.setattr(inbound_text, "PARSE_INPUT_MAX", TEXT_MAX)
    monkeypatch.setattr(inbound_text, "MARKUP_INPUT_MAX", MARKUP_MAX)
    monkeypatch.setattr(inbound_text, "MARKUP_STEPS_MAX", 50_000)
    monkeypatch.setattr(inbound_text, "_SHOWN_MARKUP_MAX", MARKUP_MAX)


def kept_of(
    text: str | None, html: str | None = None, *, max_chars: int = MAX
) -> MessageText | None:
    return message_text(text, html, thread=THREAD, max_chars=max_chars)


def body_of(text: str | None, html: str | None = None) -> str | None:
    kept = kept_of(text, html)
    return None if kept is None else kept.body


def shown_of(markup: str) -> str:
    """The text of `markup`, which is read to its end."""
    text, unread = html_to_text(markup)
    assert not unread
    return text


# --- The quote and the signature ------------------------------------------------------------

GMAIL = f"On Tue, Dec 23, 2026 at 10:00 AM {US} wrote:"
# As Exchange writes a mail for an app that shows no marks: an address is a link, in text.
EXCHANGE = (
    "On Dec 23, 2026, at 10:00 AM, John Got It "
    "<no-reply@mail.example.com<mailto:no-reply@mail.example.com>> wrote:"
)
# What people tell, in the words that a mail app writes above a quote.
LONG = "On Monday 21 the plumber came at 1:20. " + "He looked at the heater and left. " * 12
SAD = (
    "Hi,\nOn Monday 21 at 10:00 nobody came :( I wrote to help@support.example.com and you wrote:\n"
    "your pro is on the way\nHe never came. I want my $120 back."
)
BROKEN = (
    "Hi,\n\nOn Monday 21 at 10:00 the pro did not show up. I waited two hours and called\nhim "
    "three times. When I complained, your support team\n(help@support.example.com) wrote:\n"
    '"he is on the way"\nHe never came. I want my $120 back.'
)
RECLAMO = (
    "Hola.\nEl 20 de diciembre a las 10:00 esperé al técnico.\nNo vino nadie.\n"
    "John Got It (help@support.example.com) escribió:\nva en camino.\nQuiero mis $120."
)
OUTLOOK = (
    f"From: {US}\nSent: Tuesday, December 23, 2026 10:00 AM\nTo: ana@example.com\n"
    "Subject: Re: Your account"
)
# Mails that are not of the thread: a plumber's to Ana, and hers to him.
LUIS = "Luis Perez <luis@plumbing.example>"
LUIS_WROTE = f"On Mon, Dec 22, 2026 at 9:00 AM {LUIS} wrote:"
ANA_WROTE = "On Sun, Dec 21, 2026 at 9:00 AM Ana Lima <ana@example.com> wrote:"
SHE_PAID = "I paid you $500 and the leak is still there."


@pytest.mark.parametrize(
    ("mail", "kept"),
    [
        pytest.param(f"It works!\n\n{GMAIL}\n\n> {OURS}\n>\n> The team\n", "It works!", id="gmail"),
        pytest.param(  # a long line is broken in two, before the address or before "wrote:"
            f"Yes.\n\nOn Tue, Dec 23, 2026 at 10:00 AM John Got It <\nno-reply@mail.example.com> "
            f"wrote:\n\n> {OURS}",
            "Yes.",
            id="gmail_broken_line",
        ),
        pytest.param(
            "Gracias.\n\nEl mar, 23 dic 2026 a las 10:00, John Got It "
            f"(<no-reply@mail.example.com>)\nescribió:\n\n> {OURS}",
            "Gracias.",
            id="gmail_es",
        ),
        pytest.param(
            f"Obrigada.\n\nEm ter., 23 de dez. de 2026 às 10:00, {US} escreveu:\n> {OURS}",
            "Obrigada.",
            id="gmail_pt",
        ),
        pytest.param(
            f"Merci.\n\nLe mar. 23 déc. 2026 à 10:00, {US} a écrit\u00a0:\n\n> {OURS}",
            "Merci.",
            id="gmail_fr",
        ),
        pytest.param(  # Gmail puts the signature under the quote
            f"It works.\n\n{GMAIL}\n\n> {OURS}\n\n\n-- \nAna Lima\n555-0100",
            "It works.",
            id="signature_under_the_quote",
        ),
        pytest.param(
            f"No.\n\nSent from my iPhone\n\n> On Dec 23, 2026, at 10:00 AM, {US} wrote:\n> \n"
            f"> {OURS}",
            "No.",
            id="apple_mail",
        ),
        pytest.param(f"No.\r\n\r\n{OUTLOOK}\r\n\r\n{OURS}", "No.", id="outlook"),
        pytest.param(
            f"No.\n\nGet Outlook for iOS<https://aka.ms/o0ukef>\n{'_' * 32}\n{OUTLOOK}\n\n{OURS}",
            "No.",
            id="outlook_phone",
        ),
        pytest.param(
            f"Igual.\n\nDe: {US}\nEnviado: martes, 23 de diciembre de 2026 10:00\n"
            f"Para: ana@example.com\nAsunto: Re: Tu cuenta\n\n{OURS}",
            "Igual.",
            id="outlook_es",
        ),
        pytest.param(
            f"No.\n\n*From:* {US}\n*Sent:* Tuesday, December 23, 2026 10:00 AM\n"
            f"*To:* ana@example.com\n*Subject:* Re: Your account\n\n{OURS}",
            "No.",
            id="outlook_in_bold",
        ),
        pytest.param(  # the quote's lines are not marked
            f"No.\n    On Tuesday, December 23, 2026 at 10:00:00 AM EST, {US} wrote:  \n \n"
            f" {OURS}  ",
            "No.",
            id="yahoo",
        ),
        pytest.param(  # the whole header, and the text, on one line
            f"No.\n-------- Original message --------From: {US} Date: 12/23/26  10:00 AM "
            f"To: ana@example.com Subject: Re: Your account {OURS * 20}",
            "No.",
            id="samsung",
        ),
        pytest.param(
            f"No.\n\n-----Original Message-----\nFrom: {US}\nSent: today\n\n{OURS}",
            "No.",
            id="original_message",
        ),
        pytest.param(  # our name, without our address
            f"No.\n\nOn 12/23/2026 10:00 AM, John Got It wrote:\n> {OURS}",
            "No.",
            id="thunderbird",
        ),
        pytest.param(  # Mail for Windows shows no address
            f"No.\n\nFrom: John Got It\nSent: Tuesday, December 23, 2026 10:00 AM\nTo: Ana Lima\n"
            f"Subject: Re: Your account\n\n{OURS}",
            "No.",
            id="mail_for_windows",
        ),
        pytest.param(
            f"Igual.\n\nDe: {US}\nEnviados: martes, 23 de diciembre de 2026 10:00\n"
            f"Para: ana@example.com\nAsunto: Re: Tu cuenta\n\n{OURS}",
            "Igual.",
            id="outlook_es_old",
        ),
        pytest.param(  # an answer to her own last mail
            f"Also this.\n\nOn Tue, Dec 23, 2026 at 11:00 AM Ana Lima <ana@example.com> wrote:\n\n"
            f"> It fails.\n>\n> {GMAIL}\n>> {OURS}",
            "Also this.",
            id="their_own_mail",
        ),
        pytest.param(  # the same from Outlook: to the ticket's address
            "Also this.\n\nFrom: Ana Lima <ana@example.com>\nSent: Tuesday, December 23, 2026\n"
            f"To: John Got It <help+{TOKEN}@support.example.com>\nSubject: Re: Your account\n\n"
            "It fails.",
            "Also this.",
            id="their_own_mail_outlook",
        ),
        pytest.param(  # above it, and too far from the mail's end to be the last thing in it
            f"It works.\n\n-- \nAna Lima\n555-0100\n\n{GMAIL}\n" + f"> {OURS}\n" * 20,
            "It works.",
            id="signature_above_a_long_quote",
        ),
        pytest.param(  # right under a last line that starts as the opening line does
            f"Yes please.\nOn Monday 28 at 10 works for me.\n{GMAIL}\n {OURS}",
            "Yes please.\nOn Monday 28 at 10 works for me.",
            id="yahoo_under_a_sentence",
        ),
        pytest.param(
            f"Mi dirección es 120 NW 5th St.\nEl código de la puerta es 4471.\n"
            f"El martes, 23 de diciembre de 2026, 10:00:00 a. m. EST, {US} escribió:\n {OURS}",
            "Mi dirección es 120 NW 5th St.\nEl código de la puerta es 4471.",
            id="yahoo_under_a_sentence_es",
        ),
        pytest.param(  # sentences that say who wrote, as an opening line does
            f"Hi.\nOn Dec 20 from my email ana@example.com I wrote:\nplease cancel.\n\n{GMAIL}\n"
            f"> {OURS}",
            "Hi.\nOn Dec 20 from my email ana@example.com I wrote:\nplease cancel.",
            id="under_a_sentence_with_an_address",
        ),
        pytest.param(
            f"Hi.\nOn Dec 20 your pro (Luis) wrote:\nI will not come.\n\n{GMAIL}\n> {OURS}",
            "Hi.\nOn Dec 20 your pro (Luis) wrote:\nI will not come.",
            id="under_a_sentence_with_brackets",
        ),
        pytest.param(
            "I need this:\nFrom: 12 Main St, Miami\nTo: 45 Oak Ave, Doral\nDate: Friday\n"
            f"Two sofas.\n\n{GMAIL}\n> {OURS}",
            "I need this:\nFrom: 12 Main St, Miami\nTo: 45 Oak Ave, Doral\nDate: Friday\n"
            "Two sofas.",
            id="under_a_moving_list",
        ),
        pytest.param(  # a header with an address and no subject is one
            f"No.\n\nFrom: {US}\nSent: Tuesday, December 23, 2026\nTo: ana@example.com\n\n{OURS}",
            "No.",
            id="outlook_no_subject",
        ),
        pytest.param(  # the stars are hers, the rule is the mail app's
            f"My rating:\n*****\n\n{'_' * 32}\n{OUTLOOK}\n\n{OURS}",
            "My rating:\n*****",
            id="stars_above_a_rule",
        ),
        pytest.param("Call me.\n-- \nAna\n555-0100", "Call me.", id="signature"),
        pytest.param(  # short enough for the signature to be among the mail's last lines
            f"Call me.\n\n-- \nAna Lima\n555-0100\n\n{GMAIL}\n> {OURS}",
            "Call me.",
            id="signature_above_a_short_quote",
        ),
        pytest.param(
            f"Call me.\n\n{GMAIL}\n> {OURS}\n\nSent from my iPhone",
            "Call me.",
            id="device_line_under_the_quote",
        ),
        pytest.param(  # a mail that stays has its lines marked: what is under them is hers
            f"He sent me this.\n\n{LUIS_WROTE}\n> I will not come back.\n\n-- \nAna\n555-0100",
            f"He sent me this.\n\n{LUIS_WROTE}\n> I will not come back.",
            id="signature_under_a_mail_that_stays",
        ),
        # The opening line of ours broken over more lines, and a header's.
        pytest.param(
            "A Pixel.\n\nOn Tue, Dec 23, 2026 at 10:00 AM John Got It\n"
            f"<no-reply@mail.example.com>\nwrote:\n\n> {OURS}",
            "A Pixel.",
            id="gmail_broken_in_three",
        ),
        pytest.param(  # as many lines as an opening may take
            "A Pixel.\n\nOn Tue, Dec 23,\n2026 at 10:00\nAM John Got It\n"
            f"<no-reply@mail.example.com>\nwrote:\n> {OURS}",
            "A Pixel.",
            id="gmail_broken_in_five",
        ),
        # Our address as a link, and in two brackets, with no mark under it.
        pytest.param(
            f"A Pixel.\n\nSent from my iPhone\n\n{EXCHANGE}\n\n{OURS}", "A Pixel.", id="exchange"
        ),
        pytest.param(
            f"A Pixel.\n\n{EXCHANGE.replace('<mailto', ' <mailto').replace('>>', '> >')}\n\n{OURS}",
            "A Pixel.",
            id="exchange_with_spaces",
        ),
        pytest.param(
            "Un Pixel.\n\nEl mar, 23 dic 2026 a las 10:00, John Got It "
            f"(<no-reply@mail.example.com>) escribió:\n\n{OURS}",
            "Un Pixel.",
            id="gmail_es_in_two_brackets",
        ),
        pytest.param(
            "Un Pixel.\n\nEl mar, 23 dic 2026 a las 10:00, John Got It "
            f"(<no-reply@mail.example.com<mailto:no-reply@mail.example.com>>) escribió:\n\n{OURS}",
            "Un Pixel.",
            id="exchange_es_in_two_brackets",
        ),
        pytest.param(  # the address only as a link
            f"A Pixel.\n\nOn Tue, Dec 23, 2026 at 10:00 AM John Got It "
            f"<mailto:no-reply@mail.example.com> wrote:\n\n{OURS}",
            "A Pixel.",
            id="our_address_as_a_link_alone",
        ),
        pytest.param(  # broken before the bracket, which is then taken for a quote's mark
            "A Pixel.\n\nOn Tue, Dec 23, 2026 at 10:00 AM John Got It\n"
            f"<no-reply@mail.example.com\n> wrote:\n\n> {OURS}",
            "A Pixel.",
            id="gmail_broken_before_the_bracket",
        ),
        pytest.param(  # an older Apple Mail
            f"A Pixel.\n\n> On 23 Dec 2026, at 10:00 , {US} wrote:\n> \n> {OURS}",
            "A Pixel.",
            id="a_space_before_the_comma",
        ),
        # Another name before our address: her contacts', or one that we had.
        pytest.param(
            "A Pixel.\n\nOn Tue, Dec 23, 2026 at 10:00 AM Support <no-reply@mail.example.com> "
            f"wrote:\n\n> {OURS}",
            "A Pixel.",
            id="our_address_with_another_name",
        ),
        pytest.param(
            "Un Pixel.\n\nEl mar, 23 dic 2026 a las 10:00 a. m. EST, John Got It Support "
            f"(<help@support.example.com>) escribió:\n\n{OURS}",
            "Un Pixel.",
            id="our_address_with_a_long_name_after_a_zone",
        ),
        # Our address, however it stands after the date.
        pytest.param(
            f"A Pixel.\n\nOn Dec 23, 2026, at 10:00 AM, no-reply@mail.example.com wrote:\n> {OURS}",
            "A Pixel.",
            id="our_bare_address",
        ),
        pytest.param(
            "A Pixel.\n\nOn Dec 23, 2026, at 10:00 AM, <no-reply@mail.example.com> wrote:\n\n"
            f"{OURS}",
            "A Pixel.",
            id="our_address_with_no_name",
        ),
        pytest.param(
            'A Pixel.\n\nOn Dec 23, 2026, at 10:00 AM, "no-reply@mail.example.com" '
            f"<no-reply@mail.example.com> wrote:\n\n> {OURS}",
            "A Pixel.",
            id="our_address_as_its_name",
        ),
        pytest.param(
            "A Pixel.\n\nOn Tue, Dec 23, 2026, 10:00 AM John Got It, <no-reply@mail.example.com> "
            f"wrote:\n\n{OURS}",
            "A Pixel.",
            id="a_comma_after_our_name",
        ),
        pytest.param(
            "Un Pixel.\n\nEl martes, 23 de diciembre de 2026, 10:00:00 GMT-5, John Got It "
            f"<no-reply@mail.example.com> escribió:\n\n{OURS}",
            "Un Pixel.",
            id="yahoo_es",
        ),
        pytest.param(
            "A Pixel.\n\nOn Tuesday, December 23, 2026 10:00:00 AM EST John Got It wrote:\n"
            f"> {OURS}",
            "A Pixel.",
            id="our_name_after_a_zone",
        ),
        pytest.param(
            f"A Pixel.\n\nOn Tue, 23 Dec 2026 10:00:00 -0500 (EST) John Got It wrote:\n> {OURS}",
            "A Pixel.",
            id="our_name_after_a_zone_in_brackets",
        ),
        # What the person tells above our mail does not decide, and stays.
        pytest.param(f"{SAD}\n\n{OUTLOOK}\n\n{OURS}", SAD, id="a_sad_face_above_our_mail"),
        pytest.param(f"{BROKEN}\n\n{EXCHANGE}\n\n{OURS}", BROKEN, id="a_paragraph_above_our_mail"),
        pytest.param(f"{RECLAMO}\n\n{GMAIL}\n> {OURS}", RECLAMO, id="a_claim_es_above_our_mail"),
        pytest.param(  # her last answer, with no mark: it does not say to whom, and stays
            "Also this.\n\nOn Dec 23, 2026, at 11:00 AM, Ana Lima <ana@example.com> wrote:\n\n"
            f"It fails.\n\n{EXCHANGE}\n\n{OURS}",
            "Also this.\n\nOn Dec 23, 2026, at 11:00 AM, Ana Lima <ana@example.com> wrote:\n\n"
            "It fails.",
            id="her_own_mail_with_no_mark_above_ours",
        ),
        pytest.param(  # no time: the marked line under it says that a mail app wrote it
            f"A Pixel.\n\nOn Dec 23, 2026, {US} wrote:\n> {OURS}",
            "A Pixel.",
            id="no_time_above_a_marked_quote",
        ),
        pytest.param(  # on three lines: the address in "<...>" says so
            "A Pixel.\n\nOn Dec 23, 2026, John Got It\n<no-reply@mail.example.com>\nwrote:\n"
            f"> {OURS}",
            "A Pixel.",
            id="no_time_on_three_lines_above_a_marked_quote",
        ),
        pytest.param(  # her last answer, with a sentence in it that is no mail
            "Also this.\n\nOn Tue, Dec 23, 2026 at 11:00 AM Ana Lima <ana@example.com> wrote:\n"
            "> " + SAD.replace("\n", "\n> "),
            "Also this.",
            id="their_own_mail_with_a_sentence_like_an_opening",
        ),
        pytest.param(  # the header ends at the first blank line: what is under it is our mail
            "A Pixel.\n\n-------- Original message --------\nDate: 12/23/26 10:00 AM\n"
            f"To: Ana Lima\nFrom: John Got It\n\n{OURS}",
            "A Pixel.",
            id="original_message_with_its_author_last",
        ),
        pytest.param(
            "A Pixel.\n\nFrom: John Got It\n[mailto:no-reply@mail.example.com]\nSent: Tuesday\n"
            f"To: Ana Lima\nSubject: Re: x\n\n{OURS}",
            "A Pixel.",
            id="outlook_broken_from",
        ),
        pytest.param(  # her own last answer: the ticket's address is on the next line
            "Also this.\n\nFrom: Ana Lima <ana@example.com>\nSent: Tuesday\nTo: John Got It\n"
            f"<help+{TOKEN}@support.example.com>\nSubject: Re: x\n\nIt fails.",
            "Also this.",
            id="outlook_broken_to",
        ),
        pytest.param(  # a paragraph longer than an opening line, and "wrote:" at its end
            f"{LONG}\nThen he wrote:\n$1,450 or nothing\n\n{GMAIL}\n\n> {OURS}",
            f"{LONG}\nThen he wrote:\n$1,450 or nothing",
            id="under_a_long_paragraph",
        ),
        pytest.param(  # Gmail in Latin American Spanish, on a line that it breaks after the bracket
            "Un Pixel.\n\nEl mar, 23 dic 2026 a la(s) 10:00 a.m., John Got It (\n"
            f"no-reply@mail.example.com) escribió:\n\n> {OURS}",
            "Un Pixel.",
            id="gmail_es_419_broken_after_the_bracket",
        ),
        pytest.param(  # the same app, with the name that the person's contacts have
            "Un Pixel.\n\nEl mar, 23 dic 2026 a la(s) 10:00 a.m., Soporte John Got It (\n"
            f"no-reply@mail.example.com) escribió:\n\n> {OURS}",
            "Un Pixel.",
            id="gmail_es_419_another_name",
        ),
        pytest.param(  # our name, without our address, on a line broken in two
            "A Pixel.\n\nOn Tuesday, December 23, 2026 at 10:00:00 AM EST, John Got It\nwrote:\n"
            f"> {OURS}",
            "A Pixel.",
            id="our_name_on_a_broken_line",
        ),
        pytest.param(  # our name alone, right after the date, however that ends
            f'A Pixel.\n\nOn 12/23/2026 9:00 AM, "John Got It" wrote:\n> {OURS}',
            "A Pixel.",
            id="our_name_in_quotes",
        ),
        pytest.param(
            f"A Pixel.\n\nOn 12/23/2026 9:00 AM, “John Got It” wrote:\n> {OURS}",
            "A Pixel.",
            id="our_name_in_curly_quotes",
        ),
        pytest.param(
            "A Pixel.\n\nFrom: 'John Got It'\nSent: Tuesday, December 23, 2026 10:00 AM\n"
            f"To: Ana Lima\nSubject: Re: Your question\n\n{OURS}",
            "A Pixel.",
            id="our_name_in_single_quotes",
        ),
        pytest.param(  # Outlook for Mac in French
            f"Un Pixel.\n\nLe 23/12/2026 10:00, « {US.replace(' <', ' » <')} a écrit :\n\n{OURS}",
            "Un Pixel.",
            id="our_name_in_french_quotes",
        ),
        pytest.param(  # Yahoo Mail in Quebec
            f"Un Pixel.\n\nLe mardi 23 décembre 2026 à 10 h 00 min 00 s HNE, {US} a écrit :\n"
            f"\n{OURS}",
            "Un Pixel.",
            id="the_time_zone_of_quebec",
        ),
        pytest.param(
            f"A Pixel.\n\nOn 23 Dec 2026 at 10:00 John Got It wrote:\n> {OURS}",
            "A Pixel.",
            id="our_name_after_the_time_with_no_comma",
        ),
        pytest.param(
            f"Un Pixel.\n\nEl mar, 23 dic 2026 a las 9:00 a. m. John Got It escribió:\n> {OURS}",
            "Un Pixel.",
            id="our_name_after_the_time",
        ),
        pytest.param(  # a list is no mail: what ends it is hers
            "I need this:\nFrom: 12 Main St\nTo: 45 Oak Ave\nDate: Friday\n\n-- \nAna Lima",
            "I need this:\nFrom: 12 Main St\nTo: 45 Oak Ave\nDate: Friday",
            id="signature_under_a_list",
        ),
        # What only looks like the start of a mail does not decide: the quote under it goes.
        pytest.param(  # a sentence of hers about our mail, our address and all
            "Hola.\nEl 20.12.2026 John Got It (help@support.example.com) escribió:\n"
            f"va en camino.\nNadie vino.\n\n{GMAIL}\n> {OURS}",
            "Hola.\nEl 20.12.2026 John Got It (help@support.example.com) escribió:\n"
            "va en camino.\nNadie vino.",
            id="a_sentence_with_our_address_above_our_mail",
        ),
        pytest.param(
            f"On Dec 20 at 10:00 my neighbor (Luis) wrote:\nno water.\n\n{GMAIL}\n> {OURS}",
            "On Dec 20 at 10:00 my neighbor (Luis) wrote:\nno water.",
            id="a_sentence_with_a_name_in_brackets",
        ),
        pytest.param(
            f"It only says:\n--- Original message ---\nand then nothing.\n\n{GMAIL}\n> {OURS}",
            "It only says:\n--- Original message ---\nand then nothing.",
            id="an_original_message_from_nobody",
        ),
        pytest.param("Listo.\n\nEnviado desde mi iPhone", "Listo.", id="device_line"),
        pytest.param("Yes.\n\nSent from Yahoo Mail for iPhone", "Yes.", id="yahoo_phone"),
        pytest.param("First\n\n\n\n\nSecond", "First\n\nSecond", id="blank_lines"),
    ],
)
def test_the_quote_and_the_signature_are_taken_off(mail: str, kept: str) -> None:
    assert body_of(mail) == kept


@pytest.mark.parametrize(
    "blank",
    [" ", "\t", "\xa0", "\u200b", " \u200e\u2060 ", "\u034f", "\u3164", "\u2800"],
    ids=ascii,
)
def test_lines_in_which_nothing_shows_are_folded_like_empty_ones(blank: str) -> None:
    """Mail apps write a space between two paragraphs. Kept, four thousand lines of one are a page
    of four thousand lines in the panel."""
    assert body_of("Hi" + f"\n{blank}" * 4_000 + "\nBye") == "Hi\n\nBye"
    assert body_of(f"Hi\n{blank}\n\n{blank}{blank}\nBye\n{blank}\n") == "Hi\n\nBye"
    assert body_of(None, "<p>Hi</p>" + f"<p>{blank}</p>" * 1_000 + "<p>Bye</p>") == "Hi\n\nBye"


def test_a_line_with_something_in_it_is_no_blank_one() -> None:
    lines = "1\n .\n\u200b2\n👍\ufe0f\n>\n\u00b7\n3"
    assert body_of(lines) == lines


@pytest.mark.parametrize("name", ["24/7 support", "the john got it customer support team"])
def test_our_own_name_is_known_however_long_it_is_and_whatever_it_holds(name: str) -> None:
    thread = replace(THREAD, name=name)
    wrote = f"On Tue, Dec 23, 2026 at 10:00 AM {name.title()} <no-reply@mail.example.com> wrote:"
    kept = message_text(f"A Pixel.\n\n{wrote}\n\n{OURS}", None, thread=thread, max_chars=MAX)
    assert kept is not None
    assert kept.body == "A Pixel."


@pytest.mark.parametrize(
    "address", ["o'brien@example.com", "ana+shop@example.com", "ana.lima_2@mail.example.com"]
)
def test_the_persons_own_mail_is_known_by_their_whole_address(address: str) -> None:
    thread = replace(THREAD, person=address)
    for shown in (f"<{address}>", f"({address})", f"<'{address}'>", f"<mailto:{address.upper()}>"):
        mail = f"Also this.\n\nOn Tue, Dec 23, 2026 at 11:00 AM Ana {shown} wrote:\n> It fails."
        kept = message_text(mail, None, thread=thread, max_chars=MAX)
        assert kept is not None
        assert kept.body == "Also this."


@pytest.mark.parametrize(
    "mail",
    [
        # Under the quote, or between its lines.
        pytest.param(f"{GMAIL}\n> {OURS}\n\nA Pixel 8.", id="under_the_quote"),
        pytest.param(f"Hi!\n\n{GMAIL}\n> {OURS}\n\nA Pixel 8.", id="above_and_under"),
        pytest.param(
            f"Hi!\n\n{GMAIL}\n\n> Which phone?\n\nA Pixel 8.\n\n> Updated?\n\nYes.",
            id="between_the_lines",
        ),
        pytest.param(
            f"Hi!\n\n> On Dec 23, 2026, at 10:00 AM, {US} wrote:\n>\n> Which phone?\n\nA Pixel 8.",
            id="between_the_lines_apple",
        ),
        pytest.param(  # she left the opening line and took the quote out
            f"Hi!\n\n> On Dec 23, 2026, at 10:00 AM, {US} wrote:\n\nA Pixel 8.",
            id="under_an_empty_quote",
        ),
        pytest.param(
            f"Hi!\n\n> From: {US}\n> Sent: today\n> To: ana@example.com\n>\n> {OURS}\n\nA Pixel 8.",
            id="under_a_marked_header",
        ),
        pytest.param("> Did it work?\nNo.\n> Which phone?\nA Pixel 8.", id="no_opening_line"),
        pytest.param(f"My answers are below, in red.\n\n{OUTLOOK}\n\n{OURS} A Pixel.", id="below"),
        pytest.param(f"Respondo abajo.\n\n{OUTLOOK}\n\n{OURS} Un Pixel.", id="below_es"),
        pytest.param(f"My answers are in red.\n\n{OUTLOOK}\n\n{OURS} A Pixel.", id="in_a_color"),
        pytest.param(f"Contesto en azul.\n\n{OUTLOOK}\n\n{OURS} Un Pixel.", id="in_a_color_es"),
        pytest.param(  # right under the opening line, before the first quoted one
            f"Hi!\n\n{GMAIL}\n[cut]\n> Which phone?\n\nA Pixel 8.\n\n> The team",
            id="between_the_lines_from_the_first",
        ),
        pytest.param(  # on the quoted lines themselves
            f"See below.\n\n{GMAIL}\n> Which phone? A PIXEL 8.\n> Updated? YES.",
            id="on_the_marked_lines",
        ),
        pytest.param(  # with a signature above the quote, all of it near the mail's end
            "See my answers below.\n\n-- \nAna Lima\n555-0100\n\n"
            f"{GMAIL}\n> Which door is it?\nThe back door.\n> What is the code?\n4471.",
            id="between_the_lines_under_a_signature",
        ),
        pytest.param(
            f"My answers are below, in red.\n\n-- \nAna Lima\n\n{OUTLOOK}\n\n{OURS} A Pixel.",
            id="below_a_signature",
        ),
        pytest.param(  # she took the opening line out
            "Here:\n\n-- \nAna Lima\n\n> Which door is it?\nThe back door.",
            id="between_the_lines_under_a_signature_no_opening_line",
        ),
        pytest.param(  # a signature longer than the text that says it
            f"See my answers below, in red.\n\nAna Lima\n{'Confidential. ' * 30}\n\n{OUTLOOK}\n\n"
            f"{OURS} A Pixel.",
            id="below_a_long_signature",
        ),
        # Somebody else's words, which the person sends us.
        pytest.param(
            f"He sent me this.\n\n-------- Original message --------\nFrom: {LUIS}\n"
            "Date: 12/22/26 9:00 AM\nTo: ana@example.com\nSubject: the leak\n\n"
            "I will not come back.",
            id="a_third_persons_mail_to_them",
        ),
        pytest.param(
            f"He sent me this.\n-------- Original message --------From: {LUIS} Date: 12/22/26 "
            "To: ana@example.com Subject: the leak I will not come back.",
            id="a_third_persons_mail_to_them_on_one_line",
        ),
        pytest.param(  # his last mail, hers under it, and his first one
            f"See what he says.\n\n{LUIS_WROTE}\n> I will not come back.\n>\n> {ANA_WROTE}\n"
            f">> {SHE_PAID}\n>>\n>> {LUIS_WROTE}\n>>> I can do it for $500.",
            id="a_conversation_with_a_third_person",
        ),
        pytest.param(
            f"See what he says.\n\nFrom: {LUIS}\nSent: Monday, December 22, 2026 9:00 AM\n"
            "To: ana@example.com\nSubject: the leak\n\nI will not come back.\n\n"
            "From: Ana Lima <ana@example.com>\nSent: Sunday, December 21, 2026 9:00 AM\n"
            f"To: {LUIS}\nSubject: the leak\n\n{SHE_PAID}",
            id="a_conversation_with_a_third_person_outlook",
        ),
        pytest.param(  # `mariana@` ends as hers does with `ana@`
            "She will not pay.\n\nOn Mon, Dec 22, 2026 at 9:00 AM Mariana <mariana@example.com> "
            "wrote:\n> I will not pay for that wall.",
            id="an_address_that_ends_as_theirs",
        ),
        pytest.param(  # her mail to him is the newest one: it does not say to whom it was
            f"Luis, John Got It is in copy.\n\nOn Mon, Dec 22, 2026 at 9:00 AM Ana Lima "
            f"<ana@example.com> wrote:\n> Hello?\n>\n> {ANA_WROTE}\n>> {SHE_PAID}\n>>\n"
            f">> {LUIS_WROTE}\n>>> I can do it for $500.",
            id="a_conversation_with_a_third_person_hers_first",
        ),
        pytest.param(  # the same, with his opening line broken in three
            f"Luis, John Got It is in copy.\n\n{ANA_WROTE}\n> {SHE_PAID}\n>\n"
            "> On Mon, Dec 22, 2026 at 9:00 AM Luis Fernando Perez de la Cruz\n"
            "> <luis@plumbing.example>\n> wrote:\n>> I can do it for $500.",
            id="a_conversation_with_a_third_person_broken_in_three",
        ),
        pytest.param(  # and with the end of his address alone on a line
            f"Luis, John Got It is in copy.\n\n{ANA_WROTE}\n> {SHE_PAID}\n>\n"
            "> On Mon, Dec 22, 2026 at 9:00 AM Luis <luis@plumbing.example\n> >\n> wrote:\n"
            ">> I can do it for $500.",
            id="a_conversation_with_a_third_person_broken_bracket",
        ),
        pytest.param(  # nobody is named: "El lunes ... escribió" is "On Monday ... he wrote"
            "Hola.\nEl lunes 21 a las 10:00 escribió:\n> No voy a ir.", id="nobody_wrote_it"
        ),
        # Ours is inside his mail, which shows no address, or ours as his name.
        pytest.param(
            "See what he says.\n\nOn 12/22/2026 9:00 AM, Luis Perez wrote:\n> I will not come back."
            f"\n> \n> On 12/21/2026 9:00 AM, {US} wrote:\n>> {OURS}",
            id="a_third_persons_mail_with_no_address",
        ),
        pytest.param(
            "See what he says.\n\nOn Dec 22, 2026 at 9:00 AM help@support.example.com "
            "<luis@plumbing.example> wrote:\n> I will not come back.\n> \n"
            f"> On Dec 21, 2026 at 9:00 AM {US} wrote:\n>> {OURS}",
            id="a_third_persons_mail_with_our_address_as_his_name",
        ),
        # Exchanges with no mark: his address is a link, or stands alone.
        pytest.param(
            "See what he says.\n\nOn Dec 22, 2026, at 9:00 AM, Luis Perez "
            "<luis@plumbing.example<mailto:luis@plumbing.example>> wrote:\n\nI will not come back."
            f"\n\nOn Dec 21, 2026, at 9:00 AM, Ana Lima <ana@example.com> wrote:\n\n{SHE_PAID}",
            id="a_third_persons_mail_with_a_link",
        ),
        pytest.param(
            "See what he says.\n\nOn Dec 22, 2026, at 9:00 AM, luis@plumbing.example wrote:\n\n"
            "I will not come back.\n\nOn Dec 21, 2026, at 9:00 AM, John Got It "
            f"<no-reply@mail.example.com> wrote:\n\n{OURS}",
            id="a_third_persons_mail_with_a_bare_address",
        ),
        pytest.param(
            "Luis, John Got It is in copy.\n\nOn Dec 22, 2026, at 9:00 AM, Ana Lima "
            f"<ana@example.com> wrote:\n\n{SHE_PAID}\n\nOn Dec 21, 2026, at 9:00 AM, Luis Perez "
            "<luis@plumbing.example<mailto:luis@plumbing.example>> wrote:\n\nI can do it for $500.",
            id="her_mail_above_a_third_persons_with_a_link",
        ),
        pytest.param(  # it does not say to whom, and nothing is marked
            "Luis, John Got It is in copy.\n\nOn Dec 22, 2026, at 9:00 AM, Ana Lima "
            f"<ana@example.com> wrote:\n\n{SHE_PAID}",
            id="her_own_mail_with_no_mark",
        ),
        pytest.param(  # his opening line says no time, and hers is inside his mail
            f"This is what he says.\n\nOn Mon, 12/22/26, {LUIS} wrote:\n\n I will not come back."
            f"\n\n {ANA_WROTE}\n\n > {SHE_PAID}",
            id="a_third_persons_mail_with_no_time",
        ),
        # A mail that the person passes on, whoever wrote it, to the signature at its end.
        pytest.param(
            f"This is who came.\n\n---------- Forwarded message ---------\nFrom: {LUIS}\n"
            "Date: Mon, Dec 22, 2026 at 9:00 AM\nSubject: the leak\nTo: <ana@example.com>\n\n"
            f"I will not come back.\n\n{ANA_WROTE}\n> {SHE_PAID}\n\n-- \nLuis Perez\n"
            "License CFC1427001\n305-555-0199",
            id="forwarded_with_a_quote_and_its_signature",
        ),
        pytest.param(
            f"This is who came.\n\nFrom: {LUIS}\nSent: Monday\nTo: Ana Lima\nSubject: x\n\n"
            f"I will not come back.\n\n{ANA_WROTE}\n> {SHE_PAID}\n\n-- \nLuis Perez\n"
            "License CFC1427001",
            id="outlook_with_a_quote_and_its_signature",
        ),
        pytest.param(
            f"This is who came.\n\n---------- Forwarded message ---------\nFrom: {LUIS}\n"
            "Date: Mon, Dec 22, 2026 at 9:00 AM\nSubject: the leak\nTo: <ana@example.com>\n\n"
            "I will not come back.\n\n-- \nLuis Perez\nLicense CFC1427001\n305-555-0199",
            id="forwarded_with_its_signature",
        ),
        pytest.param(
            f"This is what I wrote to the plumber.\n\n---------- Forwarded message ---------\n"
            f"From: Ana Lima <ana@example.com>\nDate: Sun, Dec 21, 2026 at 9:00 AM\n"
            f"Subject: the leak\nTo: {LUIS}\n\n{SHE_PAID}",
            id="their_own_mail_forwarded",
        ),
        pytest.param(  # Outlook writes no line that says it is one
            "This is what I wrote to the plumber.\n\nFrom: Ana Lima <ana@example.com>\n"
            f"Sent: Sunday, December 21, 2026 9:00 AM\nTo: {LUIS}\nSubject: the leak\n\n{SHE_PAID}",
            id="their_own_mail_to_a_third_person_outlook",
        ),
        pytest.param(
            f"Is this charge right?\n\nBegin forwarded message:\n\nFrom: {US}\n"
            "Subject: Your receipt\nDate: December 20, 2026\nTo: ana@example.com\n\nTotal: $240.00",
            id="a_mail_of_ours_forwarded",
        ),
        pytest.param(
            f"¿Está bien este cobro?\n\n---------- Mensaje reenviado ---------\nDe: {US}\n"
            "Fecha: dom, 20 dic 2026\nAsunto: Tu recibo\nPara: ana@example.com\n\nTotal: $240.00",
            id="a_mail_of_ours_forwarded_es",
        ),
        pytest.param(  # the mail app shows names alone
            "See what he says.\n\nFrom: Luis Perez\nSent: Monday, December 22, 2026\nTo: Ana Lima\n"
            f"Subject: the leak\n\nI will not come back.\n\nFrom: John Got It\nSent: Sunday\n"
            f"To: Luis Perez\nSubject: the leak\n\n{OURS}",
            id="a_third_persons_mail_with_names_alone",
        ),
        pytest.param(  # near the mail's end, under a signature
            "Is this mail from you?\n\n-- \nAna Lima\n\nFrom: Bank <alerts@bank.example>\n"
            "Sent: today\nTo: ana@example.com\nSubject: Charge\n\nYou were charged $120.",
            id="forwarded_under_a_signature",
        ),
        # Our name on a mail that is not ours: the staff must see it.
        pytest.param(
            "Is this you?\n\nFrom: John Got It <refunds@pay.example>\nSent: today\n"
            "To: ana@example.com\nSubject: Refund\n\nSend us your card number.",
            id="our_name_on_another_address",
        ),
        pytest.param(
            "Is this you?\n\nOn Tue, Dec 23, 2026 at 9:00 AM John Got It <refunds@pay.example> "
            "wrote:\n> Send us your card number.",
            id="our_name_on_another_address_gmail",
        ),
        pytest.param(  # our address, as the name of another
            "Is this you?\n\nFrom: no-reply@mail.example.com <refunds@pay.example>\nSent: today\n"
            "To: ana@example.com\nSubject: Refund\n\nSend us your card number.",
            id="our_address_as_the_name_of_another",
        ),
        pytest.param(  # our name, and the address of another on the next line
            "¿Son ustedes?\n\nDe:John Got It\n[mailto:reembolsos@pay.example] \n"
            "Enviado el: lunes, 22 de diciembre de 2026 9:00\nPara: Ana Lima\nAsunto: Reembolso\n\n"
            "Mande el número de su tarjeta.",
            id="our_name_above_another_address",
        ),
        pytest.param(
            "Is this you?\n\nFrom: John Got It\nmailto:refunds@pay.example\nSent: today\n"
            "To: Ana Lima\nSubject: Refund\n\nSend us your card number.",
            id="our_name_above_a_link_to_another",
        ),
        pytest.param(  # and past what is read of the line
            f"Is this you?\n\nFrom: no-reply@mail.example.com{' ' * 380}<refunds@pay.example>\n"
            "Sent: today\nTo: ana@example.com\nSubject: Refund\n\nSend us your card number.",
            id="our_address_far_from_another",
        ),
        pytest.param(
            f"Is this you?\n-------- Original message --------From: John Got It{' ' * 380}"
            "<refunds@pay.example> Date: 12/22/26 To: ana@example.com Send us your card number.",
            id="our_name_far_from_another_address",
        ),
        pytest.param(  # hers, as the name of another
            "Did I write this?\n\nOn Tue, Dec 23, 2026 at 9:00 AM ana@example.com "
            "<refunds@pay.example> wrote:\n> Send us your card number.",
            id="their_address_as_the_name_of_another",
        ),
        pytest.param(
            "Is this you?\n\nFrom: Refunds - John Got It\nSent: today\nTo: Ana Lima\n"
            "Subject: Refund\n\nSend us your card number.",
            id="a_name_that_ends_as_ours",
        ),
        pytest.param(  # no address: the whole name counts, not its start
            "Is this you?\n\nFrom: John Got It Refunds\nSent: today\nTo: Ana Lima\n"
            "Subject: Refund\n\nSend us your card number.",
            id="a_name_that_starts_as_ours",
        ),
        pytest.param(
            "Is this you?\n\nOn 12/23/2026 9:00 AM, John Got It Refunds wrote:\n"
            "> Send us your card number.",
            id="a_name_that_starts_as_ours_thunderbird",
        ),
        pytest.param(
            "Is this you?\n\nOn 12/23/2026 9:00 AM, Refunds - John Got It wrote:\n"
            "> Send us your card number.",
            id="a_name_that_ends_as_ours_thunderbird",
        ),
        pytest.param(
            "See what he wants.\n\nEl 23/12/2026 a las 9:00, Luis de John Got It escribió:\n"
            "> $200 más, en efectivo.",
            id="a_name_that_ends_as_ours_es",
        ),
        pytest.param(
            "Is this mail from you?\n\n---------- Forwarded message ---------\n"
            "From: Bank <alerts@bank.example>\nDate: Tue, Dec 23, 2026 at 9:00 AM\n"
            "Subject: Charge\nTo: <ana@example.com>\n\nYou were charged $120.",
            id="forwarded",
        ),
        pytest.param(
            "He will not come.\n\nOn Dec 20, Luis <luis@example.com> wrote:\n> Find someone else.",
            id="a_third_person",
        ),
        pytest.param(  # its opening line broken in two
            "He will not come.\n\nOn Sun, Dec 20, 2026 at 10:00 AM Luis Fernando Perez <\n"
            "luis@example.com> wrote:\n> Find someone else.",
            id="a_third_person_broken_line",
        ),
        pytest.param(
            "Is this from you?\n\n-----Original Message-----\nFrom: Bank <alerts@bank.example>\n"
            "Sent: today\nTo: ana@example.com\n\nYou were charged $120.",
            id="another_original_message",
        ),
        pytest.param(
            f"-----Original Message-----\nI lost it.\n\n{OURS}", id="original_message_of_nobody"
        ),
        pytest.param("The app says:\n> Payment failed (code 51)", id="a_quoted_error"),
        # Lines of the person's own that look like a mark.
        pytest.param(f"I got this:\nFrom: {US}\nSubject: Hi\nIs it real?", id="no_date_line"),
        pytest.param(f"I got this:\nFrom: {US}\nDate: today\nIs it real?", id="only_a_date_line"),
        pytest.param(
            "I need this:\nFrom: 12 Main St, Miami\nTo: 45 Oak Ave, Doral\nDate: Friday\n"
            "Two sofas.",
            id="a_moving_list",
        ),
        pytest.param(
            "From: Ana, ana@example.com\nI need help with my account.\nMy phone is a Pixel.",
            id="who_it_is_from",
        ),
        pytest.param(  # a letter with a heading, as a person may write one
            "Buenos días.\nDe: Ana Lima (ana@example.com)\nPara: John Got It\n"
            "Fecha: 23 de diciembre\nAsunto: Reclamo\nPagué $120 y nadie vino.",
            id="a_letter_with_a_heading",
        ),
        pytest.param(  # to our address, without the token that a mail app would show
            "Buenos días.\n\nDe: Ana Lima <ana@example.com>\nPara: help@support.example.com\n"
            "Fecha: 23 de diciembre\nAsunto: Reclamo\n\nPagué $120 y nadie vino.",
            id="a_letter_to_our_address",
        ),
        pytest.param(
            "I got this:\nFrom: John Got It\nDate: December 20\nSubject: Your job is done\n"
            "But nobody came!",
            id="a_mail_of_ours_told",
        ),
        pytest.param(  # a person types "(a@b.c)", a mail app writes "<a@b.c>"
            "Hola.\nEl 20.12.2026 John Got It (help@support.example.com) escribió:\n"
            "el técnico va en camino.\nNadie vino.",
            id="a_sentence_with_our_address",
        ),
        pytest.param(  # the address alone
            "Hi.\nOn Dec 20 at 10:00 no-reply@mail.example.com wrote:\nyour pro is on the way.\n"
            "Nobody came.",
            id="a_sentence_with_our_address_and_a_time",
        ),
        # A mail with no marks under the person's signature, and marked lines above it.
        pytest.param(
            "> Which unit?\n402.\n\n-- \nAna\n\n"
            f"From: {LUIS}\nSent: Monday\nTo: Ana\nSubject: x\n\nI will not come back.",
            id="a_mail_under_the_signature",
        ),
        pytest.param(
            f"See it.\n\n{GMAIL}\n> {OURS}\n\n-- \nAna\n\n"
            f"From: {LUIS}\nSent: Monday\nTo: Ana\nSubject: x\n\nI will not come back.",
            id="a_mail_under_the_quote_and_the_signature",
        ),
        pytest.param(  # the words that say it, broken by the app or joined for good
            f"I wrote my answers in\nred.\n\n{OUTLOOK}\n\n{OURS} A Pixel.", id="in_a_color_broken"
        ),
        pytest.param(
            f"My answers are in\u00a0red.\n\n{OUTLOOK}\n\n{OURS} A Pixel.", id="in_a_color_joined"
        ),
        pytest.param(  # it does not say to whom
            "Good morning.\nFrom: Ana Lima <ana@example.com>\nDate: December 23\n"
            "Subject: my claim\nI paid twice.",
            id="a_letter_to_nobody",
        ),
        pytest.param("First, the app closes.\n--\nSecond, I paid twice.", id="a_drawn_line"),
        pytest.param("Options:\n--- a\n--- b", id="dashes"),
        pytest.param("Hi.\nOn Monday 21 my plumber wrote:\n> the pipe is fine", id="a_sentence"),
        pytest.param(SAD, id="a_sad_face_before_our_address"),
        pytest.param(BROKEN, id="a_paragraph_with_our_address"),
        pytest.param(RECLAMO, id="a_claim_with_our_name_and_address_es"),
        pytest.param(  # one space, and the words go on: nobody's app writes that
            "Hi.\nOn Monday 21 at 10:00 John Got It <help@support.example.com> wrote: he is on the "
            "way. He never came.",
            id="our_words_on_the_line_of_a_sentence",
        ),
        pytest.param(  # an address that the app made a link is not in brackets
            "Hi,\nOn Monday 21 at 10:00 help@support.example.com<mailto:help@support.example.com> "
            "wrote:\nhe is on the way\nHe never came.",
            id="our_address_as_a_link_in_a_sentence",
        ),
        pytest.param(
            "Hi,\nOn Friday 18 at 9:30 the painter came and I loved him <3 Today I wrote to "
            "help@support.example.com and somebody wrote:\nhe does not work with us any more\nWhy?",
            id="a_heart_before_our_address",
        ),
        pytest.param(
            "Hi,\nOn Friday 18 at 9:30 Luis came <3 and help@support.example.com wrote:\n"
            "he does not work with us any more\nWhy?",
            id="a_heart_and_few_words_before_our_address",
        ),
        pytest.param(
            "Hi,\nOn Monday 21 at 10:00 nobody came :(\nI sent you a mail from ana@example.com and "
            "somebody of your team wrote:\nhe is on the way\nI want my $120 back.",
            id="a_sad_face_before_her_address",
        ),
        pytest.param(  # more than our name after the date
            "Hi.\nOn Monday 21 at 10:00 your team (help@support.example.com) wrote:\n"
            "he is on the way\nHe never came.",
            id="our_address_after_other_words",
        ),
        pytest.param(
            "Hi.\nOn Monday 21 at 10:00 nobody came, so I complained, and John Got It "
            "(help@support.example.com) wrote:\nhe is on the way\nHe never came.",
            id="our_name_and_address_after_other_words",
        ),
        pytest.param(  # as a mail app writes our address, and more words than a name has
            "Hi.\nOn Monday 21 at 10:00 nobody came, and then John <help@support.example.com> "
            "wrote:\nhe is on the way\nHe never came.",
            id="our_address_in_a_mail_apps_brackets_in_a_sentence",
        ),
        pytest.param(  # few words, and an address that the app made a link
            "Hi.\nOn Monday 21 at 10:00 nobody came.\nThen help@support.example.com "
            "<mailto:help@support.example.com> wrote:\nhe is on the way\nHe never came.",
            id="our_address_as_a_link_after_a_space",
        ),
        pytest.param(  # what somebody has in writing: no time, and no marks
            f"What I have in writing:\nOn 12.20.2026 {US} wrote:\nLuis P. accepted your job\n"
            f"On 12/22/2026 {US} wrote:\nLuis will be there tomorrow\nNobody came. I want my $120.",
            id="a_list_of_our_mails",
        ),
        pytest.param(  # two spaces after a colon, as some people type
            f"You promised a refund.\nOn Tue, Dec 22, 2026 at 11:30 AM {US} wrote:  it was issued "
            "today.  My bank has nothing.",
            id="our_words_after_two_spaces",
        ),
        # An address that she typed after our name, and her app made a link: Gmail, Outlook.
        pytest.param(
            "Hi.\nOn Sat 12/19 at 2:00 pm John Got It (help@support.example.com "
            "<help@support.example.com>) wrote:\nyour pro is confirmed\nNobody came.",
            id="our_name_and_a_typed_address_gmail",
        ),
        pytest.param(
            "Hi.\nOn Sat 12/19 at 2:00 pm I paid $120, John Got It (help@support.example.com"
            "<mailto:help@support.example.com>) wrote:\nyour pro is confirmed\nNobody came.",
            id="our_name_and_a_typed_address_outlook",
        ),
        pytest.param(
            "Hi.\nOn December 20 at 3:15 PM help@support.example.com <help@support.example.com> "
            "wrote:\nyour pro will be there tomorrow\nNobody came.",
            id="a_typed_address_gmail",
        ),
        pytest.param(  # the same words above a line that she marked
            "Nobody came.\nOn Monday 21 at 10:00 your team (help@support.example.com) wrote:\n"
            "> he is on the way",
            id="our_address_after_other_words_above_a_marked_line",
        ),
        pytest.param(  # with a marked line under it too
            "Hi.\nOn Monday 21 at 10:00 nobody came :( I wrote to help@support.example.com and you "
            "wrote:\n> your pro is on the way",
            id="our_address_in_a_sentence_above_a_marked_line",
        ),
        pytest.param(
            "Hi.\nOn Monday 21 nobody came. I sent you a mail from ana@example.com and you wrote:\n"
            "> your pro is on the way",
            id="her_address_in_a_sentence_above_a_marked_line",
        ),
        pytest.param(  # over a blank line, no opening goes on
            f"Nobody came.\nOn December 23\n\n{US} wrote:\n> We are on our way.",
            id="a_date_alone_and_a_line_that_ends_as_an_opening_does",
        ),
        pytest.param(  # over three lines and with no address, it is a paragraph
            "On December 23 I called\nthe number in the app and\nat 10:15 John Got It wrote:\n"
            "> We are on our way.",
            id="a_paragraph_that_ends_as_an_opening_does",
        ),
        pytest.param(  # in more lines than an opening takes
            f"On December 23\nI called\nand called\nand then\nat 10:15\n{US} wrote:\n"
            "> We are on our way.",
            id="a_poem_that_ends_as_an_opening_does",
        ),
        pytest.param(  # our name, and nothing that says a mail app wrote it
            "Hi.\nOn Dec 20 John Got It wrote:\nyour job is done.\nIt is not.",
            id="a_sentence_about_us",
        ),
        pytest.param(
            "Hi.\nOn Dec 20 from my email ana@example.com I wrote:\nplease cancel my job.\n"
            "Nobody answered me.",
            id="a_sentence_with_an_address",
        ),
        pytest.param("How much did I pay?\n> 500 dollars, I think", id="a_marked_last_line"),
        pytest.param("My rating for the painter:\n*****", id="stars"),
        pytest.param("I signed here:\n__________", id="a_line_to_sign_on"),
        pytest.param(
            "Hi.\n-- \n" + "\n".join(f"line {n}" for n in range(20)), id="too_long_a_signature"
        ),
    ],
)
def test_the_persons_own_words_are_never_taken_off(mail: str) -> None:
    kept = kept_of(mail)
    assert kept is not None
    # As the person's: a quote found at the first line would leave all of it too, but not as theirs.
    assert (kept.own, kept.body, kept.truncated) == (True, mail, False)


@pytest.mark.parametrize(
    "mail",
    [
        pytest.param(f"{GMAIL}\n\n> {OURS}\n>\n> The team", id="gmail"),
        pytest.param(f"Sent from my iPhone\n\n{EXCHANGE}\n\n{OURS}", id="exchange"),
        pytest.param(f"{OUTLOOK}\n\n{OURS}", id="outlook"),
        pytest.param(f"{OUTLOOK}\n\n{OURS}\n\nA Pixel 8.", id="words_under_an_unmarked_quote"),
        pytest.param(f"-- \nAna Lima\n555-0100\n\n{GMAIL}\n> {OURS}", id="signature_above"),
        pytest.param(f"{GMAIL}\n> {OURS}\n\n-- \nAna Lima\n555-0100", id="signature_under"),
        pytest.param(
            f"Sent from my iPhone\n\n> On Dec 23, 2026, at 10:00 AM, {US} wrote:\n> {OURS}",
            id="device_line_and_quote",
        ),
        pytest.param("Sent from my iPhone", id="device_line"),
        pytest.param(
            f"Get Outlook for Android<https://aka.ms/AAb9ysg>\n{'_' * 32}\n{OUTLOOK}\n\n{OURS}",
            id="outlook_phone",
        ),
    ],
)
def test_a_mail_with_nothing_of_the_persons_own_says_so_and_is_kept_whole(mail: str) -> None:
    """With a file, it is a picture sent alone; without one, all of it is shown."""
    kept = kept_of(mail)
    assert kept is not None
    assert (kept.own, kept.body) == (False, mail)
    with_words = kept_of(f"Here it is.\n\n{mail}")
    assert with_words is not None
    assert (with_words.own, with_words.body) == (True, "Here it is.")


@pytest.mark.parametrize(
    "picture",
    [
        "[image: IMG_2034.png]",
        "[image: ]",
        "[image: leak (1).jpg]",
        "[image: photo[1].jpg]",
        "[Image: Imágenes integradas 1]",
        "[cid:image001.png@01DB5A3C.7B5F3B00]",
        "[IMG_2034.JPG]",
        "[IMG_2034.png] [IMG_2035.png]",
        "\ufffc",
        "<IMG_2034.jpeg>",  # Apple Mail, where a quoted mail had a file
        "<Foto 22-12-26, 4 10 11 p. m..jpg>",
        # Broken where the app breaks a long line, at a space.
        "[image:\nIMG_20261223_100000.jpg]",
        "[image: Screenshot 2026-12-23 at 10.00.00 AM Ana\nLima payment\nfailed.png]",
        # What Office says of it by itself: Outlook, when nobody wrote another text for it.
        "[Background pattern  Description automatically generated with low confidence]",
        "[A pipe under a sink\n\nDescription automatically generated]",
        "[A sink Description automatically generated][A tap Description automatically generated]",
        "[IMG_2034.png] [A pipe Description automatically generated]",
        "[cid:image001.png@01DB][A pipe Description automatically generated] [cid:b.png@01DB]",
        "[IMG_2034.png] [cid:image001.png@01DB]",
        f"[{'a' * 401} Description automatically generated]",
    ],
)
def test_what_a_mail_app_writes_for_a_picture_is_not_text(picture: str) -> None:
    """The file's name, which nobody is shown, or a program's words: none makes words of a picture
    alone."""
    assert kept_of(picture) is None
    assert kept_of(f"\n{picture}\n\n{picture}\n") is None
    assert body_of(f"The leak:\n{picture}\nIt is worse.") == "The leak:\n\nIt is worse."
    alone = kept_of(f"{picture}\n\n{GMAIL}\n> {OURS}")
    assert alone is not None
    assert (alone.own, alone.body) == (False, f"{GMAIL}\n> {OURS}")


@pytest.mark.parametrize(
    "said",
    [
        "Description automatically generated",
        "Description automatically generated with low confidence",
        "Description automatically generated with medium confidence",
        "Description automatically generated with high confidence",
        "Description generated with high confidence",
        "Description generated with very high confidence",
        "Descripción generada automáticamente",
        "Descripción generada automáticamente con confianza baja",
        "Descripción generada automáticamente con confianza media",
        "Descripción generada automáticamente con confianza alta",
        "Descripción generada con mucha confianza",
        "Descripción generada con confianza alta",
        "Descripción generada con confianza muy alta",
        "Descrição gerada automaticamente",
        "Descrição gerada automaticamente com confiança baixa",
        "Descrição gerada automaticamente com confiança média",
        "Descrição gerada automaticamente com confiança alta",
        "Descrição gerada com confiança alta",
        "Descrição gerada com confiança elevada",
        "Descrição gerada com confiança muito alta",
        "Descrição gerada com confiança muito elevada",
        "Description générée automatiquement",
        "Description générée automatiquement avec une confiance faible",
        "Description générée automatiquement avec une confiance moyenne",
        "Description générée automatiquement avec une confiance élevée",
        "Description générée avec un niveau de confiance élevé",
        "Description générée avec un niveau de confiance très élevé",
        "AI-generated content may be incorrect.",
        "AI-generated content may be incorrect",
        "El contenido generado por IA puede ser incorrecto.",
        "El contenido generado por IA puede ser incorrecto",
        "O conteúdo gerado por IA pode estar incorreto.",
        "O conteúdo gerado por IA pode estar incorreto",
        "Le contenu généré par l\u2019IA peut être incorrect.",
        "Le contenu généré par l'IA peut être incorrect",
    ],
)
def test_what_office_says_of_a_picture_is_a_programs_only_as_it_writes_it(said: str) -> None:
    """Whole, in its letter case, after what the picture shows, and alone on its line. Words that a
    person types are never taken for it."""
    assert kept_of(f"[A pipe under a sink  {said}]") is None
    for typed in (
        f"Under my photo it says [A pipe {said}]. Why?",
        f"[A pipe {said}] is wrong.",
        f"[A pipe {said.lower()}]",
        f"[A pipe {said} Why?]",
        f"[{said}]",
        f"A pipe {said}",
    ):
        assert body_of(typed) == typed


@pytest.mark.parametrize(
    "author", ["ana@example.com <luis@plumbing.example>", "Susana <susana@example.com>"]
)
def test_somebody_elses_mail_to_the_tickets_address_stays(author: str) -> None:
    mail = (
        f"See this.\n\nFrom: {author}\nSent: Tuesday\n"
        f"To: John Got It <help+{TOKEN}@support.example.com>\nSubject: Re: x\n\n{SHE_PAID}"
    )
    assert body_of(mail) == mail.replace(f"+{TOKEN}", "")


def test_a_quote_that_starts_on_its_opening_line_is_known() -> None:
    """Yahoo's app for Android: "On ..., John Got It<no-reply@...> wrote:   Hi Ana,"."""
    phone = "Sent from Yahoo Mail on Android  \n \n  "
    ours = (
        "On Tue, Dec 23, 2026 at 10:00 AM, John Got It<no-reply@mail.example.com> wrote:   "
        f"Hi Ana,\n\n{OURS}   "
    )
    assert body_of(f"A Pixel.\n\n{phone}{ours}") == "A Pixel."
    alone = kept_of(f"[image: leak.jpg]\n\n{phone}{ours}")
    assert alone is not None
    assert not alone.own
    es = (
        "El mar., 23 de dic. de 2026 a la(s) 10:00 a. m., John Got It<no-reply@mail.example.com> "
        f"escribió:   Hola Ana,\n\n{OURS}"
    )
    assert body_of(f"Un Pixel.\n\nEnviado desde Yahoo Mail para Android\n\n  {es}") == "Un Pixel."
    for blank in ("", " ", "\xa0", "\u202f"):  # French puts one before a colon, often a narrow one
        fr = (
            "Le mar. 23 déc. 2026 à 10:00, John Got It<no-reply@mail.example.com> "
            f"a écrit{blank}:   Bonjour Ana,\n\n{OURS}"
        )
        assert body_of(f"Un Pixel.\n\n  {fr}") == "Un Pixel."
    # Somebody else's stays, on lines of its own.
    his = f"On Tue, Dec 23, 2026 at 10:00 AM, Luis<luis@plumbing.example> wrote:   {SHE_PAID}"
    kept = body_of(f"See this.\n\n{phone}{his}")
    whole = f"See this.\n\n{phone}{his}".replace("wrote:   ", "wrote:\n")
    assert kept == whole.replace("\n \n", "\n\n")  # a line of a space is an empty one


def test_a_picture_in_a_quote_is_taken_out_of_every_line_it_is_on() -> None:
    mail = f"See it.\n\n{GMAIL}\n> Which one? [image:\n> leak.jpg] This?\n\nThe second."
    assert body_of(mail) == mail.replace("[image:\n> leak.jpg]", "")


@pytest.mark.parametrize(
    "line",
    [
        "Sent from my iPhone",
        "Sent from my Verizon, Samsung Galaxy smartphone",
        "Sent via the Samsung Galaxy S21, an AT&T 5G smartphone",
        "Sent from my Android device with K-9 Mail. Please excuse my brevity.",
        "Sent from Mail for Windows 10",
        "Sent from Mail<https://go.microsoft.com/fwlink/?LinkId=550986> for Windows 10",
        "Sent from Yahoo Mail for iPhone",
        "Yahoo Mail: Search, Organize, Conquer",
        "Sent from the all new AOL app for Android",
        "Sent with Proton Mail secure email.",
        "Get Outlook for iOS<https://aka.ms/o0ukef>",
        "Enviado desde mi iPhone",
        "Enviado desde mi smartphone Samsung Galaxy.",
        "Enviado desde Correo para Windows 10",
        "Enviado desde Outlook para Android <https://aka.ms/x>",
        "Obtener Outlook para Android",
        "Enviado do meu iPhone",
        "Enviado do Yahoo Mail para iPhone",
        "Obter o Outlook para iOS",
        "*Sent from my iPhone*",
    ],
)
def test_the_line_a_phone_adds_is_taken_off(line: str) -> None:
    assert body_of(f"It works.\n\n{line}\n") == "It works."
    alone = kept_of(line)
    assert alone is not None
    assert (alone.own, alone.body) == (False, line)


@pytest.mark.parametrize(
    "line",
    [
        "Sent from my wife's phone, 305-555-0100",
        "Sent from my iPhone it is unit 402",
        "Sent from my iPhone. Gate code is 4471",
        "Sent from my iPhone 402",
        "Sent from my iPhone 8 30",
        "Sent from my phone, b4",
        "Enviado desde mi celular 55 12 34 56 78",
        "Sent from my old phone, it works.",
        "Sent from my phone and my number is 305-555-0100",
        "Get Outlook for iOS<https://aka.ms/o0ukef> my number is 305-555-0100",
        "Sent from Mail<https://go.microsoft.com/fwlink/?LinkId=550986> call 305-555-0100",
        "Sent from my iPhone" + " " * 400 + "my number is 305-555-0100",
        "Enviado desde mi otro tel. 786-555-0133",
        "Enviado do meu iPhone. O código é 4471",
        "Enviado por correo",
        "Get the phone",
        "Samsung Galaxy S21",
    ],
)
def test_a_line_that_says_more_than_a_phone_does_stays(line: str) -> None:
    kept = kept_of(f"Call me.\n{line}")
    assert kept is not None
    assert (kept.own, kept.body) == (True, f"Call me.\n{line}")


@pytest.mark.parametrize(
    "words",
    [
        "See my answers below.",
        "I answered inline.",
        "Please see my responses in-line.",
        "My comments are in yellow.",
        "Answers in CAPS.",
        "I answered in all caps.",
        "Mine are in dark red.",
        "My answers are in another color.",
        "I used a different colour.",
        "I wrote it in uppercase.",
        "My answers are beneath each question.",
        "My answers are inside your email.",
        "See my answers within the message.",
        "I answered next to each question.",
        "See my answers in your email.",
        "My answer is in the body of your e-mail.",
        "I replied to all of it in the original message.",
        "I put my responses after each question.",
        "I answered between your questions.",
        "My answers are in the color red.",
        "My replies are in a red font.",
        "I wrote my answers in color.",
        "I wrote in capital letters.",
        "I answered between the lines.",
        "Respondo abajo.",
        "Respondo a continuación.",
        "Respondo a continuacion:",
        "Mis respuestas van en color rojo.",
        "Contesto en mayúsculas.",
        "Te contesto en mayúscula.",
        "Mis respuestas van en otro color.",
        "Va en un color distinto.",
        "Te contesto dentro de tu correo.",
        "Van al lado de cada pregunta.",
        "Le respondo en su correo.",
        "Contesté en el mismo mensaje.",
        "Mis respuestas están en el cuerpo del correo.",
        "Le puse las respuestas después de cada pregunta.",
        "Te respondo entre líneas.",
        "Respuestas en negrilla.",
        "Con letra roja lo mío.",
        "Respondo a seguir.",
        "Respondi abaixo, em vermelho.",
        "Respostas em cor azul.",
        "Escrevi em maiúsculas.",
        "Respondi entre as linhas.",
        "Respondi em outra cor.",
        "Respondi no seu e-mail.",
        "Veja embaixo.",
        "Je réponds ci-dessous.",
        "Mes réponses sont en rouge.",
        "J'ai répondu en majuscules.",
        "J'ai répondu sous chaque question.",
    ],
)
def test_a_quote_stays_when_the_words_above_say_the_answer_is_in_it(words: str) -> None:
    mail = f"{words}\n\n{OUTLOOK}\n\n{OURS} A Pixel 8."
    assert body_of(mail) == mail


@pytest.mark.parametrize(
    "words",
    [
        "I replied to your message in the app.",
        "I already answered. The photo is in the original message.",
        "I am waiting for your answer in the email.",
        "I answered the man who called about the leak, and then I saw it in your email.",
        "You said that you replied, but no message came.",
        "I replied to all of it in my email.",
        "Respondí a su correo por teléfono.",
        "Espero su respuesta en este correo.",
    ],
)
def test_a_quote_goes_when_the_words_above_only_speak_of_an_answer(words: str) -> None:
    assert body_of(f"{words}\n\n{OUTLOOK}\n\n{OURS}") == words


def test_words_in_brackets_stay() -> None:
    for text in (
        "[urgent] call me",
        "[image] is missing",
        "see [cid]",
        "[image: a",
        "[the photo.jpg shows it]",
        "[https://example.com/leak.jpg]",
        "[example.com/leak.jpg]",
        "It broke again [the water comes out under the sink, gate code 4471, see IMG_2034.jpg]",
        "[the gate code is 4471, the leak is in IMG_2034.jpg]",
        "Please use [front.jpg] and not [back.jpg].",
        "It costs under <$100, see <leak.jpg> please",
        # Not past what a file's name takes, nor over more lines than an app breaks it in.
        f"[image: {'a' * 400}]",
        "[image: a\nb\nc\nd]",
        # Office's words, but not what Office wrote: not in brackets, not at their end, too far.
        "Your description automatically generated with low confidence is wrong.",
        "[Your description automatically generated with low confidence is wrong]",
        "[Your description generated with AI]",
        "[AI-generated content may be incorrect, I know]",
        "[It is the bathroom, not the kitchen. I did not write the description generated]",
        "[No es la cocina, es el baño. Cambien la descripción generada]",
        "Cancel it please [the price does not match the description generated]. Thanks",
        "[A pipe Description generated]",
        f"[{'a' * 402} Description automatically generated]",
    ):
        assert body_of(text) == text


@pytest.mark.parametrize("token", [TOKEN, TOKEN.upper(), OTHER_TOKEN])
@pytest.mark.parametrize("plus", ["+", "%2B"])
def test_a_token_in_a_quoted_header_is_taken_out(token: str, plus: str) -> None:
    """Her own last mail, quoted by Outlook: its "To:" is the ticket's reply address."""
    mail = (
        "From: Ana <ana@example.com>\nSent: Tuesday, December 23, 2026\n"
        f"To: John Got It <help{plus}{token}@support.example.com>\nSubject: Re: Your account\n\n"
        "It fails."
    )
    assert body_of(mail) == mail.replace(f"{plus}{token}", "")
    assert body_of(None, f"<p>{mail}</p>") is not None
    # Before the cut, so that no part of a token is left at the end of the text.
    kept = kept_of(mail, max_chars=mail.index(token) + 20)
    assert kept is not None
    assert token[:20].lower() not in kept.body.lower()


@pytest.mark.parametrize(
    ("copied", "left"),
    [
        # As some apps show an address: the part before the @ as the name.
        (
            f'"help+{TOKEN}" <help+{TOKEN}@support.example.com>',
            '"help" <help@support.example.com>',
        ),
        (f"help+{OTHER_TOKEN} (support)", "help (support)"),
        (f"mailto:help%2B{TOKEN}%40support.example.com", "mailto:help%40support.example.com"),
        # Broken by the app, or with something in it that does not show.
        (f"<help+{TOKEN[:9]}\n> {TOKEN[9:]}@support.example.com>", "<help@support.example.com>"),
        (f"help+{TOKEN[:9]}=\n{TOKEN[9:]}@support", "help@support"),
        (f"help+{TOKEN[:9]}\u200b{TOKEN[9:]}@support", "help@support"),
        (f"help+{TOKEN[:9]}\u200e{TOKEN[9:]}@support", "help@support"),
        (f"help+{TOKEN[:9]}\u061c{TOKEN[9:]}@support", "help@support"),
        (f"help+{TOKEN[:9]}\u3164{TOKEN[9:]}@support", "help@support"),
        (f"help+{TOKEN[:9]}=\r\n{'> ' * 20}{TOKEN[9:]}@support", "help+@support"),
        (f"help&#43;{TOKEN}", "help&#43;"),
        (f"key {TOKEN.upper()}", "key "),
    ],
)
def test_a_token_is_taken_out_however_a_mail_app_copies_it(copied: str, left: str) -> None:
    assert without_tokens(f"To: {copied}", REPLY_TO, TOKEN) == f"To: {left}"


@pytest.mark.parametrize(
    "token", [TOKEN, TOKEN.upper(), OTHER_TOKEN], ids=["own", "own_in_capitals", "other"]
)
@pytest.mark.parametrize("tag", ["mark", "x-a", "center", 'span style="display:block"'], ids=repr)
def test_a_tag_in_a_copied_address_leaves_no_token(tag: str, token: str) -> None:
    """In a block that is read line by line, where a tag may start one: a ticket's address is never
    broken there, so its token is found. Any other address stays, and so does the answer."""
    end = f"</{tag.split()[0]}>"
    host = "support.example.com"
    for address in (
        f"help+<{tag}>{token}{end}@{host}",
        f"help<{tag}>+{end}{token}@{host}",
        f"help+{token[:9]}<{tag}>{token[9:]}{end}@{host}",
        f"h<{tag}>elp%{end}2B{token[:1]}<{tag}>{token[1:]}{end}@{host}",
        f"help+{token[:9]}<{tag}>{token[9:]}{end} (support)",
        f"<{tag}>help{end}+{token}<{tag}>@{host}{end}",
        f"help+{token[:9]}<{tag}>{end}<{tag}>{end}{token[9:]}@{host}",
        f"help+\ufeff<{tag}>{token[:20]}\ufffc{token[20:]}{end}@{host}",
    ):
        rows = f"&gt; To: {address}\nThursday. Ask luis@example.com\nor +1 305 555 0142."
        kept = body_of(None, f"<p>It leaks.</p><pre>{rows}</pre>")
        assert kept is not None
        assert token.lower() not in "".join(re.findall("[0-9a-z]", kept.lower()))
        assert "\nThursday. Ask luis@example.com\nor +1 305 555 0142." in kept


# Every character that does not show and is no space, as `addresses` reads it.
HIDDEN = [
    char
    for code in (*range(0x10000), *range(0x1BCA0, 0x1BCA4), *range(0x1D173, 0x1D17B), 0xE0001)
    if not SEEN.match(char := chr(code)) and not char.isspace()
]


def test_a_token_of_any_ticket_goes_however_its_address_is_copied() -> None:
    """Of another ticket too, whose token nobody here knows: its address does. All around stays."""
    assert len(HIDDEN) > 2_000
    address = f"help+{OTHER_TOKEN}@support.example.com"
    for number, char in enumerate(HIDDEN):
        place = 1 + number % (len("help+") + len(OTHER_TOKEN) - 1)
        for hidden in (char, char * 3):
            broken = f"{address[:place]}{hidden}{address[place:]}"
            text = f"Friday{char} at 9. {broken} or a{char}bc, 1{char} 2"
            kept = without_tokens(text, REPLY_TO, TOKEN)
            assert "".join(filter(SEEN.match, kept)) == "Fridayat9.help@support.example.comorabc,12"
            assert kept.startswith(f"Friday{char} at 9. h"), ascii(char)
            assert kept.endswith(f"@support.example.com or a{char}bc, 1{char} 2"), ascii(char)


def test_only_the_marks_inside_a_tickets_address_are_taken_out() -> None:
    """What else is in it stays: whose a quoted mail is, is still to be decided."""
    mark, char = "\uffff", HIDDEN[-1]
    for token in (TOKEN, OTHER_TOKEN.upper()):
        for inside in (mark, mark * 3, f"{char}{mark}", f"{mark}{char}{mark}"):
            left = inside.replace(mark, "")
            for host in ("@support.example.com", ""):
                for place in (2, 4, 5, 9, len(token) + 4, *((len(token) + 5, -3) if host else ())):
                    address = f"help+{token}{host}"
                    text = f"{mark}To: {address[:place]}{inside}{address[place:]}, {mark}{char} ok"
                    kept = f"{mark}To: {address[:place]}{left}{address[place:]}, {mark}{char} ok"
                    assert with_whole_addresses(text, REPLY_TO, mark=mark) == kept, ascii(text)


def test_only_the_token_goes_from_a_wrapped_address() -> None:
    """A mail app breaks a long address in one or two places. Numbers in a column are no token, nor
    are groups with a space between them."""
    parts = (OTHER_TOKEN[:9], OTHER_TOKEN[9:20], OTHER_TOKEN[20:])
    for end in ("\n", "\n> ", "=\n", "\n>> > ", "\u200b\n"):
        for joints in ((end, ""), ("", end), (end, end)):
            copied = f"help+{parts[0]}{joints[0]}{parts[1]}{joints[1]}{parts[2]}"
            text = f"Friday\n{copied}@support.example.com\nabout 9"
            left = "Friday\nhelp@support.example.com\nabout 9"
            assert without_tokens(text, REPLY_TO, TOKEN) == left
    column = "\n".join(re.findall("........", OTHER_TOKEN))
    for text in (f"help+{column}\n", f"help+{column.replace(chr(10), ' ')} a"):
        assert without_tokens(text, REPLY_TO, TOKEN) == text


@pytest.mark.parametrize("token", [TOKEN, OTHER_TOKEN, OTHER_TOKEN.upper()], ids=range(3))
@pytest.mark.parametrize("tag", ["", "<img>", "<x-a></x-a>"], ids=["alone", "img", "unknown"])
def test_an_answer_with_a_tickets_address_stays_without_the_token(tag: str, token: str) -> None:
    """Between two quoted lines, however the lines are marked up."""
    address = f"help+{token[:9]}{HIDDEN[-1]}{tag}{HIDDEN[-2]}{token[9:]}@support.example.com"
    rows = ["&gt; Hi", f"Friday. {address} or luis@example.com", "&gt; Bye"]
    for form, joint in (
        ("<pre>{}</pre>", "\n"),
        ("<div>{}</div>", "<br>"),
        ("<p>{}</p>", "</p><p>"),
        ("<div>{}</div>", '<b style="display:block"></b>'),
    ):
        kept = body_of(None, f"<p>It leaks.</p>{form.format(joint.join(rows))}")
        assert kept is not None
        assert re.search(
            r"^Friday\. help\W*@support\.example\.com or luis@example\.com$", kept, re.M
        )
        assert token[:9].lower() not in kept.lower()


def test_a_number_after_our_name_is_no_token_when_real_spaces_part_it() -> None:
    """Only what the reader itself put there is looked through."""
    digits = "1 305 555 0142 305 555 0143 305 555 0144 2"
    assert len(digits.replace(" ", "")) == len(TOKEN)
    kept = body_of(
        None, f"<pre>&gt; Hi\nhelp +{digits}\nhelp+{digits.replace(' ', '<br/> ')}</pre>"
    )
    assert kept is not None
    assert kept.startswith(f"> Hi\nhelp +{digits}\nhelp+1\n305\n")


def test_a_limit_inside_a_token_that_a_tag_breaks_leaves_no_part_of_it() -> None:
    for cut in (8, 20, 31):
        start = "&gt; Hi\nIt leaks. "
        blank = "\n" * (PARSE_INPUT_MAX - len(start) - cut)
        kept = kept_of(None, f"<pre>{start}{blank}{TOKEN[:5]}<x-a>{TOKEN[5:]}</x-a></pre>")
        assert kept == MessageText(body="> Hi\nIt leaks.", truncated=True, own=True), cut


@pytest.mark.parametrize("token", [TOKEN, OTHER_TOKEN.upper()], ids=["own", "other"])
def test_a_limit_inside_a_tickets_address_leaves_no_part_of_the_token(token: str) -> None:
    """Of any ticket, and in any kind of mail: the address is known by our name before the plus."""
    plain, html = "It leaks.\n\n> To: ", "<p>It leaks.</p>{}&gt; To: "
    for cut in (8, 20, 31):
        broken = f"{token[:5]}<x-a>{token[5:]}</x-a>"
        for start, copied in (
            (plain, token),
            (html.format("<blockquote>"), token),
            (html.format("<pre>"), token),
            (html.format("<pre>"), broken),
        ):
            read = len(re.sub("<[^>]*>", "", f"{start}help+"))
            blank = "\n" * (PARSE_INPUT_MAX - read - cut)
            mail = f"{start}{blank}help+{copied}@support.example.com"
            kept = kept_of(mail) if start == plain else kept_of(None, mail)
            assert kept is not None, (cut, start)
            assert kept.truncated, (cut, start)
            assert "help" in kept.body, (cut, start)
            assert token[:5].lower() not in kept.body.lower(), (cut, start)


def test_only_the_start_of_a_token_at_the_end_of_a_cut_text_is_taken_out() -> None:
    for text, left in (
        (f"To: help+{OTHER_TOKEN[:31]}", "To: help"),
        (f"To: HELP%2B{OTHER_TOKEN[:8]}", "To: HELP"),
        (f"To: help+{OTHER_TOKEN[:8]}\n> {OTHER_TOKEN[8:12]}\n> ", "To: help"),
        (f"To: help+{OTHER_TOKEN[:8]}=\n{OTHER_TOKEN[8:12]}=", "To: help"),
        *(
            (f"To: help+{char}{OTHER_TOKEN[:5]}{char}{OTHER_TOKEN[5:12]}{char * 2}", "To: help")
            for char in HIDDEN[::50]
        ),
        *(
            (same, same)
            for same in (
                f"To: help+{OTHER_TOKEN[:7]}",
                f"To: help+{OTHER_TOKEN[:9]} and more",
                f"To: ana+{OTHER_TOKEN[:9]}",
                f"To: help {OTHER_TOKEN[:9]}",
            )
        ),
    ):
        assert without_cut_token(text, REPLY_TO) == left
    assert without_cut_token("To: help+es+fedcba98", "help+es@example.com") == "To: help+es"
    # A mail that was read to its end says what the person typed.
    assert body_of(f"To: help+{OTHER_TOKEN[:9]}") == f"To: help+{OTHER_TOKEN[:9]}"


def test_a_limit_inside_the_token_leaves_no_part_of_it() -> None:
    """With 31 of its 32 characters in the panel, anyone there could guess the last."""
    cut_text = MessageText(body="It leaks.", truncated=True, own=True)
    for cut in (8, 20, 31):
        for token in (TOKEN, TOKEN.upper()):  # a mail app may write it in capitals
            text = "It leaks.".ljust(PARSE_INPUT_MAX - cut, "\n") + token
            markup = "<p>It leaks.</p><!--".ljust(MARKUP_INPUT_MAX - cut - 3, "x") + "-->" + token
            assert kept_of(text) == cut_text, (cut, token)
            assert kept_of(None, markup) == cut_text, (cut, token)
    # What a person writes above a quote that is not read to its end is not a part of it.
    quote = f"{GMAIL}\n" + f"> {OURS}\n" * 2_000
    kept = kept_of(f"Call {TOKEN[:7]}\n\n{quote}")
    assert kept is not None
    assert kept.body == f"Call {TOKEN[:7]}"


def test_a_token_around_a_token_leaves_none() -> None:
    """The one inside goes, and what was around it closes up."""
    for cut in (1, 7, 31):
        assert body_of(f"My code: {TOKEN[:cut]}{TOKEN}{TOKEN[cut:]}.") == "My code: \ufffd."


def test_a_token_after_a_reply_to_with_a_plus_is_taken_out() -> None:
    for plus in ("+", "%2B"):
        text = f"help{plus}es{plus}{OTHER_TOKEN}@example.com"
        assert without_tokens(text, "help+es@example.com", TOKEN) == f"help{plus}es@example.com"


def test_only_a_reply_token_is_taken_out() -> None:
    for text in (
        f"key {OTHER_TOKEN}",  # not this ticket's, and in no address
        f"other+{OTHER_TOKEN}@support.example.com",
        f"help+{OTHER_TOKEN[:-1]}@support.example.com",
        f"help+{OTHER_TOKEN}0@support.example.com",
        TOKEN[:-1],
        f"{TOKEN[:9]}x{TOKEN[9:]}",
    ):
        assert without_tokens(text, REPLY_TO, TOKEN) == text


def test_a_line_too_long_to_be_a_mark_is_text() -> None:
    for line in (
        "On 1 " + "x" * 500 + " wrote:",
        "On 1 at 10:00 " + "x" * 500 + " <no-reply@mail.example.com> wrote:",
    ):
        assert body_of(f"Hi.\n{line}\nafter") == f"Hi.\n{line}\nafter"


@pytest.mark.parametrize(
    ("author", "when", "to", "subject"),
    [
        ("From:", "Sent:", "To:", "Subject:"),
        ("From:", "Date:", "To:", "Subject:"),
        ("De:", "Enviado:", "Para:", "Asunto:"),
        ("De:", "Enviados:", "Para:", "Asunto:"),
        ("De:", "Enviado el:", "Para:", "Asunto:"),
        ("De:", "Fecha:", "Para:", "Asunto:"),
        ("De:", "Enviado em:", "Para:", "Assunto:"),
        ("De:", "Enviada em:", "Para:", "Assunto:"),
        ("De:", "Data:", "Para:", "Assunto:"),
        ("De\u00a0:", "Envoyé\u00a0:", "À\u00a0:", "Objet\u00a0:"),
        ("De\u00a0:", "Date\u00a0:", "À\u00a0:", "Objet\u00a0:"),
        ("De:", "Date:", "À:", "Objet:"),
        ("De:", "Envoyé:", "À:", "Objet:"),
    ],
)
def test_a_header_is_known_in_every_language(author: str, when: str, to: str, subject: str) -> None:
    """With a line that says to whom, or one that says what about: one of the two is enough."""
    for last in (f"{to} ana@example.com", f"{subject} Re: x"):
        assert body_of(f"Ok.\n\n{author} {US}\n{when} x\n{last}\n\n{OURS}") == "Ok."
    # Without an address the line that says to whom is needed.
    names = f"{author} John Got It\n{when} x\n{to} Ana Lima\n{subject} Re: x"
    assert body_of(f"Ok.\n\n{names}\n\n{OURS}") == "Ok."


def test_a_header_has_one_author() -> None:
    """A line of the person's that starts as one does is not of the header right under it."""
    for line in ("From: Monday on I can.", "De: 2 a 4 me va bien."):
        for header in (OUTLOOK, OUTLOOK.replace("From:", "De:")):
            assert body_of(f"{line}\n{header}\n\n{OURS}") == line


@pytest.mark.parametrize(
    ("original", "author", "when", "to"),
    [
        ("Original message", "From", "Date", "To"),
        ("Mensaje original", "De", "Fecha", "Para"),
        ("Mensagem original", "De", "Data", "Para"),
    ],
)
def test_a_header_on_one_line_is_known_in_every_language(
    original: str, author: str, when: str, to: str
) -> None:
    """Of a mail of ours, and of her own last answer, which the ticket's address tells."""
    for who, whom in (
        (US, "ana@example.com"),
        ("Ana Lima <ana@example.com>", f"help+{TOKEN}@support.example.com"),
    ):
        header = f"-------- {original} --------{author}: {who} {when}: 12/23/26 10:00 {to}: {whom}"
        assert body_of(f"Ok.\n{header} {OURS * 20}") == "Ok."


@pytest.mark.parametrize(
    ("on", "wrote"),
    [
        ("On", "wrote:"),
        ("El", "escribió:"),
        ("El", "escribio:"),
        ("Em", "escreveu:"),
        ("Le", "a écrit\u00a0:"),
        ("Le", "a écrit:"),
    ],
)
def test_the_line_above_a_quote_is_known_in_every_language(on: str, wrote: str) -> None:
    """Above a marked quote, and above one that is not when it has a time and an address."""
    for under in (f"> {OURS}", OURS):
        for time_of_day in ("10:00", "10 h 00"):
            line = f"{on} 23 dic 2026 {time_of_day}, {US} {wrote}"
            assert body_of(f"Ok.\n\n{line}\n\n{under}") == "Ok."


@pytest.mark.parametrize(
    "line",
    [
        "---------- Forwarded message ---------",
        "Begin forwarded message:",
        "---------- Mensaje reenviado ---------",
        "Inicio del mensaje reenviado:",
        "---------- Mensagem encaminhada ---------",
        "Início da mensagem encaminhada:",
        "---------- Message transféré ---------",
        "Début du message transféré\u00a0:",
        "Début du message réexpédié\u00a0:",
    ],
)
def test_a_mail_passed_on_stays_in_every_language(line: str) -> None:
    mail = f"Is it right?\n\n{line}\nFrom: {US}\nDate: x\nTo: ana@example.com\n\nTotal: $240.00"
    assert body_of(mail) == mail


@pytest.mark.parametrize(
    "ending",
    re.findall(
        r"\S+",
        "jpg JPEG png gif heic HEIF webp tif tiff bmp mov mp4 m4a m4v 3gp webm avi mp3 wav aac ogg "
        "pdf doc docx xls xlsx ppt pptx odt rtf txt csv pages numbers zip eml vcf ics",
    ),
)
def test_the_name_of_every_usual_file_is_taken_out(ending: str) -> None:
    assert body_of(f"See:\n> [x 1.{ending}]\n> <x.{ending}>\nYes?") == "See:\n> \n> \nYes?"


# --- No words, too many words ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "html"),
    [
        (None, None),
        ("", None),
        ("   \n\t\r\n", None),
        ("\u200b\u200d\ufeff \u00a0\u2003", None),  # zero-width and wide spaces: nothing shows
        ("\x00\x01\x1b", None),
        (TOKEN, None),  # the ticket's token alone: nothing is left once it is taken out
        (f"{TOKEN[:9].upper()}\n{TOKEN[9:]}\u200b", None),
        (None, f"<div>{TOKEN}</div>"),
        (None, "<html><body><p>  </p><script>alert(1)</script></body></html>"),
        (None, "<img src='https://example.com/pixel.png'>"),
        ("  ", "<style>p{}</style>"),
        ("[image: IMG_2034.png]", '<img src="cid:ii_1" alt="IMG_2034.png">'),
    ],
)
def test_a_mail_with_no_words_has_no_text(text: str | None, html: str | None) -> None:
    assert kept_of(text, html) is None


def test_a_long_text_is_cut_and_says_so() -> None:
    kept = kept_of("word " * 5_000)
    assert kept is not None
    assert (len(kept.body), kept.truncated) == (MAX - 1, True)  # the cut's last space is trimmed
    exact = kept_of("x" * MAX)
    assert exact is not None
    assert (len(exact.body), exact.truncated) == (MAX, False)


@pytest.mark.parametrize("blank", ["\u200b", "\u00ad", "\u2060", "\u200c\u00a0", "\n\u200b"])
def test_a_text_starts_at_its_first_character_that_shows(blank: str) -> None:
    """Cut before that, it would be an answer with nothing in it."""
    kept = kept_of(blank * MAX + "A Pixel 8.")
    assert kept is not None
    assert (kept.body, kept.truncated) == ("A Pixel 8.", False)


def test_what_is_past_the_parsed_length_is_never_read() -> None:
    """The text is read on the event loop: these limits together are how long one crafted mail
    stops every request, 0.2 to 0.4 s of CPU for the dearest one found. Measure again before
    raising one."""
    assert (PARSE_INPUT_MAX, MARKUP_INPUT_MAX, MARKUP_STEPS_MAX) == (50_000, 500_000, 10_000)
    kept = kept_of("a" * PARSE_INPUT_MAX + "TAIL", max_chars=PARSE_INPUT_MAX * 2)
    assert kept == MessageText(body="a" * PARSE_INPUT_MAX, truncated=True, own=True)
    exact = kept_of("a" * PARSE_INPUT_MAX, max_chars=PARSE_INPUT_MAX * 2)
    assert exact == MessageText(body="a" * PARSE_INPUT_MAX, truncated=False, own=True)
    # The text of an HTML part ends with the line break of its last block: the limit counts it.
    most = "a" * (PARSE_INPUT_MAX - 1)
    as_html = kept_of(None, f"<p>{most}</p>", max_chars=PARSE_INPUT_MAX * 2)
    assert as_html == MessageText(body=most, truncated=False, own=True)


# What a limit cut before anything in the mail showed: the answer may be in the rest.
CUT_UNSEEN = MessageText(body="", truncated=True, own=True)
SEEN_WHOLE = MessageText(body="It leaks.", truncated=False, own=True)
BLANKS = "\n" * PARSE_INPUT_MAX
EMPTY_TAGS = "<b></b>" * (MARKUP_STEPS_MAX // 2)
LONG_STYLE = "<style>" + "p{}" * (MARKUP_INPUT_MAX // 3) + "</style>"


@pytest.mark.parametrize(
    ("text", "html"),
    [
        (f"{BLANKS}It leaks.", None),
        ("\u200b" * PARSE_INPUT_MAX + "It leaks.", None),
        (TOKEN + f"{BLANKS}It leaks.", None),  # the ticket's token is nobody's words
        (None, f"{EMPTY_TAGS}<p>It leaks.</p>"),
        (None, f"<p>{BLANKS}It leaks.</p>"),
        (None, f"{LONG_STYLE}<p>It leaks.</p>"),
        (None, "<!--" + "x" * MARKUP_INPUT_MAX + "--><p>It leaks.</p>"),
        # The HTML part is read in the place of a text part with nothing in it: of each, a limit
        # may have cut the words off.
        (f"{BLANKS}It leaks.", ""),
        (f"{BLANKS}It leaks.", "<p> </p><img src='cid:1'>"),
        (" \n", f"{EMPTY_TAGS}<p>It leaks.</p>"),
        (f"{BLANKS}It leaks.", f"{EMPTY_TAGS}<p>It leaks.</p>"),
    ],
    ids=[
        "text",
        "zero_width",
        "token",
        "tags",
        "html_text",
        "style",
        "comment",
        "text_and_no_html",
        "text_and_blank_html",
        "blank_text_and_tags",
        "both",
    ],
)
def test_a_mail_cut_before_anything_shows_is_a_text_that_was_cut(
    text: str | None, html: str | None
) -> None:
    """Never None: that is a mail with no words, which is dropped, or kept as a photo sent alone.
    The person's answer would be gone, and nobody would know that there was more to read."""
    assert kept_of(text, html) == CUT_UNSEEN


@pytest.mark.parametrize(
    ("text", "html"),
    [
        ("\n" * (PARSE_INPUT_MAX - len("It leaks.")) + "It leaks.", None),
        (None, "<b></b>" * (MARKUP_STEPS_MAX // 2 - 1) + "<p>It leaks.</p>"),
        (None, "<style>" + "x" * (MARKUP_INPUT_MAX - 31) + "</style><p>It leaks.</p>"),
        (f"{BLANKS}It leaks.", "<p>It leaks.</p>"),  # the HTML part, whole, is the mail
    ],
    ids=["text", "tags", "style", "html_in_the_place_of_a_cut_text"],
)
def test_a_mail_read_to_its_end_just_inside_a_limit_is_whole(
    text: str | None, html: str | None
) -> None:
    assert kept_of(text, html) == SEEN_WHOLE


@pytest.mark.parametrize(
    ("text", "html"),
    [
        ("\n" * (PARSE_INPUT_MAX - 1), None),
        ("\n" * PARSE_INPUT_MAX, "<p> </p>"),
        (None, "<b></b>" * (MARKUP_STEPS_MAX // 2 - 1)),
        (None, "<style>" + "x" * (MARKUP_INPUT_MAX - 7)),  # never closed: the rest shows nothing
        (None, "<!--" + "x" * (MARKUP_INPUT_MAX - 4)),
    ],
    ids=["text", "text_at_the_limit", "tags", "style", "comment"],
)
def test_a_mail_read_to_its_end_in_which_nothing_shows_has_no_text(
    text: str | None, html: str | None
) -> None:
    """All of it was read: there is nothing more to it, in the mailbox either."""
    assert kept_of(text, html) is None


# A signature as mail apps write it in the HTML part, and how each one reads when it stays.
GMAIL_SIGNATURE = (
    '<div><br></div><span class="gmail_signature_prefix">-- </span><br><div dir="ltr" '
    'class="gmail_signature"><div dir="ltr">Ana Lima<div>555-0100</div></div></div>'
)
SIGNATURES = {
    GMAIL_SIGNATURE: "--\n\nAna Lima\n555-0100",
    '<div class="moz-signature">-- <br>\nAna Lima<br>\n555-0100</div>': "--\nAna Lima\n555-0100",
    '<pre class="moz-signature" cols="72">-- \nAna Lima\n555-0100</pre>': "-- Ana Lima 555-0100",
    '<div><br id="lineBreakAtBeginningOfSignature"><div dir="ltr">--&nbsp;<div>Ana Lima</div>\n'
    '<div><a href="tel:555-0100">555-0100</a></div></div></div>': "--\nAna Lima\n\n555-0100",
    "<div>\r\n  --&nbsp;\r\n</div>\r\n<div>Ana Lima</div>": "--\n\nAna Lima",
    "<pre>\r\n-- <br>Ana Lima</pre>": "--\nAna Lima",
}
SIGNATURE_IDS = [
    *("gmail", "thunderbird", "thunderbird_pre", "iphone", "no_break_space", "break_in_a_pre")
]


@pytest.mark.parametrize(
    ("html", "shown"),
    [
        ("<p>Sent from my iPhone</p>", "Sent from my iPhone"),
        (f"<p>{entities.escape(GMAIL)}<br>&gt; {OURS}</p>", f"{GMAIL}\n> {OURS}"),
        (
            f"<p>Sent from my iPhone</p><p>{entities.escape(GMAIL)}<br>&gt; {OURS}</p>",
            f"Sent from my iPhone\n\n{GMAIL}\n> {OURS}",
        ),
        *SIGNATURES.items(),
        (
            f"{GMAIL_SIGNATURE}<p>{entities.escape(GMAIL)}<br>&gt; {OURS}</p>",
            f"{SIGNATURES[GMAIL_SIGNATURE]}\n\n{GMAIL}\n> {OURS}",
        ),
    ],
    ids=["device_line", "quote", "device_line_and_quote", *SIGNATURE_IDS, "signature_and_quote"],
)
def test_a_cut_text_part_counts_until_the_html_part_holds_the_persons_words(
    html: str, shown: str
) -> None:
    """The HTML part is read in the place of a text part in which nothing shows. When that text
    part was cut, and the HTML part has only what a mail app writes, the answer may be in what was
    not read: the mail is one that was cut, never one read whole with nothing of the person's."""
    cut = MessageText(body=shown, truncated=True, own=True)
    assert kept_of(f"{BLANKS}It leaks.", html) == cut
    assert kept_of("\n" * (PARSE_INPUT_MAX + 1), html) == cut  # one character was not read
    # The text part read to its end: the HTML part is all there is, and nothing in it is theirs.
    whole = MessageText(body=shown, truncated=False, own=False)
    for text in (None, " \n", "\n" * PARSE_INPUT_MAX):
        assert kept_of(text, html) == whole
    # With words of the person's, the HTML part, whole, is the mail.
    assert kept_of(f"{BLANKS}It leaks.", f"<p>It leaks.</p>{html}") == SEEN_WHOLE


def test_a_quote_longer_than_what_is_kept_is_still_only_a_quote() -> None:
    """It was read to its end: sent with a photo, it is not shown as the person's words."""
    kept = kept_of(f"{GMAIL}\n" + f"> {OURS}\n" * 300)
    assert kept is not None
    assert (kept.truncated, kept.own) == (True, False)


@pytest.mark.parametrize("words", ["It leaks.\n\n", ""], ids=["words", "nothing"])
def test_words_under_a_quote_too_long_to_be_read_are_not_lost_in_silence(words: str) -> None:
    """The person's answer may be below: the text says that it was cut, and it is never told that
    nothing was found in it."""
    quote = f"{GMAIL}\n" + f"> {OURS}\n" * 2_000
    kept = kept_of(f"{words}{quote}\nThe answer is here.")
    assert kept is not None
    assert (kept.truncated, kept.own) == (True, True)
    assert kept.body.startswith(words.strip() or GMAIL)
    # Read whole, the same quote is only a quote.
    whole = kept_of(f"{words}{GMAIL}\n> {OURS}\n")
    assert whole is not None
    assert (whole.truncated, whole.own) == (False, bool(words))


@pytest.mark.parametrize(
    ("markup", "unread"),
    [
        ("a" * 50_000, False),
        ("a" * 50_001, True),
        ("<p>" + "a" * 50_000 + "</p></body></html>", False),  # nothing but tags is left
        ("a" * 50_000 + "<b></b><b>x</b>", True),
        ("<b>x</b>" * 5_000, False),
        ("<b>x</b>" * 5_000 + "x", True),
        ("a <style>" + "x" * 60_000, False),  # a style shows nothing
        ("a <!--" + "x" * 60_000, False),
        ("<!--" + "x" * 499_990 + "-->end", False),
        ("<!--" + "x" * 499_990 + "-->end.", True),
    ],
    ids=lambda value: value if isinstance(value, bool) else f"{value[:9]}:{len(value)}",
)
def test_html_says_whether_it_was_read_to_its_end(markup: str, unread: bool) -> None:
    assert html_to_text(markup)[1] is unread


def test_an_html_part_too_long_to_be_read_is_kept_as_a_text_that_was_cut() -> None:
    markup = "<p>It leaks.</p>" + "<b></b>" * 5_000 + "<p>And the tap too.</p>"
    assert kept_of(None, markup) == MessageText(body="It leaks.", truncated=True, own=True)
    # Or read to its end, and too long as a text, where every line of the quote has a mark.
    quote = f"<p>{entities.escape(GMAIL)}</p><blockquote>{'<p>abcdefghij</p>' * 4_900}</blockquote>"
    markup = f"<p>It leaks.</p>{quote}<p>And the tap too.</p>"
    assert not html_to_text(markup)[1]
    assert kept_of(None, markup) == MessageText(body="It leaks.", truncated=True, own=True)


def test_words_after_a_long_run_of_markup_are_found() -> None:
    """Its characters count as markup, of which much more is read than of text; those of a picture
    that is written into it count as nothing."""
    for markup in (
        "<html><head><style>" + "p{color:red}" * 30_000 + "</style></head><body><p>words</p>",
        '<img src="data:image/png;base64,' + "Ab1+/" * 300_000 + '=="><p>words</p>',
        '<img src="data:image/png;base64,' + ("Ab1+" * 19 + "\r\n") * 9_000 + '=="><p>words</p>',
        '<img src="data:image/png;base64, ' + ("Ab1+" * 19 + "\n\t ") * 9_000 + '"><p>words</p>',
        '<img src="data:image/png;base64,' + "Ab1%2B%2F" * 90_000 + '%3D"><p>words</p>',
        "<!--" + "x" * 400_000 + "--><p>words</p>",
        "<template>" + "x" * 400_000 + "</template><p>words</p>",
        "<html><head><meta charset='utf-8'><body><p>words</p>",  # a head that is never closed
    ):
        assert kept_of(None, markup) == MessageText(body="words", truncated=False, own=True)


def test_words_after_a_pictures_data_that_is_shown_as_text_stay() -> None:
    data = "data:image/png;base64," + "Ab1+" * 150_000
    kept = kept_of(None, f"<p>{data} It leaks a lot since Monday</p>")
    assert kept == MessageText("data:image/png It leaks a lot since Monday", False, True)
    # In a mail that is read whole the data stays too, as any other text.
    short = f"{data[:1_500]} It leaks."
    assert body_of(None, f"<p>{short}</p>") == short


def test_html_is_read_up_to_a_number_of_characters_and_of_tags() -> None:
    assert html_to_text("a" * (PARSE_INPUT_MAX + 5)) == ("a" * PARSE_INPUT_MAX, True)
    assert html_to_text("a<!--" + "x" * MARKUP_INPUT_MAX + "-->b") == ("a", True)
    text, unread = html_to_text("<b>x</b>" * MARKUP_STEPS_MAX)
    assert (text.count("x"), unread) == (MARKUP_STEPS_MAX // 2, True)


# --- Inert text ------------------------------------------------------------------------------


def test_what_cannot_be_stored_or_reorders_a_line_is_removed() -> None:
    mail = "a\x00b \x1b[31mred\x07 \u202egnp.exe\u202c \ud800 \u2066x\u2069 \ufeffend\x7f"
    assert body_of(mail) == "ab [31mred gnp.exe  x end"


@pytest.mark.parametrize("ending", ["\r\n", "\r", "\x0b", "\x0c", "\x85", "\u2028", "\u2029"])
def test_every_line_break_is_one_and_never_joins_its_sides(ending: str) -> None:
    assert body_of(f"Order 12{ending}34 Main St") == "Order 12\n34 Main St"


def test_a_character_newer_than_this_python_shows() -> None:
    new = chr(0x1FAE9)  # Unicode 16's "face with bags under eyes": unassigned in Python 3.12
    assert body_of(new) == new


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


def test_a_sign_that_opens_no_tag_is_text() -> None:
    """A mail that does not escape its text: a browser shows it so too."""
    price = "<div>It was <$100 as you said, and I paid $250.</div><div>Please refund me.</div>"
    assert body_of(None, price) == "It was <$100 as you said, and I paid $250.\n\nPlease refund me."
    assert body_of(None, "<p>Thanks <3 it works</p>") == "Thanks <3 it works"
    assert body_of(None, "<p>5 < 6 and 7 > 6, a <") == "5 < 6 and 7 > 6, a <"


@pytest.mark.parametrize(
    "reference",
    [
        "&#" + "1" * 4_301 + ";",  # Python reads no decimal number longer than 4,300 digits
        "&#" + "0" * 4_300 + "65;",
        "&#&#77777777;" + "7" * 5_000 + ";",  # one in another's place would leave a third
        "&#" + "7" * 40_000,
        "&#x" + "f" * 5_000 + ";",
    ],
    ids=["too_long", "zeros", "nested", "never_closed", "hex"],
)
def test_a_reference_to_no_character_is_only_a_mark(reference: str) -> None:
    kept = body_of(None, f"<p>before {reference} after</p>")
    assert kept is not None
    assert kept.startswith("before ")
    assert kept.endswith(" after")
    assert body_of(None, "<p>&#65;&#0065;&#x41;&amp;</p>") == "AAA&"


def test_the_quote_of_an_html_mail_is_taken_off() -> None:
    gmail = (
        '<div dir="ltr">Works now</div><br><div class="gmail_quote"><div class="gmail_attr">On '
        "Tue, Dec 23, 2026 at 10:00 AM John Got It &lt;<a href='x'>no-reply@mail.example.com</a>"
        f"&gt; wrote:<br></div><blockquote><p>{OURS}</p><p>The team</p></blockquote></div>"
    )
    outlook = (
        '<p class="MsoNormal">Works now<o:p></o:p></p><div><p><b>From:</b> John Got It '
        "&lt;no-reply@mail.example.com&gt; <br><b>Sent:</b> Tuesday, December 23, 2026 10:00 AM<br>"
        f"<b>To:</b> ana@example.com<br><b>Subject:</b> Re: Your account</p></div><p>{OURS}</p>"
    )
    assert (body_of(None, gmail), body_of(None, outlook)) == ("Works now", "Works now")


def under_our_line(block: str) -> str:
    """An HTML mail: the person's words, the line above a quote, and then `block`."""
    return f"<p>It leaks.</p><p>{entities.escape(GMAIL)}</p>{block}"


# Under the line above a quote: the marked lines, and where the answers are.
ANSWERED = {
    "under": ["> Which sink?", "The kitchen one."],
    "under_a_blank_line": ["> Which sink?", "", "The kitchen one."],
    "between": ["> Which sink?", "The kitchen one.", "> When?", "Monday."],
    "above": ["The kitchen one.", "> Which sink?"],
}
UNANSWERED = {
    "a_line": ["> Which sink?"],
    "lines": ["> Which sink?", "> When?", "", ">> It leaks."],
    "a_phone": ["> Which sink?", "", "Sent from my iPhone"],
}
# One block, with what stands between two of its lines.
ONE_BLOCK = {
    "pre": ("<pre>{}</pre>", "\n"),
    "pre_with_a_break_first": ("<pre>\r\n{}\r\n</pre>", "\r\n"),
    "style": ('<div style="white-space: pre-wrap">{}</div>', "\n"),
    "unknown_style": ('<div class="a">{}</div>', "\n"),
    "reference": ("<pre>{}</pre>", "&#10;"),
    "line_separator": ("<p>{}</p>", "\u2028"),
    "inside_words": ("<pre><b>{}</b></pre>", "</b>\n<b>"),
    "mark_that_is_removed": ("<pre>\ufeff{}</pre>", "\n"),
    "picture": ("<div>{}</div>", '<img src="cid:a">'),
    "center": ("<div>{}</div>", "<center></center>"),
    "unknown_name": ("<div>{}</div>", "<x-row></x-row>"),
    "display": ("<div>{}</div>", '<span style="display:block"></span>'),
    "reference_in_a_style": ("<div>{}</div>", '<span style="display&#58;block"></span>'),
    "long_reference": ("<div>{}</div>", '<span style="display&#0000000058;block"></span>'),
    "comment_in_a_style": ("<div>{}</div>", '<span style="display/**/:block"></span>'),
    "escape_in_a_style": ("<div>{}</div>", r'<span style="displa\79 :block"></span>'),
    "inline_block": ("<div>{}</div>", '<a style="display: inline-block"></a>'),
    "float": ("<div>{}</div>", '<b STYLE="FLOAT : left"></b>'),
    "position": ("<div>{}</div>", '<i style="position:relative; top: 2em"></i>'),
}


def in_one_block(form: str, lines: list[str]) -> str:
    block, joint = ONE_BLOCK[form]
    return under_our_line(block.format(joint.join(map(entities.escape, lines))))


@pytest.mark.parametrize("lines", ANSWERED.values(), ids=ANSWERED)
@pytest.mark.parametrize("form", ONE_BLOCK)
def test_an_answer_in_the_block_of_a_typed_quote_stays(form: str, lines: list[str]) -> None:
    """As in a text part, whose words are the same."""
    typed = body_of("\n".join(["It leaks.", "", GMAIL, *lines]))
    kept = body_of(None, in_one_block(form, lines))
    assert typed is not None
    assert kept is not None
    assert "The kitchen one." in kept.split("\n")
    assert kept.split() == typed.split()


@pytest.mark.parametrize("lines", UNANSWERED.values(), ids=UNANSWERED)
@pytest.mark.parametrize("form", ONE_BLOCK)
def test_a_typed_quote_with_no_answer_in_its_block_goes(form: str, lines: list[str]) -> None:
    assert body_of(None, in_one_block(form, lines)) == "It leaks."


# How the marked lines of a quoted header stand in HTML, and what is between two of them.
MARKED_LINES = {
    "breaks": ("<div>{}</div>", "<br>"),
    "paragraphs": ("<p>{}</p>", "</p><p>"),
    "one_block": ("<pre>{}</pre>", "\n"),
    "two_blocks": ("<div>{}</pre>", "</div><pre>"),
    "centers": ("<div><center>{}</center></div>", "</center><center>"),
    "styled": ('<p><b style="display:block">{}</b></p>', '</b>\n<b style="display:block">'),
}
ANA = "Ana Lima <ana@example.com>"
# The author, the recipient, and whether it is a mail of the thread.
QUOTED_MAILS = {
    "theirs_to_this_ticket": (ANA, f"John Got It <help+{TOKEN}@support.example.com>", True),
    "theirs_to_the_address_alone": (ANA, f"help+{TOKEN.upper()}@support.example.com", True),
    "theirs_to_another_ticket": (ANA, f"help+{OTHER_TOKEN}@support.example.com", False),
    "theirs_to_no_ticket": (ANA, f"John Got It <{REPLY_TO}>", False),
    "ours": (US, ANA, True),
    "ours_from_the_support_address": (f"John Got It <{REPLY_TO}>", ANA, True),
    "from_this_tickets_address": (f"John Got It <help+{TOKEN}@support.example.com>", ANA, False),
    "from_another_tickets_address": (f"help+{OTHER_TOKEN}@support.example.com", ANA, False),
    "of_others": (LUIS, ANA, False),
}


def marked_header(author: str, to: str) -> list[str]:
    fields = [f"From: {author}", "Sent: Tuesday, December 23, 2026", f"To: {to}", "Subject: Re: Hi"]
    return [f"> {line}" for line in [*fields, "It fails."]]


@pytest.mark.parametrize("answer", [[], ["Thursday."]], ids=["alone", "answered"])
@pytest.mark.parametrize(("author", "to", "of_thread"), QUOTED_MAILS.values(), ids=QUOTED_MAILS)
@pytest.mark.parametrize("form", MARKED_LINES)
def test_whose_a_quoted_mail_is_reads_in_html_as_in_a_text_part(
    form: str, author: str, to: str, of_thread: bool, answer: list[str]
) -> None:
    """A ticket's address says it, and it is known by its token: that goes from what is kept, and
    from nothing before."""
    lines = [*marked_header(author, to), *answer]
    block, joint = MARKED_LINES[form]
    markup = block.format(joint.join(map(entities.escape, lines)))
    typed = body_of("\n".join(["Also this.", "", *lines]))
    kept = body_of(None, f"<p>Also this.</p>{markup}")
    assert typed is not None
    assert kept is not None
    assert (kept == "Also this.") == (of_thread and not answer)
    assert kept.split() == typed.split()
    assert not any(token in kept.lower() for token in (TOKEN, OTHER_TOKEN))
    # A quote alone, as beside a photo: the person wrote nothing.
    alone, alone_typed = kept_of(None, markup), kept_of("\n".join(lines))
    assert alone is not None
    assert alone_typed is not None
    assert alone.own == alone_typed.own == (not of_thread or bool(answer))


@pytest.mark.parametrize("tag", ["b", "x-a", "center", 'span style="display:block"'], ids=repr)
def test_a_tag_inside_a_tickets_address_does_not_hide_whose_a_quoted_mail_is(tag: str) -> None:
    end = f"</{tag.split()[0]}>"
    for address in (
        f"help+<{tag}>{TOKEN}{end}@support.example.com",
        f"help+{TOKEN[:9]}<{tag}>{TOKEN[9:]}{end}@support.example.com",
        f"h<{tag}>elp%2{end}B{TOKEN}@<{tag}>support.{end}example.com",
        f"help+<{tag}>{TOKEN[:9]}\ufffc{TOKEN[9:]}{end}@support.example.com",
    ):
        header = "\n".join(map(entities.escape, marked_header(ANA, "{}")))
        markup = f"<p>Also this.</p><pre>{header.format(address)}{{}}</pre>"
        assert body_of(None, markup.format("")) == "Also this."
        kept = body_of(None, markup.format("\nThursday."))
        assert kept is not None
        assert kept.endswith("\n> It fails.\nThursday.")
        assert "\n> To: help@support.example.com\n" in kept.replace("%2B", "")


def test_tags_next_to_each_other_end_one_line() -> None:
    """Each may start a line, the end of one and the start of the next. A blank line of the source
    is one."""
    for between, lines in (("", "\n"), (" ", "\n"), ("\n", "\n"), ("\n \n", "\n\n")):
        markup = f"<div><center>&gt; One</center>{between}<center>Two</center></div>"
        assert shown_of(markup).strip() == f"> One{lines}Two", repr(between)
    header = [
        "> -----Original Message-----",
        *marked_header(ANA, f"help+{TOKEN}@support.example.com"),
    ]
    centers = "".join(f"<center>{entities.escape(line)}</center>" for line in header)
    assert body_of(None, f"<p>Also this.</p><div>{centers}</div>") == "Also this."


@pytest.mark.parametrize(
    "tag",
    [
        *("a", "abbr", "acronym", "b", "bdi", "bdo", "big", "cite", "code", "data", "del", "dfn"),
        *("em", "font", "i", "ins", "kbd", "label", "mark", "nobr", "q", "s", "samp", "small"),
        *("span", "strike", "strong", "sub", "sup", "time", "tt", "u", "var", "wbr", "o:p", "B"),
        *("span style='color: red; border: 0'", 'a rel=nofollow href="https://a.example/*&#92;"'),
        *("span style='display: inline'", "span style='display:inline !important; float:none'"),
        *("b style='position:static'", "b style='font-family: &quot;Segoe UI&quot;, Arial'"),
    ],
)
def test_a_tag_that_stays_on_the_line_of_a_typed_quote_starts_no_answer(tag: str) -> None:
    name = tag.split()[0]
    quote = f"<p>&gt; Which <{tag}>sink</{name}>, Ana &lt;<{tag}>a@b.example</{name}>&gt;?</p>"
    assert body_of(None, under_our_line(quote)) == "It leaks."


@pytest.mark.parametrize("before", ["", "<br>", "<b>", "<span></span>"])
@pytest.mark.parametrize(
    "style", ["display: block", "display&colon;block", "display/* a */: block"], ids=repr
)
def test_what_follows_an_element_that_is_a_line_is_not_on_it(style: str, before: str) -> None:
    """Its end tag does not say so: it is known by its start tag. Any other one of the same name
    ends no line."""
    quote = f'<p><span style="{style}">{before}&gt; Which sink?</span>{{}}</p>'
    assert body_of(None, under_our_line(quote.format(""))) == "It leaks."
    kept = body_of(None, under_our_line(quote.format("The kitchen one.")))
    assert kept is not None
    assert kept.endswith("\n> Which sink?\nThe kitchen one.")
    later = quote.format("") + "<p>&gt; The <span>kitchen</span> one?</p>"
    assert body_of(None, under_our_line(later)) == "It leaks."


# --- The signature of an HTML mail ----------------------------------------------------------


def signed(under: str, *, dashes: str = "<div>-- </div>") -> str:
    """A mail with two dashes in it, whose last words are the person's: the ones that are lost where
    a signature is seen and there is none, or one that is too long."""
    return f"<p>It leaks.</p>{dashes}{under}<p>Please send it.</p>"


def as_read(html: str) -> str | None:
    """What is kept of `html` when no signature is looked for: it starts with an element that nobody
    knows."""
    return body_of(None, f"<x-note></x-note>{html}")


def goes(html: str) -> bool:
    """Whether all goes from the two dashes of `html` to its end. If not, nothing may."""
    body = body_of(None, html) or ""
    if body == "It leaks.":
        return True
    assert body == as_read(html), html
    assert body.endswith("Please send it."), html
    return False


def test_a_signature_that_is_not_known_is_read_as_the_words_around_it() -> None:
    html = signed("<div>Ana Lima</div>")
    assert goes(html)
    assert as_read(html) == "It leaks.\n\n--\n\nAna Lima\n\nPlease send it."


@pytest.mark.parametrize(
    "signature",
    [[f"line {number}" for number in range(length)] for length in (1, 12, 13)]
    # Blank lines that the mail itself has, which count, and each of them, side by side too.
    + [["line", *["", "line"] * others] for others in (5, 6)]
    + [["line", "", "", *["line"] * others] for others in (9, 10)]
    + [["", "", "", "", *["line"] * others] for others in (8, 9)]
    + [[*["line"] * others, "", "", ""] for others in (12, 13)],  # the last ones do not
    ids=[
        *("1", "12", "13", "11_with_blank_ones", "13_with_blank_ones"),
        *("12_with_two_blank_ones_in_a_row", "13_with_two_blank_ones_in_a_row"),
        *("12_with_blank_ones_first", "13_with_blank_ones_first"),
        *("12_and_blank_ones_under_them", "13_and_blank_ones_under_them"),
    ],
)
@pytest.mark.parametrize(
    "form",
    ["div", "p", "span", "br", "pre", "pre_under_it", "block_in_a_pre", "pre-wrap", "pre-line"],
)
def test_a_signature_in_html_may_be_as_long_as_one_in_a_text_part(
    signature: list[str], form: str
) -> None:
    """And no longer: its lines then stay, line under line as a text part has them. The blank line
    that is put between any two blocks is not one of them."""
    lines = "\n".join(signature)
    html = {
        "div": "<div>-- </div>" + "".join(f"<div>{line or '<br>'}</div>" for line in signature),
        "p": "<p>-- </p>" + "\n\n".join(f"<p>{line or '&nbsp;'}</p>" for line in signature),
        "span": "<p>-- </p>"
        + "".join(f"<p><b> {line or '&#160;'}</b><br/></p>" for line in signature),
        "br": f"<div>{'<br>'.join(['-- ', *signature])}</div>",
        "pre": "<pre>{}</pre>".format("\r\n".join(["-- ", *signature])),
        "pre_under_it": "<div>-- </div><pre>\r{}\r</pre>".format("\r".join(signature)),
        "block_in_a_pre": f"<div>-- </div><pre><div>{lines}</div></pre>",
    }.get(form, f'<div>-- </div><p style="white-space: {form}">{lines}</p>')

    kept = kept_of(None, f"<div>It leaks.</div>{html}")
    assert kept == kept_of("\n".join(["It leaks.", "", "-- ", *signature]))
    assert (kept == SEEN_WHOLE) is (len(lines.rstrip().split("\n")) <= 12)


def test_a_signature_that_is_too_long_has_its_words_one_space_apart() -> None:
    """As all that is read of an HTML part."""
    html = f"<p>It leaks.</p><pre>-- \n{'  Room  1 \n' * 13}</pre>"
    assert body_of(None, html) == "\n".join(["It leaks.", "", "-- ", *["Room 1"] * 13])


@pytest.mark.parametrize(
    "quote",
    [
        "<blockquote><br></blockquote>",
        "<blockquote><div><br></div></blockquote>",
        '<blockquote style="margin: 9px"><div><br></div></blockquote>',
        "<blockquote><img></blockquote>",
    ],
    ids=["blank", "blank_in_a_block", "with_room", "a_picture"],
)
def test_an_empty_quote_under_two_dashes_hides_no_words_under_it(quote: str) -> None:
    """A text part has a line with only a ">" there, which leaves the signature."""
    assert not goes(signed(f"<div>Ana Lima</div>{quote}"))
    assert goes(signed("<div>Ana Lima</div><blockquote>\n<div></div>\n</blockquote>"))


# As long as a line of a text part, before a mail app breaks it.
FULL_LINE = "Please send someone today, and tell me at what time they will be at home"


@pytest.mark.parametrize(
    ("line", "count"),
    [
        (FULL_LINE, 1),
        (f"{FULL_LINE}.", 2),
        (f"<b>{FULL_LINE[:6]}</b>{FULL_LINE[6:]}.", 2),
        (f"Kitchen{' \t\n' * 50}<b>{' ' * 50}Sink</b>", 1),  # a run of white space shows as a space
        (" ".join([FULL_LINE] * 5), 5),
        ("\n".join([FULL_LINE] * 5), 5),
        (f"Sink {'w' * 73}", 3),  # a longer word starts on a line of its own
        (f"Sink{'&nbsp;' * 140}", 2),  # a space that breaks no line has its place too
        ("<b style='white-space: pre'>Sink\t\t\t\t\t\t\t\t\tRoom</b>", 2),  # nine of 8 characters
    ],
    ids=[
        *("as_long_as_one", "one_sign_more", "one_sign_more_in_two_elements", "white_space"),
        *("five", "five_on_lines_of_the_source", "a_long_word", "no_break_spaces", "tabs"),
    ],
)
def test_a_long_line_of_a_signature_is_the_ones_that_it_is_broken_into(
    line: str, count: int
) -> None:
    """As in a text part: the person's words under two dashes, or a notice, are often one line."""
    for others, short in ((11 - count, True), (12 - count, False)):
        body = body_of(None, signed(f"<p>{line}</p>{'<p>line</p>' * others}"))
        assert (body == "It leaks.") is short, others
        assert short or (body or "").endswith("Please send it."), others


@pytest.mark.parametrize(
    ("lines", "count"),
    [
        ("<pre>\nline</pre>", 1),  # a line break right after "<pre>" does not show
        ("<PRE>&#10;line</PRE>", 1),
        ("<pre><!-- a -->\nline</pre>", 2),
        ("<pre><b>\nline</b></pre>", 2),
        ("<pre style='color: #112233'>line\nline</pre>", 2),
        ("<pre>line\n</pre>", 1),  # nor does the last one of a block
        ("<pre>line\n\n</pre>", 2),
        ("<pre>line</pre>\n", 1),
        ('<div style="white-space: pre"><pre>line</pre>\n</div>', 2),
        ('<div style="white-space: pre"><b>one\n</b><i>two</i></div>', 2),
        ("<div><div></div>line<b></b>\n<p> </p></div>", 1),
        ("<div>line<br></div>", 1),
        ("<div>line<br><br></div>", 2),
        ("line<div>line</div>line<br>", 3),
        ("<div>\u200b</div>", 1),  # it shows nothing, and has the height of a line
    ],
)
def test_the_lines_of_a_signature_are_the_ones_that_a_browser_shows(lines: str, count: int) -> None:
    for times in range(1, 13):
        body = body_of(None, signed(lines * times))
        assert (body == "It leaks.") is (times * count + 1 <= 12), times


# The elements that a signature may be made of, and the others of the HTML standard, the old ones
# too; one that it never had, one of Office's, and one that is a "blockquote" in small letters for
# Python alone.
WORDS_ELEMENTS = ["a", "b", "em", "font", "i", "span", "strong", "u"]
OTHER_ELEMENTS = [
    *("abbr", "acronym", "address", "applet", "area", "article", "aside", "audio", "base", "bdi"),
    *(
        "basefont",
        "bdo",
        "bgsound",
        "big",
        "blink",
        "button",
        "canvas",
        "caption",
        "center",
        "cite",
    ),
    *("code", "col", "colgroup", "command", "data", "datalist", "dd", "del", "details", "dfn"),
    *("dialog", "dir", "dl", "dt", "embed", "fieldset", "figcaption", "figure", "footer", "form"),
    *("frame", "frameset", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup", "hr", "iframe"),
    *("image", "img", "input", "ins", "isindex", "kbd", "keygen", "label", "layer", "legend", "li"),
    *("link", "listing", "main", "map", "mark", "marquee", "math", "menu", "menuitem", "meter"),
    *("multicol", "nav", "nextid", "nobr", "noembed", "noframes", "noscript", "object", "ol"),
    *("optgroup", "option", "output", "param", "picture", "plaintext", "portal", "progress", "q"),
    *(
        "rb",
        "rp",
        "rt",
        "rtc",
        "ruby",
        "s",
        "samp",
        "script",
        "search",
        "section",
        "select",
        "selectedcontent",
        "slot",
    ),
    *("small", "source", "spacer", "strike", "style", "sub", "summary", "sup", "svg", "table"),
    *(
        "tbody",
        "td",
        "template",
        "textarea",
        "tfoot",
        "th",
        "thead",
        "time",
        "title",
        "tr",
        "track",
    ),
    *("tt", "ul", "var", "video", "wbr", "x-note", "xmp", "o:p", "bloc\u212aquote"),
]


@pytest.mark.parametrize("name", WORDS_ELEMENTS)
def test_a_signature_may_have_an_element_that_leaves_words_on_their_line(name: str) -> None:
    under = f"<div>Ana <{name}>Lima</{name}></div><{name}>\n<p>555-0100</p></{name}>"
    dashes = f"<div><{name}></{name}><{name.upper()}>-- </{name}\n></div>"
    assert goes(f"<{name}></{name}>{signed(under, dashes=dashes)}")


@pytest.mark.parametrize("name", OTHER_ELEMENTS)
def test_no_signature_is_known_where_an_element_is_not(name: str) -> None:
    """It may have a line of its own, which is not counted, hide what is in it, or put it beside
    the dashes: what a browser does is not asked, for each one of them."""
    for html in (
        signed(f"<p>Kitchen<{name}>Sink</{name}></p>"),
        signed(f"<p>Kitchen</{name}>Sink</p>"),
        signed(f"<p>Kitchen<{name}/>Sink</p>"),
        signed("", dashes=f"<{name}><b>Refund</b><div>-- </div></{name}>"),
        signed("", dashes=f"Refund<{name}></{name}>-- <br>"),
        signed("", dashes=f"-- <{name}>Refund</{name}>"),
        signed("", dashes=f"-- <{name}><br></{name}>Refund<br>"),
        f"{signed('')}<{name} value='Now'>",  # it may show words that are not read, as a field does
    ):
        assert not goes(html)


PLAIN_LOOKS = [
    *(
        'style="color: #1e4c5f"',
        'style="COLOR : #1E4C5F ;; "',
        "style=color:rgb(9,9,9)",
        'style=""',
    ),
    *('style="background-color: rgb(255, 255, 255)"', "style", "style='font-size: 8.0px'"),
    *('style="font-size: 13px"', 'style="font-size: 23.9px"', "style='font-size: 6pt'"),
    *('style="font-size:17.5pt"', 'class="a"\n\tid="b"\n', 'style="white-space:pre;margin:0"'),
    *('style="font-size: x-small"', 'style="font-size: small"', 'style="font-size: medium"'),
    *('style="font-size: large"', 'style="font-size: x-large"', 'style="font-weight: bold"'),
    *('style="font-weight: 700; font-style: italic"', 'style="margin: 0px; padding: 0"'),
    *('style="margin: 0 0px 0 0; padding-left: 0px"', 'style="margin-top:0;margin-right:0"'),
    *('style="margin-bottom: 0"', 'style="font-family: Open Sans,Arial , \n  sans-serif"'),
    *("style=\"font-family: 'Open Sans', serif\"", "style='font-family: \"Open Sans\"'"),
    *('style="font-family: &quot;Open Sans&quot;"', 'style="font-family: &#39;Open Sans&#39;"'),
    *('style="word-wrap: break-word"', 'style="overflow-wrap: break-word"'),
    *('style="line-break: after-white-space"', 'style="-webkit-line-break: after-white-space"'),
    *('style="-webkit-nbsp-mode: space"', 'style="white-space: pre-wrap"', "class='a &gt; b' id=a"),
    *("dir=ltr DATA-A", 'clear="all" color=red cols="72" face="Arial"', "type=cite target=_blank"),
    *('href="mailto:ana@example.com?a=b&amp;c=d"', 'data-style="display: none"', 'xml:lang="es"'),
    *("charset=utf-8 content='text/html; charset=utf-8' http-equiv=\"Content-Type\"",),
]


@pytest.mark.parametrize("looks", PLAIN_LOOKS)
def test_a_signature_may_have_looks_that_leave_its_lines_where_they_are(looks: str) -> None:
    under = f"<div {looks}>Ana <b {looks}\n>Lima</b><br></div><pre {looks}>\n555</pre>"
    dashes = f"<p {looks}><font {looks}>-- </font></p>"
    assert goes(f"<div {looks}><!-- a > b --></div>{signed(under, dashes=dashes)}")


# What moves words in a browser, gives them lines of their own, hides them or draws them on others;
# what says a plain thing in a way that is not read; and what nobody has named.
OTHER_LOOKS = [
    *(
        'style="display: block"',
        "style='color: #112233;DISPLAY : inline-block'",
        'style="float:left"',
    ),
    *("style=position:absolute", 'style="position: relative; top: 1em"', 'style="all: inherit"'),
    *('style="columns: 2"', 'style="writing-mode: vertical-rl"', 'style="transform: scale(2)"'),
    *('style="visibility: hidden"', 'style="opacity: 0"', 'style="tab-size: 900"', "hidden"),
    *('style="color: transparent"', 'style="color: rgba(0, 0, 0, 0)"', 'style="color:var(--a)"'),
    *('style="color: rgb(0 0 0 / 0)"', 'style="color: #0000"', 'style="color: #ffffff00"'),
    *('style="color: rgb(0, 0, 0, 0)"', 'style="color: rgb(0, 0)"', "http-equiv=refresh"),
    *('style="font-size: 0"', 'style="font-size: 7.9px"', 'style="font-size: 24px"'),
    *('style="font-size: 5.9pt"', 'style="font-size: 18pt"', 'style="font-size: 99px"'),
    *('style="font-size: 180px"', 'style="font-size: 9in"', 'style="font-size: 1.1em"'),
    *('style="font-size: 200%"', 'style="font-size: xx-large"', 'style="font-size: larger"'),
    *('style="font-size: 1e2px"', 'style="font: 25px Arial"', 'style="font:0/0 a"', "size=6"),
    *('style="line-height: 0"', 'style="line-height: 3"', 'style="letter-spacing: .5px"'),
    *('style="margin: 1px"', 'style="margin: 0 1px"', 'style="margin-top: -1em"'),
    *('style="margin: 0 0 0 .8ex"', 'style="margin: 0.5em"', 'style="margin: 0 auto"'),
    *('style="padding: 0 45%"', 'style="padding-left: 9px"', 'style="margin-block: 9em"'),
    *('style="border: 0"', 'style="border-left: 95vw solid"', 'style="text-indent: -99em"'),
    *('style="height: 0"', 'style="width: 60px"', 'style="max-width:9em"', "width=60", "height=1"),
    *('style="text-align: right"', "align=right", "nowrap", "wrap", 'popover="manual"', "border=9"),
    *('style="vertical-align: 1em"', 'style="zoom: 9"', 'style="content: url(x)"', "hspace=9"),
    *('style="word-break: break-all"', 'style="white-space: normal"', 'style="white-space: a"'),
    *('style="white-space: nowrap"', 'style="white-space-collapse: preserve"'),
    *('style="white-space: pre-wrap; white-space: normal"', 'style="white-space: pre !important"'),
    *(r'style="d\69splay: block"', 'style="display&#58;block"', 'style="color: #112233 /* a */"'),
    *('style="--a: 1"', 'style="unnamed: 1"', "unnamed=1", 'style="color"', 'style="color: #11"'),
    *(
        'style = "color: #112233"',
        'class="a"id="a"',
        "class=a\fb",
        "class='\u212a'",
        "class=a class=b",
    ),
    *("style=\"font-family: 'a\nb'\"", "style='font-family: \"a\nb\"'", 'style="font-family: \'a"'),
    *('style="font-family: a"b"', 'style="font-weight: (700"', "contenteditable"),
]


@pytest.mark.parametrize("looks", OTHER_LOOKS)
def test_no_signature_is_known_where_words_may_be_moved(looks: str) -> None:
    for html in (
        signed(f"<p>Kitchen<span {looks}>Sink</span></p>"),
        signed(f"<p {looks}>Kitchen<b>Sink</b></p>"),
        signed("", dashes=f"<div {looks}><b>Refund</b><div>-- </div></div>"),
        signed("", dashes=f"<b {looks}>Refund</b><div>-- </div>"),
    ):
        assert not goes(html)


@pytest.mark.parametrize(
    ("size", "plain"), [(0, False), (1, True), (4, True), (5, False), (40, False)]
)
def test_the_letters_of_a_signature_have_a_usual_size(size: int, plain: bool) -> None:
    assert goes(signed(f"<p><font size={size}>Ana Lima</font></p>")) is plain
    assert not goes(signed(f"<p><span size={size}>Ana Lima</span></p>"))


@pytest.mark.parametrize(
    "words",
    [
        "<div>-- <br>Kitchen</div></div>Sink",  # an end tag of nothing that is open
        "<div>-- </div><p>Kitchen<b>Sink</p></b>",
        "<div>-- </div><p>Kitchen<br>Sink</br>Hall</p>",
        "<div>-- </div>Kitchen</meta>Sink",
        "<div>-- </div>Kitchen<b/>Sink",  # it is open: nothing closes itself
        "<div>-- </div><pre/>Kitchen\nSink</pre>",
        "Refund</div>-- <br>",
        "<div><b>Refund</div></b>-- <br>",
        '<p style="white-space: pre">Refund<div>-- \nKitchen</div></p>',  # the "div" ends the "p"
        '<p style="white-space: pre">Refund<b><p>-- \nKitchen</p></b></p>',
        '<a style="white-space: pre">Refund<br><a>-- \nKitchen</a></a>',
        '<a style="white-space: pre">Refund<br><b><a>-- \nKitchen</a></b></a>',
        # An end tag that comes later may take the "div" out of the "span".
        '<span style="white-space: pre">Refund<div>-- \nKitchen</div></span>',
        "<pre><font><b>Refund<p>-- \nKitchen</p></b></font></pre>",
        '<p style="margin: 0" style="white-space: pre">-- \nKitchen</p>',  # the first one counts
        '<p style="white-space:\vpre">-- \nKitchen</p>',  # no space, for a style
        '<div>-- </div><p class=a\fstyle="white-space: pre">Kitchen\nSink</p>',  # two attributes
        "<div>-- </div><p>Kitchen < Sink</p>",
        "<div>-- </div><pre>Kitchen<![CDATA[ a >\nSink ]]></pre>",
        "<![CDATA[ a > Refund ]]>-- <br>",
        "<div>-- </div>" + "<b>" * 100 + "Kitchen" + "</b>" * 100,
    ],
)
def test_no_signature_is_known_where_tags_are_not_read_as_they_are_written(words: str) -> None:
    """A browser leaves out the end tag of what is not open, and ends an element where another one
    may not be in it: what is under it has not its looks. Of many, it opens some only."""
    assert not goes(signed("", dashes=words))


def test_a_signature_is_known_in_a_whole_document() -> None:
    html = (
        '<!DOCTYPE html>\r\n<html xmlns:o="urn:a">\r\n<head>\r\n<meta http-equiv="Content-Type" '
        'content="text/html; charset=utf-8">\r\n</head>\r\n<body dir="ltr" style="word-wrap: '
        f'break-word;">\r\n{signed("<!--[if mso]><p><![endif]--><div>Ana Lima</div>")}\r\n'
    )
    quote = f"<p>{entities.escape(GMAIL)}</p><table><tr><td>{OURS}</table>"
    for end in ("</body>\r\n</html>\r\n", "", "<!-- a", "<!-- --></body>", quote):
        assert goes(f"{html}{end}"), end
    assert not goes(f"{html}<div")  # a mail that ends in a tag
    assert not goes(html.replace("break-word;", "break-word; white-space: pre-line"))
    most = f"{'<b>' * 99}Ana Lima{'</b>' * 99}"
    assert goes(signed(most))


@pytest.mark.parametrize(
    ("markup", "kept"),
    [
        ("<pre>-- \nKitchen</pre>", None),
        ("<pre>\r\n-- \r\nKitchen</pre>", None),
        ("<pre><i>-- </i>\nKitchen</pre>", None),
        ('<div style="white-space: pre-line; margin: 0"><b><i>-- \nSink</i></b></div>', None),
        ("<div>-- \r\n</div>\r\n<div>Kitchen</div>", None),
        ("<div>\r\n  <b>\n\t-- \n  </b>\n  <br>\n  Kitchen</div>", None),
        ("<p> Log<br>-- <br>Kitchen</p>", "Log"),
        ("<div> <b> </b><p>-- </p>Kitchen</div>", None),
        ('<pre>Log</pre><b style="white-space: pre">-- \nKitchen</b>', "Log"),
        ("<pre>Log<br>-- \nKitchen</pre>", "Log"),
        ("<p>-- \nKitchen</p>", "-- Kitchen\n\nPlease send it."),  # it shows as a space
        ("<pre>Log</pre><p>-- \nSink</p>", "Log\n\n-- Sink\n\nPlease send it."),
        ('<p><b style="white-space: pre"></b>-- \nSink</p>', "-- Sink\n\nPlease send it."),
        # The line that it was read in has more before it.
        ("<pre>Log\n-- \nSink</pre>", "Log -- Sink\n\nPlease send it."),
        ("<pre> -- \nSink</pre>", "-- Sink\n\nPlease send it."),
        ("<pre>\t-- \nSink</pre>", "-- Sink\n\nPlease send it."),
    ],
    ids=[
        *("pre", "pre_with_line_breaks", "in_an_element", "style_above_it", "after_the_space"),
        *("around_it", "with_a_space_on_the_line_above", "with_a_space_above_its_block"),
        *("style", "break"),
        *("paragraph", "after_a_pre", "after_a_style", "words_before_it", "a_space", "a_tab"),
    ],
)
def test_a_line_break_of_the_source_ends_a_delimiter_where_it_shows(
    markup: str, kept: str | None
) -> None:
    body = body_of(None, f"<div>It leaks.</div>{markup}<p>Please send it.</p>")
    assert body == "\n\n".join(filter(None, ["It leaks.", kept]))


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("--", "--"),
        ("\r\n--\r\n", "--"),  # the source's line breaks are no space of the delimiter
        ("--\n<br>", "--"),
        ("--\n  ", "--"),
        ("-- Ana", "-- Ana"),
        ("--\nAna", "-- Ana"),
        ("Ana -- ", "Ana --"),
        ("Ana <b>-- </b>", "Ana --"),
        ("--- ", "---"),
        ("- - ", "- -"),
        ("&mdash; ", "\u2014"),
        # The delimiter, but not alone on its line: where the source goes on to its next line, the
        # mail shows a space.
        ("-- \nAna is in", "-- Ana is in"),
        ("-- \r\nAna is in", "-- Ana is in"),
        ("-- \rAna is in", "-- Ana is in"),
        ("--&nbsp;\nAna is in", "-- Ana is in"),
        ("-- \r\n  <strong>Ana</strong> is in", "-- Ana is in"),
        ("<span>-- </span>\n<span>Ana is in</span>", "-- Ana is in"),
        ('-- <img src="cid:leak">', "--"),
        # The delimiter has one space, which is after the dashes, and no other one shows or hides.
        (" -- ", "--"),
        ("--  ", "--"),
        ("--\t", "--"),
        (" <b>--</b> ", "--"),
        ("<b> </b>-- ", "--"),
        ("-- <b> </b>", "--"),
        ("<br> -- ", "--"),
        ("--&nbsp; ", "--"),
        ("--&nbsp;&nbsp;", "--"),
        ("-- &nbsp;", "--"),
        ("<b style='white-space: pre'>--  </b>", "--"),
        ("<b style='white-space: pre'>--\t</b>", "--"),
        ("-- \u200b", "-- \u200b"),
    ],
)
def test_a_line_that_a_person_draws_in_an_html_mail_stays(line: str, shown: str) -> None:
    kept = kept_of(None, f"<p>It leaks.</p><p>{line}</p><p>Call me.</p>")
    body = f"It leaks.\n\n{shown}\n\nCall me."
    assert kept == MessageText(body=body, truncated=False, own=True)


# What is taken out of a text, may end a line in it, or is nothing for `html.unescape`.
ODD_CHARACTERS = [
    *("\x01", "\v", "\f", "\x1c", "\x7f", "\x85", "\x9f", "\ud800", "\u2028", "\u2029", "\u202e"),
    *("\u2066", "\ufeff", "&#1;", "&#x1F;", "&#12;", "&#13;", "&#127", "&#8232;", "&#x2029;"),
    *("&#65279;", "&#xFFFF;", "&#X1fffe;", "&#0000000065;", "&#99999999999;"),
]


@pytest.mark.parametrize("sign", ODD_CHARACTERS, ids=ascii)
def test_no_signature_is_known_with_a_character_that_may_be_a_line_or_nothing(sign: str) -> None:
    for html in (
        signed(f"<p>Kitchen{sign}Sink</p>"),
        signed(f"<p>{sign}</p>"),
        signed("", dashes=f"<p>-- {sign}</p>"),
        signed("", dashes=f"<p>{sign}-- </p>"),
        f"<p>{sign}</p>{signed('')}",
    ):
        assert not goes(html)


def test_a_signature_may_have_any_other_sign() -> None:
    name = "Ana&nbsp;Lima &amp; Sons &#174; &#xe9;&eacute; &#65; <b>&lt;3</b>"
    others = "\u200d\u00ad caf\u00e9 \U0001f600 &Tab;305&#8209;555&#8211;0100 -- 9 a.m."
    assert goes(signed(f"<p>{name}</p><p>{others}</p>"))


@pytest.mark.parametrize(
    "line",
    [
        *("-- since 1999 --", "---- ", "-", "--2", "T: 305-555-0100", "E: ana@example.com"),
        *("Hours: [Mon-Fri @9-5]", "Write: [ana@example.com or call]", "Original parts, 1999"),
    ],
)
def test_a_line_of_a_signature_may_have_dashes_or_an_address(line: str) -> None:
    assert goes(signed(f"<div>Ana Lima &lt;ana@example.com&gt;</div><div>{line}</div>"))


@pytest.mark.parametrize(
    ("under", "kept"),
    [
        # Another one under it: the signature is under the last one, as in a text part.
        ("<div>-- </div><div>Ana Lima</div>", "Since Monday."),
        # One that may be a delimiter, and is not known to be one: all stays.
        ("<div>--</div><div>Ana Lima</div>", "Since Monday.\n\n--\n\nAna Lima"),
        ("<pre> -- \nAna Lima</pre>", "Since Monday.\n\n-- Ana Lima"),
        ("<table><tr><td>-- <br>Ana Lima</td></tr></table>", "Since Monday.\n\n--\nAna Lima"),
        ("<ul><li>-- </li></ul><div>Ana Lima</div>", "Since Monday.\n\n--\n\nAna Lima"),
        ('<div>-- <img src="cid:a"></div><div>Ana</div>', "Since Monday.\n\n--\n\nAna"),
        ("<pre>Since then.\n-- \nAna Lima</pre>", "Since Monday.\n\nSince then. -- Ana Lima"),
    ],
    ids=[
        *("a_delimiter", "without_its_space", "indented", "in_a_cell", "in_an_item"),
        *("before_a_picture", "inside_a_pre"),
    ],
)
def test_only_the_last_of_two_delimiters_may_open_the_signature(under: str, kept: str) -> None:
    body = body_of(None, f"<div>It leaks.</div><div>-- </div><div>Since Monday.</div>{under}")
    assert body == f"It leaks.\n\n--\n\n{kept}"


@pytest.mark.parametrize("name", ["button", "select", "textarea"])
def test_two_dashes_in_a_field_are_what_it_says(name: str) -> None:
    html = f"<p>It leaks.</p><p><{name}><option>-- </option></{name}></p><p>Please send it.</p>"
    assert body_of(None, html) == "It leaks.\n\n--\n\nPlease send it."


@pytest.mark.parametrize("name", ["table", "tr", "td", "th", "ul", "ol", "li", "dl", "dt", "dd"])
def test_two_dashes_in_a_table_or_a_list_are_no_signature(name: str) -> None:
    """Whatever ends their line: the element, one inside it, or a break."""
    dashes = (
        "--&nbsp;",
        "-- <br>",
        "<p>--&nbsp;</p>",
        "<div><div>-- </div></div>",
        "<pre>-- \n</pre>",
    )
    for value in dashes:
        html = f"<p>I was charged twice.</p><{name}>{value}</{name}><p>Please send it.</p>"
        assert body_of(None, html) == "I was charged twice.\n\n--\n\nPlease send it.", value


@pytest.mark.parametrize(
    "markup",
    [
        "<table><tr><td>Refund</td><td><p>--&nbsp;</p></td></tr></table>",
        "<table><tr><th>Refund</th><th><div>-- </div></th></tr></table>",
        "<table><tr><td>Refund</td><td>--&nbsp;<br></td></tr></table>",
        "<table><tr><td>Refund<td><p>-- </table>",  # end tags that may be left out
        "<table><tr><td>Refund</td></tr></td></tr><tr><td><p>-- </p></td></tr></table>",
        "<table><tr><td>Refund<table><tr><td></td></tr></table><p>-- </p></td></tr></table>",
        "<ul><li>Refund<ul><li></li></ul><p>-- </p></li></ul>",
    ],
    ids=[
        *("block_in_a_cell", "block_in_a_header_cell", "break_in_a_cell", "no_end_tags"),
        *("end_tags_too_many", "after_a_table_in_a_cell", "after_a_list_in_an_item"),
    ],
)
def test_what_is_under_a_table_or_a_list_with_two_dashes_in_it_stays(markup: str) -> None:
    html = f"<p>I was charged twice.</p>{markup}<p>Please send it.</p>"
    assert body_of(None, html) == "I was charged twice.\n\nRefund\n\n--\n\nPlease send it."


@pytest.mark.parametrize(
    "rest",
    [
        " " * PARSE_INPUT_MAX + "Please send it.",
        "<i></i>" * MARKUP_STEPS_MAX + "Please send it.",
        f"<!--{'-' * MARKUP_INPUT_MAX}-->Please send it.",
    ],
    ids=["characters", "tags", "markup"],
)
def test_the_lines_under_two_dashes_stay_when_the_mail_is_not_read_to_its_end(rest: str) -> None:
    """There may be more of them than a signature has."""
    words, header = "<p>It leaks.</p><p>-- </p><p>Ana Lima</p>", entities.escape(OUTLOOK)
    whole = MessageText(body="It leaks.\n\n--\n\nAna Lima", truncated=True, own=True)
    assert kept_of(None, f"{words}<p>{rest}</p>") == whole
    assert kept_of(None, f"{words}<p>{header.replace(chr(10), '<br>')}</p><p>{rest}</p>") == whole


@pytest.mark.parametrize("more", [0, 1], ids=["as_long_as_it_may_be", "longer"])
def test_a_signature_is_looked_for_in_a_mail_of_some_length(more: int) -> None:
    """Of 1,000 lines, the ones of a plain quote too, and of 50,000 characters of markup."""
    signature, opening = "<div>-- </div><div>Ana Lima</div>", f"<p>{entities.escape(GMAIL)}</p>"
    words = "<p class=''>It leaks.</p>"
    room = "a" * (50_000 + more - len(words + signature))
    for html in (
        f"{words.replace("''", f"'{room}'")}{signature}",
        f"{words.replace("''", f"'{room[9_000:]}'")}{signature}{' ' * 9_000}",
        # The line above a quoted mail ends just in time, and what is under it is not looked at.
        f"{words.replace("''", f"'{room[len(opening) :]}'")}{signature}{opening}<hr>{OURS}",
        f"{'<div>a</div>' * (998 + more)}{signature}",
        f"{words}{signature}{opening}<blockquote>{'<br>' * (996 + more)}</blockquote>",
    ):
        assert ("Ana Lima" in (body_of(None, html) or "")) is bool(more)


@pytest.mark.parametrize("lines", ["<br>", "<div>a</div>", "\n", "a\n"])
def test_few_lines_are_read_of_a_mail_that_has_too_many_for_a_signature(lines: str) -> None:
    """Also where they are all of one text."""
    shown, _ = inbound_text._shown_lines(f"<pre>{lines * 4_000}</pre>")
    assert 1_000 < len(shown.lines) < 1_010


def test_a_signature_goes_only_from_the_end_of_what_is_kept() -> None:
    signature = "<p>-- </p><p>Ana Lima</p>"
    # The same one ends the mail of another person, which stays.
    quoted = f"<p>{entities.escape(LUIS_WROTE)}</p><p>I will not come back.</p>"
    assert body_of(None, f"<p>He says:</p>{signature}{quoted}{signature}") == (
        f"He says:\n\n--\n\nAna Lima\n\n{LUIS_WROTE}\n\nI will not come back.\n\n--\n\nAna Lima"
    )
    # A part of it was taken out, as the name of a picture: other words do not go in its place.
    html = "<p>It leaks.</p><div>[image: a sink<br>-- <br>in a kitchen]</div><p>Please send it.</p>"
    assert body_of(None, html) == "It leaks.\n\nPlease send it."


@pytest.mark.parametrize(("lines", "short"), [(11, True), (12, False)])
def test_the_line_that_a_phone_adds_is_one_of_the_signatures(lines: int, short: bool) -> None:
    """As in a text part, where it is the last one of the thirteen that are looked at."""
    html = f"<div>-- </div>{'<div>line</div>' * lines}<div>Sent from my iPhone</div>"
    kept = kept_of(None, f"<div>It leaks.</div>{html}")
    assert kept == kept_of("It leaks.\n\n-- \n" + "line\n" * lines + "Sent from my iPhone")
    assert (kept == SEEN_WHOLE) is short
    # In a `pre` it is read on the line of the others; and above the dashes it goes too.
    words = "line\n" * lines
    body = body_of(None, f"<p>It leaks.</p><pre>-- \n{words}Sent from my iPhone</pre>")
    assert (body == "It leaks.") is short
    assert body_of(None, "<p>It leaks.</p>Sent from my iPhone<div>-- </div>Ana") == "It leaks."


@pytest.mark.parametrize("signature", SIGNATURES, ids=SIGNATURE_IDS)
def test_a_signature_goes_with_the_quote_under_it(signature: str) -> None:
    """Whatever the quoted mail is made of, but for what is for the whole mail, as a style sheet."""
    opening = entities.escape(GMAIL)
    header = entities.escape(OUTLOOK).replace("\n", "<br>\r\n")
    for quote in (
        f"<p>{opening}</p><blockquote><p>{OURS}</p></blockquote>",
        f"<p>{opening.replace(' &lt;', '<br>&lt;')}</p><blockquote>{OURS}</blockquote>",
        f'<p>{opening}</p><blockquote style="margin: 9px"><table><tr><td>{OURS}</table>',
        # Thunderbird's shows no address: the block after it tells what it is.
        f"<p>On 12/23/2026 10:00 AM, John Got It wrote:</p><blockquote cite=a>{OURS}</blockquote>",
        f'<blockquote type="cite"><div>{opening}</div><p>{OURS}</p></blockquote>',
        f"<p>{header}</p><hr><ul><li>{OURS}</li></ul>",
        f"<p>{header}</p><p>{OURS}</p>{signature}",
        "<p>-------- Original message --------</p><p>Date: 12/23/26 10:00 AM<br>To: Ana Lima<br>"
        f"From: John Got It</p><p><br></p><p>{OURS}</p>",  # the blank line ends the name
    ):
        assert body_of(None, f"<p>Works now</p>{signature}{quote}") == "Works now", quote


def test_a_signature_under_a_quoted_mail_stays_and_so_does_the_quote() -> None:
    """It is not looked for there: what is under a quote may be the person's answer."""
    quote = f"<p>{entities.escape(GMAIL)}</p><blockquote><p>{OURS}</p></blockquote>"
    for signature, shown in SIGNATURES.items():
        body = body_of(None, f"<p>Works now</p>{quote}{signature}")
        assert body == f"Works now\n\n{GMAIL}\n\n> {OURS}\n\n{shown}"


@pytest.mark.parametrize(
    "mail",
    [
        f"<p>{entities.escape(LUIS_WROTE)}</p>",
        "<p>Von: Luis Perez &lt;luis@plumbing.example&gt;</p>",
        "<p>Luis Perez wrote:</p>",
        f"<p>{entities.escape(LUIS_WROTE)} Hello.</p>",
        "<p>From: Luis Perez</p>",
        "<p>---------- Forwarded message ---------</p>",
        "<p>-----Original Message-----</p><p>Von: Luis Perez</p>",
        "<p>Von: Luis Perez [mailto:luis@plumbing.example]</p>",
        "<p>&gt; Hello.</p>",
        "<blockquote>Hello.</blockquote>",
        '<blockquote style="margin: 9px">Hello.</blockquote>',
        "<table><tr><td>From:<td>Luis Perez<tr><td>Sent:<td>Monday, 9:00 AM</table>",
        f"<p>{entities.escape(LUIS_WROTE)}</p><blockquote>Hello.<p>-- </p></blockquote>",
        f"<p>{entities.escape(GMAIL)}</p><blockquote>{OURS}</blockquote><p>Yes.</p>",
    ],
    ids=[
        *("another_person", "another_language", "no_date", "words_on_the_line_of_the_opening"),
        *("a_header_of_one_line", "passed_on", "original", "another_way_to_show_an_address"),
        *("marked", "in_a_block", "in_a_block_with_room"),
        *("header_in_a_table", "signed_in_a_block", "ours_with_an_answer_in_it"),
    ],
)
def test_a_quoted_mail_that_stays_leaves_the_signature_too(mail: str) -> None:
    """Under a signature its words would go too; above one, the signature may be its author's."""
    signature = "<p>-- </p><p>Ana Lima</p>"
    for words in (f"{signature}{mail}", f"{mail}{signature}"):
        html = f"<p>He says:</p>{words}<p>I will not come back.</p>"
        body = body_of(None, html) or ""
        assert body == as_read(html)
        assert "Ana Lima" in body
        assert body.endswith("I will not come back.")


@pytest.mark.parametrize(
    "sheet",
    [
        "<style>b{display:block}</style>",
        '<LINK rel="stylesheet" href="x">',
        '<template shadowrootmode="open"><b style="display:flex"><slot></slot></b></template>',
        '<body style="white-space: pre-line">',  # what a second one says is for the first
        '<html style="display: flex">',
    ],
    ids=["style", "link", "template", "body", "html"],
)
def test_what_is_for_the_whole_mail_leaves_no_signature_in_it(sheet: str) -> None:
    """Also when it stands in the quoted mail, which goes."""
    words = signed("<p>Kitchen\n<b>Sink</b></p>")
    quote = f"<p>{entities.escape(GMAIL)}</p><blockquote>{OURS}{{}}</blockquote>"
    assert goes(f"{words}{quote.format('')}")
    far = f"<i class='{'a' * 50_000}'></i>{sheet}"  # past what is read for a signature
    for under in ("", quote.format(""), quote.format(sheet), quote.format(far)):
        for html in (f"{sheet}{words}{under}", f"{words}{under}{sheet}"):
            assert not goes(html)
        assert goes(f"{words}{under}") is (sheet not in under)


@pytest.mark.parametrize(
    ("says", "plain"),
    [
        ('http-equiv="Content-Type" content="text/html; charset=utf-8"', True),
        ("""http-equiv="Content-Security-Policy" content="style-src 'none'\"""", False),
        ("""content="default-src 'none'" HTTP-EQUIV=content-security-policy""", False),
    ],
    ids=["type", "policy", "policy_in_another_order"],
)
def test_no_signature_is_known_where_a_policy_may_take_the_styles_away(
    says: str, plain: bool
) -> None:
    """Without its style, the dashes and the words under them are one line."""
    dashes = '<p style="white-space: pre">-- \nAna Lima</p>'
    assert goes(f"<html><head><meta {says}></head><body>{signed('', dashes=dashes)}") is plain


@pytest.mark.parametrize(
    ("line", "ended"),
    [
        ("<div>{}</div>", True),
        ("{}<br>", True),
        ("<div>{}</div> that you come at nine.", True),
        ("<div>{} that you come at nine.</div>", False),
        # A browser leaves out the end tag of what is not open, and does what a style says.
        ("{}</div> that you come at nine.", False),
        ('{}<br style="display: none"> that you come at nine.', False),
        ('{}<div style="display: inline"> that you come at nine.</div>', False),
        ('{}<blockquote style="display: inline"> that you come at nine.</blockquote>', False),
    ],
)
def test_the_line_above_a_quoted_mail_is_known_where_it_has_ended(line: str, ended: bool) -> None:
    """If it may go on, it may be a sentence: then the words above it are no signature."""
    opening = line.format(entities.escape(GMAIL))
    html = f"<p>It leaks.</p><div>-- </div><div>As I read</div>{opening}"
    assert body_of(None, html) == ("It leaks." if ended else as_read(html))
    assert "As I read" in (as_read(html) or "")


@pytest.mark.parametrize("words", ["My answers are below.", "Mis respuestas est\u00e1n abajo:"])
def test_the_answer_that_is_below_is_no_signature(words: str) -> None:
    quote = f"<p>{entities.escape(GMAIL)}</p><blockquote>{OURS}</blockquote>"
    for html in (
        f"<p>{words}</p><div>-- </div><p>It leaks.</p>",
        f"<p>{words}</p><div>-- </div><p>It leaks.</p>{quote}",
    ):
        body = body_of(None, html) or ""
        assert body == as_read(html)
        assert "It leaks." in body
    # Here the signature says it, or the quoted mail does.
    for html in (f"<p>{words}</p>", f"<p>Ana Lima</p>{quote.replace(OURS, words)}"):
        assert goes(f"<p>It leaks.</p><div>-- </div>{html}")


@pytest.mark.parametrize(
    "mark",
    [
        *('class="gmail_signature" dir="ltr"', "class=moz-signature", 'id="AppleMailSignature"'),
        *("ID=Signature", "class='a ms-outlook-mobile-Signature b'", 'class="bloop_sign"'),
        *('data-smartmail="gmail_signature"', 'data-marker="__SIG_PRE__"', "id=_rc_sig"),
        *('data-sigid="123" id="Zm-_Id_-Sgn"', "class='signatureBlock'"),
    ],
)
def test_words_out_of_what_an_app_calls_a_signature_are_no_part_of_it(mark: str) -> None:
    """The person typed them, under it or between it and the dashes."""
    opening, earlier = entities.escape(GMAIL), f"<div {mark}>-- <br>The team</div>"
    quote = f"<p>{opening}</p><blockquote>{OURS}{earlier}</blockquote>"
    for signature in (
        f"<div {mark}>-- <br>{{}}<b>Ana <i>Lima</i></b></div>",
        f"<div>-- </div>{{}}<div {mark}><div>Ana Lima</div>\n</div>",
        f"<span {mark}>-- </span><br>{{}}<div {mark}>Ana Lima</div>",
        f"<div><p {mark}>-- </p>{{}}<p><span {mark}>Ana Lima</span>\n</p></div>",
    ):
        for blank in ("", "<br>", "\n<div>&nbsp;<br></div>\n<p></p>"):
            for end in ("", quote):
                assert goes(f"<p>It leaks.</p>{signature.format(blank)}{blank}{end}")
        for html in (
            f"{signature.format('')} Please send it.",
            f"{signature.format('')}<br><p>Please send it.</p>",
            f"{signature.format('')}<p>Please send it.</p>{quote}",
            f"{signature.format('</div><div>Please send it.</div><div>')}",
            f"{signature.format('</div><div>Please send it.</div><div>')}{quote}",
        ):
            whole = f"<p>It leaks.</p><div>{html}</div>"
            assert "send it" in (as_read(whole) or "")
            assert body_of(None, whole) == as_read(whole), html
    # The app's own may stand anywhere: above the dashes, in the quoted mail, or under it.
    words, table = "<div>-- </div><p>Please send it.</p>", f"<table><tr><td>{OURS}</table>"
    for html in (
        f"<p>It leaks.</p><p {mark}>Ana Lima</p>{words}",
        f"<p>It leaks.</p><p {mark}><br></p>{words}",
        f"<p>It leaks.</p>{words}{quote}",
        f"<p>It leaks.</p>{words}<p>{opening}</p>{table}<p {mark}>Ana Lima</p>",
    ):
        assert "send it" in (as_read(html) or "")
        assert body_of(None, html) == as_read(html), html


@pytest.mark.parametrize(
    "under",
    [
        '<p><a class="a" href="https://example.com/signature">Ana Lima</a></p>',
        '<p class="design" id="signal" data-a="assigned">Ana Lima</p>',
        "<p>The signature of Ana Lima</p>",
        "<p class='a'>Ana</p> class='<b>signature</b>'",
    ],
    ids=["a_link", "other_words", "a_text", "a_value_that_ended"],
)
def test_only_the_mark_of_an_app_tells_what_its_signature_is(under: str) -> None:
    assert goes(signed(under))


@pytest.mark.parametrize("space", ["\r", "\f", "\x1f", "\x85", "\u2028", "\u2029"])
def test_a_space_that_cannot_be_stored_never_joins_its_sides_in_html(space: str) -> None:
    html = f"<p>Order 12{space}34 Main St</p><pre>Order 12{space}34 Main St</pre>"
    assert body_of(None, html) == "Order 12 34 Main St\n\nOrder 12 34 Main St"


# Each is read to its end for its text, and gives a part of the reader of signatures much to do.
LONG_SIGNATURES = {
    "a_long_word": "w" * 190_000,
    "a_long_line": "w " * 95_000,
    "no_break_spaces": "\xa0" * 190_000,
    "tabs": "<pre>" + "\t" * 190_000 + "</pre>",
    "lines_of_a_pre": "<pre>" + "-- \n" * 47_000 + "</pre>",
    "lines_in_open_elements": "<b>" * 97 + "<pre>" + "\n" * 190_000 + "</pre>",
    "delimiters": "<div>-- </div>" * 24_000,
    "breaks": "<br>" * 48_000,
    "elements": "<i></i>" * 24_000,
    "open_elements": "<b>" * 24_000 + "</b>" * 24_000,
    "almost_opening_lines": f"<div>On {'1 ' * 95}</div>" * 990,
    "almost_headers": "<div>From: a<br>Date: b</div>" * 490,
    "almost_addresses": "<p>a: " + "&lt;a@" * 30_000 + "</p>",
    "references": "<p>" + "&#65;" * 38_000 + "</p>",
    "blanks_in_the_name_of_a_font": f"<p style='font-family: a{' ' * 100_000}!'></p>",
    "blanks_in_a_quoted_name": f"<p style='font-family: \"a{' ' * 100_000}'></p>",
    "names_of_fonts": f"<p style='font-family: {'a, ' * 100_000}'></p>",
    "margins": f"<p style='margin: {'0 ' * 100_000}!'></p>",
    "a_long_color": f"<p style='color: rgb({'0, ' * 100_000}'></p>",
    "styles": f"<p style='{'color: #112233;' * 100_000}'></p>",
    "attributes": "<p" + "".join(f" a-{number}=b" for number in range(100_000)) + "></p>",
    "blanks_in_a_tag": "<p" + " " * 1_000_000 + "></p>",
    "a_long_value": f"<p class='{'a' * 1_000_000}'></p>",
    "almost_marks": f"Ana<p class='{'sig9sign9' * 100_000}'></p>",
    "values_that_never_end": "Ana<p" + ' id="s' * 160_000 + "></p>",
}


@pytest.mark.parametrize("under", LONG_SIGNATURES.values(), ids=LONG_SIGNATURES)
@pytest.mark.usefixtures("far_limits")
def test_no_signature_costs_more_than_the_length_of_its_mail(under: str) -> None:
    html = f"<p>It leaks.</p><div>-- </div>{under}"
    assert not html_to_text(html)[1]
    started = time.perf_counter()
    kept_of(None, html)
    assert time.perf_counter() - started < LINEAR_SECONDS


# --- Markup ----------------------------------------------------------------------------------


# Each has a ">" that ends no tag, for it is in a value.
SIGNS_IN_A_VALUE = {
    "double_quotes": '<img alt="alto > ancho" src="cid:scan.png">',
    "single_quotes": "<img alt='alto > ancho' src='cid:scan.png'>",
    "each_quote_in_the_other": """<img alt="it's > 'a'" title='say "b" > "c"'>""",
    "spaces_around_the_equals_sign": '<img alt \n=\t "alto > ancho" >',
    "on_many_lines": '<img\r\nalt="alto\n>\nancho"\r\nsrc="cid:scan.png"\f/>',
    "after_an_unquoted_value": '<img src=cid:scan.png alt="alto > ancho">',
    "after_a_name_alone": '<img hidden alt="alto > ancho">',
    "nothing_between_two_attributes": '<a href="a>b"title="c>d"/class="e>f">',
    "markup": '<img alt="</p><b>x</b> <!-- --> ]]> </style>">',
    "references_to_quotes": '<img alt="&quot;alto&quot; > &#34;ancho&#34;">',
    "upper_case": '<IMG ALT="alto > ancho">',
    "names_with_a_colon": '<v:imagedata src="cid:scan.png" o:title="alto > ancho"/>',
    "an_end_tag": '</span title="alto > ancho">',
    "an_empty_value_first": """<img src="" longdesc='' alt="alto > ancho">""",
}


@pytest.mark.parametrize("tag", SIGNS_IN_A_VALUE.values(), ids=SIGNS_IN_A_VALUE.keys())
def test_a_sign_in_an_attributes_value_ends_no_tag(tag: str) -> None:
    """What a person's photo is called, what a link says: attributes, which no reader sees."""
    assert shown_of(f"Ya {tag}llegó.") == "Ya llegó."
    assert body_of(None, f"<p>Gracias, ya llegó. 🙂</p>{tag}") == "Gracias, ya llegó. 🙂"
    assert kept_of(None, f"<div>{tag}</div>") is None


@pytest.mark.parametrize("space", ["\t", "\n", "\f", "\r", " "])
def test_every_white_space_of_html_ends_a_name_and_stands_around_an_equals_sign(space: str) -> None:
    tag = f"<p{space}title{space}={space}'alto > ancho'{space}class=x{space}>"
    assert shown_of(f"Hi{tag}there") == "Hi\nthere"
    assert shown_of(f"<style{space}>a</style{space}>Hi") == "Hi"


def test_no_value_of_an_attribute_is_ever_shown() -> None:
    chosen = random.Random(878)  # noqa: S311 - reproducible test data, not secrets
    pieces = [
        ">",
        "<",
        "=",
        "/",
        " ",
        "\n",
        "-->",
        "<!--",
        "]]>",
        "</style>",
        "<p>",
        "&gt;",
        "&",
        "b",
    ]
    for quote, other in (('"', "'"), ("'", '"')):
        for _ in range(2_000):
            value = "".join(chosen.choices([*pieces, other], k=chosen.randint(0, 9)))
            markup = f"Ya <img alt={quote}{value}{quote}>llegó."
            assert shown_of(markup) == "Ya llegó.", markup


@pytest.mark.parametrize(
    "tag",
    [
        "<span don't>",  # in an attribute's name
        "<span ' title=x>",  # a name of its own
        '<img alt="6" pipe" src="x">',  # after a value, one too many
        '<img alt=6">',  # in a value that began without one
        "<img src=o'neill.png title=x>",
        '<span ="x>',  # with no name before the "="
    ],
)
def test_a_quote_that_opens_no_value_hides_no_words(tag: str) -> None:
    """Taken for the start of a value, it would take the person's words up to the next quote."""
    words = """Don't send the "other" part: it isn't mine."""
    assert shown_of(f"{tag}{words}") == words


@pytest.mark.parametrize(
    "rest",
    [
        '<img alt="alto > ancho',
        """<img alt='alto > ancho" src="cid:scan.png">""",
        "<img alt=",
        "<img alt",
        "<img",
        "</span",
        "</span title='a > b",
        "<!-- alto > ancho",
        "<!-- alto > ancho --",
        "<!doctype",
        "<?xml version='1.0'",
        "<![CDATA[alto",
        "<style>p > a{}",
        "<style>p > a{}</style",
        "<script>if (a > b) x()</scrip>",
        "<title>alto > ancho",
        '<template><p title="a > b">alto > ancho</p>',
    ],
)
def test_what_never_ends_shows_nothing(rest: str) -> None:
    """A mail cut in the middle of its markup. A mail app shows no more than this either."""
    assert body_of(None, f"<div>Hi{rest}") == "Hi"
    assert kept_of(None, rest) is None


@pytest.mark.parametrize(
    ("markup", "shown"),
    [
        # Comments: quotes mean nothing in them, and there is more than one way to end one.
        ('<!-- alto > "ancho" -->Hi', "Hi"),
        ("<!-- it's \"open -->Hi", "Hi"),
        ("<!-->Hi", "Hi"),
        ("<!--->Hi", "Hi"),
        ("<!---->Hi", "Hi"),
        ("<!-- a --!>Hi", "Hi"),
        ("<!-- a -- > b - -> c --->Hi", "Hi"),
        ("<!--!>a-->Hi", "Hi"),
        ("<!--a-->Hi<!--b-->", "Hi"),
        ("<!--\n p > a {}\r\n--\n>\n-->Hi", "Hi"),
        ("<!--[if gte mso 9]><xml><o:x>96</o:x></xml><![endif]-->Hi", "Hi"),
        ("<!--[if !mso]><!-->Hi<!--<![endif]-->", "Hi"),
        # What else starts with "<!", "<?" or "</": up to the first ">".
        ("<![if !supportLists]>Hi<![endif]>", "Hi"),
        ("<!doctype html><?xml version='1.0'?>Hi", "Hi"),
        ("<!>Hi<!-x>", "Hi"),
        ("</>Hi</ p>", "Hi"),
        ("Hi </", "Hi </"),
        # XML's own. A whole mail wrapped in one is a mail all the same.
        ("<![CDATA[alto > ancho]]>Hi", "Hi"),
        ("<![CDATA[]]>Hi", "Hi"),
        ("<![CDATA[alto > Hi", "Hi"),
        ("<![CDATA[<p>Hi</p>]]>", "Hi\n]]>"),
        # What is not shown is not markup, up to its own end tag, which may have attributes.
        ("<style>p > a{content:'<b>x</b>'}</style>Hi", "Hi"),
        ("<style>a</style title='b > c'>Hi", "Hi"),
        ("<style>a</STYLE\n>Hi", "Hi"),
        ("<style>a</style/>Hi", "Hi"),
        ("<style>a</styles>b</ style>c</sty</style>Hi", "Hi"),
        ("<style>a</\u017ftyle>b</style>Hi", "Hi"),
        ("<style title='a > b'>c</style>Hi", "Hi"),
        ("<script>if (a > b) x('<p>c</p>')</script>Hi", "Hi"),
        ("<title>a > <b>b</b></title>Hi", "Hi"),
        # A template's content is markup, and may hold another template: its own end tag ends it.
        ("<template><p>a < b</p></template>Hi", "Hi"),
        ('<template><p title="</template>">a</p><!-- </template> --></template>Hi', "Hi"),
        ("<template><style></template></style>a</template>Hi", "Hi"),
        ("<template>a<template>b</template>c</template>Hi", "Hi"),
        ("a</template>Hi", "aHi"),
        ("Hi<template><blockquote>a<p></template> there</template>!", "Hi there!"),
        # What closes itself holds nothing, as in an SVG icon: the words after it are kept.
        ("<svg><title/><path d='M0 0'/></svg>Hi", "Hi"),
        ("<head><title /></head><style type='a > b'/>Hi", "Hi"),
        ("<template/>Hi", "Hi"),
        ("<p>Hi</p><blockquote/><p>there</p>", "Hi\n\nthere"),
        ("<blockquote>Hi<blockquote/>there</blockquote>!", "> Hi\n> there\n!"),
        # An end tag with no start opens no quote.
        ("a</blockquote>Hi", "a\nHi"),
        # Its "/" is the last thing before the ">", and not the end of a value.
        ("<iframe src=https://example.com/>No frames.</iframe>Hi", "Hi"),
        ("<iframe src='a'/hidden>No frames.</iframe>Hi", "Hi"),
        ("<iframe / >No frames.</iframe>Hi", "Hi"),
        ("a</title/>Hi", "aHi"),
        ("<iframe src='a>b'>Your browser shows no frames.</iframe>Hi", "Hi"),
        ("<noembed>a</noembed><noframes>b</noframes>Hi", "Hi"),
        ("a</style>Hi", "aHi"),
        # A name is all of it.
        ("<title-bar>Hi</title-bar>", "Hi"),
        ("<style:x>Hi</style:x>", "Hi"),
        ("<p-x>Hi</p-x> there", "Hi there"),
        ("<P\nclass=x>Hi</P\n>there", "Hi\nthere"),
        ("<br/>Hi<br/>there", "Hi\nthere"),
        # A block is one line, unless a line of it is a quote typed with its ">" (not in a quote's
        # own element, where all is quoted).
        ("<pre>Hi\n\nthere</pre>", "Hi there"),
        ("<p>5 > 4\n, 3<center>2</center></p>", "5 > 4 , 32"),
        ("<pre>\n> Hi\n\n\n  there  you\n</pre>!", "> Hi\n\nthere you\n!"),
        ("<p>Hi\r\n > there<img>you</p>", "Hi\n> there\nyou"),
        ("<blockquote>> Hi\nthere</blockquote>", "> > Hi there"),
        ("<p>> Hi<template><center>a</center></template> there</p>", "> Hi there"),
        # References: text in a text, and never made of the texts of two elements.
        ('&lt;img alt="alto > ancho"&gt;', '<img alt="alto > ancho">'),
        ("Q&#x<b>amp;</b>A", "Q&#xamp;A"),
        ("5 &l<i>t;</i> 6", "5 &lt; 6"),
    ],
)
def test_html_is_read_as_its_standard_reads_it(markup: str, shown: str) -> None:
    assert shown_of(markup).strip("\n") == shown


def test_a_text_part_wins_over_the_html_part() -> None:
    assert body_of("from text", "<p>from html</p>") == "from text"
    for blank in ("  \n", "\u200b", "\u3164", "\u2800", "\U000e0061"):
        assert body_of(blank, "<p>from html</p>") == "from html"


@pytest.mark.parametrize(
    "markup",
    [
        "<p>unclosed",
        "text <",
        "a < b and c > d",
        "<!-- never closed",
        "<script>never closed",
        "<<<>>>",
        "</p></p></blockquote>after",
        "<!doctype html><?xml version='1.0'?>x",
    ],
)
def test_markup_that_is_wrong_still_gives_text(markup: str) -> None:
    assert "<script" not in shown_of(markup)


@pytest.mark.parametrize(
    "markup",
    [
        "<" * MARKUP_MAX,
        "<!---->" * (MARKUP_MAX // 7),
        "&" * MARKUP_MAX,
        "&#" * (MARKUP_MAX // 2),
        "<script></script>" * (MARKUP_MAX // 17),
        "<style>" + "</style " * (MARKUP_MAX // 8),
        "<p>x" * (MARKUP_MAX // 4),
        "<![CDATA[" * (MARKUP_MAX // 9),
        "<blockquote>x" * (MARKUP_MAX // 13),
        "<a " + "b" * MARKUP_MAX,
        "<a " + "b " * (MARKUP_MAX // 2),
        "<a " + "b=" * (MARKUP_MAX // 2),
        "<a " + 'b="' * (MARKUP_MAX // 3),
        "<a b" + " " * MARKUP_MAX,
        "<a " + "= " * (MARKUP_MAX // 2),
        "<a b='c'>" * (MARKUP_MAX // 9),
        "<!--" + "-" * MARKUP_MAX,
        "<![CDATA[>" * (MARKUP_MAX // 10),
        "<" + " " * MARKUP_MAX + ">",
        "&#" + "7" * MARKUP_MAX,
        "&#7777777" * (MARKUP_MAX // 9),
        ";base64," * (MARKUP_MAX // 8 + 1),  # past the limit: only then is one looked for
        (";base64," + " " * 500 + "a" * 39 + "!") * (MARKUP_MAX // 548 + 1),
        "<pre>" + ">a\n" * (MARKUP_MAX // 3),
        "<p>" + "a\n>" * (MARKUP_MAX // 4),
        "<b style='float:left'>>a" * (MARKUP_MAX // 24),
        "<b " + "display " * (MARKUP_MAX // 8),
        "<b display" + " " * MARKUP_MAX,
        "<b style=" + "display&#32;" * (MARKUP_MAX // 12) + ">",
        "<b style='" + "&#" + "7" * MARKUP_MAX + "'>",
        "<p>&gt; " + "help+<x>0" * (MARKUP_MAX // 9),
        "<p>&gt; h" + "<x>" * (MARKUP_MAX // 3),
        "<p>&gt; help+" + "<x>0" * (MARKUP_MAX // 4),
    ],
    ids=[
        "opening",
        "comments",
        "ampersands",
        "references",
        "scripts",
        "style_ends",
        "blocks",
        "cdata",
        "quotes",
        "endless_tag",
        "attributes",
        "values_without_an_end",
        "open_quotes",
        "spaces_after_a_name",
        "equals_signs",
        "short_tags",
        "a_comment_of_dashes",
        "short_sections",
        "blank_tag",
        "a_long_reference",
        "many_references",
        "pictures_without_data",
        "almost_pictures",
        "typed_quotes",
        "typed_quotes_under_words",
        "elements_out_of_their_line",
        "names_of_a_style",
        "spaces_in_a_style",
        "references_in_a_style",
        "a_long_reference_in_a_style",
        "addresses_with_tags",
        "a_name_with_tags",
        "a_token_of_tags",
    ],
)
@pytest.mark.usefixtures("far_limits")
def test_no_markup_costs_more_than_its_length(markup: str) -> None:
    started = time.perf_counter()
    kept_of(None, markup)
    assert time.perf_counter() - started < LINEAR_SECONDS


@pytest.mark.parametrize(
    "text",
    [
        "a" * TEXT_MAX,  # one giant line
        "On 1 John Got It wrote:\n\n" * (TEXT_MAX // 26),
        f"From: {US}\n" * (TEXT_MAX // 46),
        "help+" * (TEXT_MAX // 5),
        ">\n" * (TEXT_MAX // 2),
        "-- \n" * (TEXT_MAX // 4),
        " " * TEXT_MAX,
        "\n" * TEXT_MAX,
        ("On " + "1 " * 190 + "\n") * 500,
        "[image:" * (TEXT_MAX // 7),
        "[image:[a" * (TEXT_MAX // 9),
        "[image:" + "[a]" * (TEXT_MAX // 3),
        ("[image:" + "[" + "a" * 40 + "]") * (TEXT_MAX // 49),
        "below " * (TEXT_MAX // 6),
        ("answers " + "in the " * 4) * (TEXT_MAX // 36),
        "[image:a\nb\n" * (TEXT_MAX // 11),
        "[image:\n" + ">" * TEXT_MAX,
        ("[a" + " Description automatically generated with" * 9 + "]\n") * (TEXT_MAX // 373),
        "[a Description automatically generated]" * (TEXT_MAX // 39) + "x",
        ("[" + "a." * 100) * (TEXT_MAX // 201),
        TOKEN[0] + "\n> " * (TEXT_MAX // 3),
        TOKEN[:-1] * (TEXT_MAX // 31),
        "Original message " * (TEXT_MAX // 17),
        ("-- original message " + "from:" * 70 + "\n") * (TEXT_MAX // 370),
        "From: x@y.z\nDate: x\n" * (TEXT_MAX // 20),
        "On 1\nx\nx\nx\nx\n" * (TEXT_MAX // 13),
        ("On 1 <" + ("@" * 390 + "\n") * 4 + "@" * 380 + ") x wrote:\n") * (TEXT_MAX // 1960),
        "From: x@y.z\nx\nx\nx\nx\n" * (TEXT_MAX // 20),
        (TOKEN[:7] + TOKEN + TOKEN[7:]) * (TEXT_MAX // 64),
        "On 1 a@b.co wrote:\n\n" * (TEXT_MAX // 20),
        ("On 1 " + "<a@b " * 78 + "\n") * (TEXT_MAX // 396),
        ("On 1 <a@b" + ">" * 380 + "x\n") * (TEXT_MAX // 391),
    ],
    ids=[
        "giant_line",
        "attributions",
        "header_lines",
        "local_parts",
        "quote_marks",
        "signature_marks",
        "spaces",
        "line_breaks",
        "near_attributions",
        "pictures",
        "pictures_in_pictures",
        "a_picture_of_brackets",
        "pictures_of_brackets",
        "words_that_say_below",
        "words_that_almost_say_inside",
        "broken_pictures",
        "a_picture_and_quote_marks",
        "words_of_office_and_no_picture",
        "pictures_of_office_in_a_sentence",
        "names_in_brackets",
        "a_broken_token",
        "almost_tokens",
        "original_messages",
        "original_messages_of_fields",
        "headers",
        "broken_attributions",
        "broken_attributions_of_signs",
        "broken_headers",
        "tokens_around_tokens",
        "attributions_of_sentences",
        "attributions_of_brackets",
        "attributions_of_closing_brackets",
    ],
)
@pytest.mark.usefixtures("far_limits")
def test_no_text_costs_more_than_its_length(text: str) -> None:
    started = time.perf_counter()
    kept_of(text)
    assert time.perf_counter() - started < LINEAR_SECONDS


def test_a_giant_line_is_kept_as_text_up_to_the_cut() -> None:
    kept = kept_of("a" * 50_000)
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
        f"help+{TOKEN[:9]}\u200b{TOKEN[9:]}@support.example.com",  # nothing that shows differs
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
        f"help+{TOKEN}@support.example.com <someone@else.example>",  # only the name is ours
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
        # Whatever the name holds, it is the name.
        ('"Evil\r\nBcc: x@y.z" <a@b.co>', "a@b.co"),
        ("Evil\r\nBcc: x@y.z\r\n\r\n<a@b.co>", "a@b.co"),
        ("Ana <a@b.co>\r\nBcc: x@y.z", "a@b.co"),
        ('"x@y.z" <a@b.co>', "a@b.co"),
        ("<x@y.z> <a@b.co>", "a@b.co"),
        ("Lima, Ana <a@b.co>", "a@b.co"),
        ("A" * 5_000 + " <a@b.co>", "a@b.co"),
        ("a@b.co (Ana Lima)", "a@b.co"),
        ("x@y.z (Ana) <a@b.co> (work)", "a@b.co"),
        ("Ana <a\u202e@b\x00.co>", "a@b.co"),  # what a reader does not see is not stored
        ("a\u200b@\u2800b.co", "a@b.co"),
        ("Ana <\u200b@b.co>", None),  # nothing is left before the "@"
        ("Jos\u00e9@b.co", "Jos\u00e9@b.co"),
        ("help\uff20support.example.com@b.co", None),  # reads as ours, with more after it
        ("help@support.example.com\ufe6bb.co", None),
        ("no address here", None),
        ("", None),
        ("Ana <>", None),
        ("a b@c.d", None),
        ("a@b.co\r\nBcc: x@y.z", None),
        ("a@b.co,x@y.z", None),
        ("Ana <a@\r\nb.co>", None),
        ("x" * 321, None),
    ],
    ids=[
        "bare",
        "named",
        "injection",
        "injection_with_no_quotes",
        "injection_after_it",
        "an_address_as_the_name",
        "two_in_brackets",
        "a_comma",
        "a_giant_name",
        "the_name_after_it",
        "names_around_it",
        "hidden_characters",
        "more_of_them",
        "nothing_but_them",
        "an_accent",
        "a_wide_at_sign",
        "a_small_at_sign",
        "none",
        "empty",
        "empty_brackets",
        "spaced",
        "injection_after_a_bare_one",
        "two",
        "broken",
        "too_long",
    ],
)
def test_the_address_alone_is_taken_from_a_sender(value: str, address: str | None) -> None:
    assert address_of(value) == address


# Default_Ignorable_Code_Point, as https://www.unicode.org/Public/16.0.0/ucd/DerivedCoreProperties.txt
# lists it: what is drawn as nothing at all.
IGNORABLE = """00AD 034F 061C 115F..1160 17B4..17B5 180B..180D 180E 180F 200B..200F 202A..202E
2060..2064 2065 2066..206F 3164 FE00..FE0F FEFF FFA0 FFF0..FFF8 1BCA0..1BCA3 1D173..1D17A E0000
E0001 E0002..E001F E0020..E007F E0080..E00FF E0100..E01EF E01F0..E0FFF"""


def test_nothing_that_unicode_draws_as_nothing_stays_in_an_address_or_makes_a_text() -> None:
    code_points = {
        code_point
        for first, _, last in (part.partition("..") for part in IGNORABLE.split())
        for code_point in range(int(first, 16), int(last or first, 16) + 1)
    }
    assert len(code_points) == 4_174
    for char in map(chr, code_points):
        assert address_of(f"a{char}@b.co") == "a@b.co", ascii(char)
        assert kept_of(char) is None, ascii(char)
    # Of all the others only these are not seen: one too many would change a person's address.
    controls = {*range(0x20), *range(0x7F, 0xA0)}
    halves_of_pairs = set(range(0xD800, 0xE000))
    others = {0xFFF9, 0xFFFA, 0xFFFB, 0x2800}  # the marks of an annotation, the blank of Braille
    spaces = {n for n in range(0x110000) if chr(n).isspace()}
    unseen = {n for n in range(0x110000) if SEEN.match(chr(n)) is None}
    assert unseen == code_points | controls | halves_of_pairs | others | spaces


@pytest.mark.parametrize(
    "address",
    [
        "Help@Support.EXAMPLE.com",
        "\uff48\uff45\uff4c\uff50@support.example.com",  # wide letters
        # The mathematical sans-serif letters, which most fonts draw as their plain ones.
        "".join(chr(0x1D5BA - 97 + ord(c)) if c.isalpha() else c for c in REPLY_TO),
        "".join(chr(0x1D5A0 - 65 + ord(c)) if c.isalpha() else c for c in REPLY_TO.upper()),
        "h\u00e9lp@support.example.com",
        "no-reply@mai\u0307l.example.com",
        "no-reply@ma\u0131\u0307l.example.com",
        "no\u2010reply@mail.example.com",
        "noreply@mail.example.com",
        '"help"@support.example.com',
        "help@support.example.com.",
        "help+team@support.example.com",
        f"HELP+{TOKEN}@support.example.com",
        f"help+{TOKEN[1:]}@support.example.com",
    ],
    ids=[
        "letter_case",
        "wide",
        "mathematical",
        "mathematical_capitals",
        "an_accent",
        "a_dot_on_a_dot",
        "a_dot_on_an_i_without_one",
        "another_hyphen",
        "no_hyphen",
        "in_quotes",
        "a_final_dot",
        "a_tag",
        "a_tickets",
        "almost_a_tickets",
    ],
)
def test_an_address_that_reads_as_one_of_ours_is_known(address: str) -> None:
    assert reads_as_ours(address, THREAD.ours)


@pytest.mark.parametrize(
    "address",
    [
        "help@example.com",
        "help@support.example.co",
        "help@support.example.com.evil.example",
        "help@evil-support.example.com",
        "ana@support.example.com",  # of our domain, and a person's
        "helpdesk@support.example.com",
        "team+help@support.example.com",
        "he1p@support.example.com",
        "help2@support.example.com",
        "help\u0436@support.example.com",  # a letter more, of another alphabet
        "h\u0435lp@support.example.com",  # one that looks the same: "Not verified" is for this
    ],
    ids=ascii,
)
def test_another_address_is_not_one_of_ours(address: str) -> None:
    assert not reads_as_ours(address, THREAD.ours)


def test_a_j_without_its_dot_reads_as_one_with_it() -> None:
    assert reads_as_ours("\u0237im@example.com", ["jim@example.com"])


def test_a_mailbox_of_ours_with_a_plus_is_only_that_one() -> None:
    """The rest of that mailbox may be a person's."""
    ours = ["other@example.com", "ana+help@example.com"]
    assert reads_as_ours("Ana+Help@example.com", ours)
    assert reads_as_ours(f"ana+help+{TOKEN}@example.com", ours)
    for address in ("ana@example.com", "ana+home@example.com", "ana+helpers@example.com"):
        assert not reads_as_ours(address, ours)
