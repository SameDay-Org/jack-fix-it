"""The contact redactor (app/redaction.py, #172 now, chat #72 later): a table-driven corpus.

POSITIVE: each input must lose the listed secrets (and be flagged). NEGATIVE: each input must
come back unchanged (and not flagged). The module docstring lists the known gaps on purpose.
"""

import random
import re
import sys
import time
import unicodedata
from collections.abc import Callable
from types import ModuleType
from typing import Final, Literal, NamedTuple, SupportsIndex

import pytest

from app import redaction, redaction_legacy
from app.redaction import (
    _MARK_RANGES,
    _MOST_READINGS,
    _SPELLED_EMAILS,
    _SPELLED_URLS,
    MASK,
    KnownValues,
    RedactionResult,
    _clean,
    _floor_masks,
    _hidden,
    _mask,
    _mask_spans,
    _read_contacts,
    _Replace,
    _replacements,
    _Search,
    _settled,
    redact_address_contacts,
    redact_contacts,
    redact_known,
    redact_text,
    without_contacts,
)
from tests import redaction_c6facaa as c6facaa
from tests.contact_overlaps import (
    CUT_CONTACTS,
    CUT_IDS,
    FLOOR_CONTACTS,
    FLOOR_IDS,
    OVERLAP_IDS,
    PHONE_EMAIL_OVERLAPS,
)
from tests.glue_variants import all_glue_cases
from tests.helpers import TIMED_RUNS, seconds_without_gc

POSITIVE: list[tuple[str, list[str]]] = [
    # Emails: plain, spaced, spelled out (EN and ES), bracketed.
    ("Email me at jane.doe+repairs@gmail.com please", ["jane.doe", "gmail.com"]),
    ("JOHN.SMITH@Company.Travel", ["JOHN.SMITH", "Company.Travel"]),
    ("write to bob @ yahoo . com", ["bob", "yahoo"]),
    ("my email is maria at gmail dot com", ["maria at gmail", "dot com"]),
    ("jane (at) outlook.com", ["jane", "outlook.com"]),
    ("pedro [at] hotmail [dot] com", ["pedro", "hotmail"]),
    ("escríbeme a luis arroba gmail punto com", ["luis arroba", "punto com"]),
    # Phones: US formats, +1, split digits, spelled out, glued to words, next to numbers.
    ("call (305) 555-0199 after work", ["305", "555-0199"]),
    ("text 305.555.0199", ["305.555.0199"]),
    ("cel 305 555 0199", ["305 555 0199"]),
    ("my number 3055550199", ["3055550199"]),
    ("+1 305 555 0199", ["305 555 0199"]),
    ("1-305-555-0199", ["305-555-0199"]),
    ("3 0 5 5 5 5 0 1 9 9 is my cell", ["3 0 5 5 5 5 0 1 9 9"]),
    ("call5555550199 now", ["5555550199"]),
    ("Call (305) 555-0199. 3 bedrooms upstairs", ["305", "555-0199"]),
    ("three oh five five five five zero one nine nine", ["three oh five"]),
    ("mi cel es tres cero cinco cinco cinco cinco cero uno nueve nueve", ["tres cero cinco"]),
    ("+52 55 1234 5678 (Mexico)", ["1234 5678"]),
    # URLs, domains, WhatsApp links.
    ("see https://myplumbing.example/contact?x=1", ["myplumbing", "contact"]),
    ("www.bobsrepairs.com has my number", ["bobsrepairs"]),
    ("bobsrepairs.com/contact", ["bobsrepairs"]),
    ("whatsapp me: wa.me/13055550199", ["wa.me", "3055550199"]),
    # Handles.
    ("follow @jane_fixes", ["@jane_fixes"]),
    ("IG: jane.doe99", ["jane.doe99"]),
    ("my insta is jdoe_77", ["jdoe_77"]),
    ("whatsapp 3055550199", ["3055550199"]),
    # Addresses: US, units, PO boxes, Spanish forms.
    ("repair the sink at 742 Evergreen Terrace, Apt 4.", ["742 Evergreen", "Apt 4"]),
    ("I live at 1200 Brickell Ave #3301", ["1200 Brickell", "3301"]),
    ("8800 SW 72nd St, Miami", ["8800 SW 72nd"]),
    ("15 NE 3rd Ave Unit 12B", ["15 NE 3rd", "12B"]),
    ("123 main st", ["123 main"]),
    ("742 O\u2019Neil St", ["742 O\u2019Neil"]),
    ("mail it to PO Box 1234", ["Box 1234"]),
    ("vivo en la Calle 8 #123", ["Calle 8", "123"]),
    ("Avenida de las Americas 100, apto", ["Americas 100"]),
    ("742 Avenida Brickell", ["742 Avenida"]),
    # Mixed EN/ES, with an invisible character hiding a phone.
    ("La fuga es en el baño, llámame al 305-555-0199 o jane@x.co", ["305-555-0199", "jane@"]),
    ("call 305\u200b555\u200b0199", ["305", "0199"]),
    # Found by the adversarial sweep (round 1): phones next to a platform word, odd dashes and
    # separators, international and Latin American forms.
    ("escríbeme al whatsapp 305 555 0199", ["305", "555 0199"]),
    ("WhatsApp 786-555-0199", ["786", "555-0199"]),
    ("1305-555-0199", ["1305", "555-0199"]),
    ("call 305\u2013555\u20130199", ["305", "0199"]),
    ("call me 305/555/0199", ["305/555"]),
    ("call [305] 555-0199", ["305", "555-0199"]),
    ("call 305\u00ad555\u00ad0199", ["305", "0199"]),
    ("$3055550199", ["3055550199"]),
    ("Llamar al 786 55 50 199 por favor", ["786", "50 199"]),
    ("0412-1234567", ["1234567"]),
    ("53 5 1234567", ["1234567"]),
    ("call 011 52 55 1234 5678", ["1234 5678"]),
    ("my mom in Mexico 55 1234 5678", ["1234 5678"]),
    # Emails and links typed loosely.
    ("jdoe @ gmail dot com", ["jdoe"]),
    ("my email is juanperez at gmail, text me", ["juanperez"]),
    ("email me jdoe@gmail", ["jdoe"]),
    ("jdoe@gmail,com", ["jdoe"]),
    ("my email is juan dot perez at gmail dot com", ["juan", "perez"]),
    ("email josé.pérez@gmail.com", ["josé", "pérez"]),
    ("jdoe<at>gmail.com", ["jdoe"]),
    ("jdoe at company.miami", ["jdoe", "company"]),
    ("my links: linktr.ee/jdoe", ["linktr", "jdoe"]),
    ("youtu.be/abc123", ["youtu", "abc123"]),
    ("myroofing.miami", ["myroofing"]),
    ("my site jdoe dot com", ["jdoe"]),
    # Handles with linking words, separators and payment apps.
    ("my instagram handle is jdoe", ["jdoe"]),
    ("búscame en instagram como jdoe", ["jdoe"]),
    ("find me on IG name99", ["name99"]),
    ("IG handle: jdoe", ["jdoe"]),
    ("Instagram - jdoe", ["jdoe"]),
    ("My snap is juanfix305, roof tiles missing", ["juanfix305"]),
    ("my cashapp is $jdoe-99", ["jdoe"]),
    ("whatsapp me at jdoe99", ["jdoe99"]),
    # Handle sigils in fullwidth or small form, and handles that start with an exempt word
    # (#224 review): "@home" is a place, "@home.fixit" is an account.
    ("pay \uff04testperson please", ["testperson"]),  # FULLWIDTH DOLLAR SIGN
    ("cashapp \ufe69jdoe", ["jdoe"]),  # SMALL DOLLAR SIGN
    ("insta \uff20jdoe", ["jdoe"]),  # FULLWIDTH COMMERCIAL AT
    ("find me @home.fixit", ["home.fixit"]),
    ("find me @home_fixit", ["home_fixit"]),
    ("find me @home-fixit", ["home-fixit"]),
    ("find me @work.fixit305", ["work.fixit305"]),
    ("find me @5pm.fixit", ["5pm.fixit"]),
    # Addresses in South Florida forms.
    ("I'm at 2000 Ponce de Leon Blvd, Coral Gables", ["2000 Ponce", "Leon Blvd"]),
    ("200 E Las Olas Blvd", ["200 E", "Las Olas"]),
    ("Roof leak at 100 Isle of Palms Ct, 33139", ["100 Isle", "Palms Ct"]),
    ("12000 Dr Martin Luther King Jr Blvd", ["12000", "Luther King"]),
    ("Av. Brickell 1200", ["Brickell 1200"]),
    ("Brickell Avenue 1200", ["Brickell Avenue"]),
    ("Vivo en Kendall Dr 12000, casa 4", ["Kendall Dr", "12000"]),
    ("en el 1500 de la Calle Ocho", ["1500", "Calle Ocho"]),
    ("Estoy en el 1500 de la Collins Ave, apto 12B.", ["1500", "Collins", "12B"]),
    ("calle 8 numero 1500", ["1500"]),
    ("1000 Via de la Paz", ["1000 Via"]),
    ("I live at 8800 SW 72nd", ["8800 SW"]),
    ("12000 US-1", ["12000 US"]),
    ("1500-A Main St", ["1500-A"]),
    ("Edificio Icon, apto 4512", ["4512"]),
    ("unit 5B", ["5B"]),
    # The Vault's canaries (#172 review).
    (
        "privacy-canary@example.invalid; call +15555550199; repair the sink at "
        "742 Evergreen Terrace, Apt 4.",
        ["privacy-canary", "example.invalid", "+15555550199", "5555550199", "742 Evergreen"],
    ),
]

NEGATIVE: list[str] = [
    "3 bedrooms",
    "2nd floor",
    "$150",
    "ZIP 33301",
    "ZIP 33301-1234",
    "built in 1998",
    "10 ft",
    "room 12x14",
    "call me after 5pm",
    "need it by 10/24",
    "between 2015 and 2020",
    "a 3 way switch",
    "fix 2 doors on the way out",
    "about 5.5 ft, e.g. the hall",
    "the sink leaks.So I called",
    "50 gallon water heater, 240V, 4500 W elements",
    "Carrier 24ACC636A003 3 ton 16 SEER",
    "$1,500.00 budget",
    "10:30 AM on 2026-10-24",
    "meet at the Home Depot",
    "AT&T box is outside",
    "2 baños, el patio de 10 metros",
    "la calle está inundada",
    # Found by the adversarial sweep (round 1): trade shorthand, quantities and everyday words.
    "3 bed 2 bath 1500 sq ft",
    "It's a 3 bedroom 2 bath house about 1800 sq ft",
    "Need 300 sq ft St Augustine sod laid in the backyard, ZIP 33186.",
    "6 inch rd duct",
    "20 amp cir breaker",
    "4 inch dr line clogged",
    "Samsung 28 cu ft 4 dr fridge leaking water, model RF28R7351SR.",
    "Install 2 Leviton 3 way switches",
    "need 2 packs 100 ct screws",
    "Install 1 Denon AV receiver and mount 2 TVs",
    "Can you come at 3 pm plz? Need 2 outlets replaced.",
    "I'm a 20 minute drive from Doral",
    "We moved into this 40 year old place",
    "Cut a 12 inch circle in the drywall",
    "Need it done by 10 am either way",
    "10 ft terrace",
    "We are 2 blocks off Bird Rd, the AC is a 2018 Trane 2.5 ton.",
    "come @5pm please",
    "I'm @home all day after 3",
    "I'm @home. Call first",
    "I'm @home! Come by",
    "I'm @work today, @casa tomorrow",
    "be there @5.30",
    "takes @2.5 hrs",
    "free @5 a.m. tomorrow",
    "10 pcs @1.5 each",
    "meet @12.3",
    "saw your ad on facebook last week",
    "te mando fotos por whatsapp mañana",
    "Send me a WhatsApp with the price",
    "whatsapp is fine",
    "the AC is not cooling.Me and my wife are hot",
    "model WH12345678901 water heater",
    "Amazon order 112-1234567-1234567",
    "la calle tiene 2 huecos",
    "El agua sale hacia la calle desde hace 3 dias",
    "The master suite 2 sinks are clogged",
    "Charleston, SC 29401",
    (
        "The AC in the 2nd floor bedroom stopped cooling last week. It is a 3 ton unit from "
        "2012, about 1,200 sq ft. I can be home after 5pm on 10/24. Budget around $300."
    ),
]

# Found by the adversarial sweep (round 2).
POSITIVE += [
    ("AC stopped cooling, condo at 1200 West Ave, Miami Beach.", ["1200 West"]),
    ("Roof leak at 3400 Day Ave in the Grove", ["3400 Day"]),
    ("We are at 2210 Heron Cove, Weston", ["2210 Heron"]),
    ("house is 1750 Eagle Run in Coral Springs", ["1750 Eagle"]),
    ("my gmail is juan.perez77 if you need it", ["juan.perez77"]),
    ("Mi correo: juanperez77 (gmail), para la factura", ["juanperez77"]),
    ("mi correo es juanperez en gmail", ["juanperez"]),
    ("my email is jdoe at comcast, the outlet sparks", ["jdoe"]),
    ("Our site is BestPoolsMiami.Com, see the photos", ["BestPoolsMiami"]),
    ("visit my site Jdoefix.Com for photos", ["Jdoefix"]),
    ("Our website is miamiroofing.company", ["miamiroofing"]),
    ("See jdoeroofing . com for reference photos", ["jdoeroofing"]),
    ("DM me @ jdoe_fixes for the photos", ["jdoe_fixes"]),
    ("Pay me back at @Juan-Perez-12", ["Juan-Perez-12", "Perez"]),
    ("búscame en el face como Juan.Perez99", ["Juan.Perez99"]),
    ("Escríbeme al wasap jdoe99", ["jdoe99"]),
    ("my IG account jdoe_99", ["jdoe_99"]),
    ("my ig is: jdoe99", ["jdoe99"]),
    ("mi instagram se llama jdoe99", ["jdoe99"]),
    ("reach me at j.doe.fixit (insta)", ["j.doe.fixit"]),
    ("CELL3055550199 any time after 5pm", ["3055550199"]),
    ("call 305_555_0199 for the gate", ["305_555"]),
    ("call 305*555*0199 please", ["305*555"]),
    ("call 305" + chr(0x1F525) + "555" + chr(0x1F525) + "0199", ["305", "0199"]),
    ("cel " + "".join(d + chr(0xFE0F) + chr(0x20E3) for d in "3055550199"), ["3", "9"]),
    ("email jdoe" + chr(0xFF20) + "gmail.com", ["jdoe"]),
    ("jane@gm" + chr(0x0430) + "il.com", ["jane"]),
    ("j a n e @ g m a i l . c o m", ["j a n e"]),
    ("mi cel 0414-123.45.67", ["123.45.67"]),
    ("call 305-555-0199-2024 evening", ["555-0199"]),
    ("I live at 1200 Brickell Av, apt 5", ["1200 Brickell"]),
    ("Ave. Brickell 1200", ["Brickell 1200"]),
    ("vivo en Collins Ave Nº 1200", ["Collins Ave", "1200"]),
    ("8800 N.W. 72nd", ["8800"]),
    ("mail it to PO Box #1234", ["1234"]),
    ("Apartado Postal 1234", ["1234"]),
]

# Round 3 review (#172): ordinary formats that slipped through.
POSITIVE += [
    ("Call 305-555-0199 in the afternoon about the sink.", ["305-555-0199", "0199"]),
    ("+1 305 555 0199 in the morning", ["305 555 0199"]),
    ("3055550199 in advance", ["3055550199"]),
    ("Email _jane@example.com about the leak.", ["_jane", "example.com"]),
    ("__x@y.co", ["__x"]),
    ("+tag@example.com", ["+tag", "example.com"]),
    ("The leaking kitchen sink is at 2000 ocean drive.", ["2000 ocean"]),
    ("My address is 45 ocean drive.", ["45 ocean"]),
    ("12 nw 3rd st", ["12 nw"]),
]

# Phrases masked on purpose although they are not addresses: a house number, one to three words
# and a street suffix is always treated as an address (round 3 review: case and year-like
# numbers must never authorize exposure). Hiding a few words is the safe side.
KNOWN_FALSE_POSITIVES: list[str] = [
    "2 new drive belts",
    "Replace 10 basketball court lights, 400W each.",
    "Replace 12 new drive belts on the 2 attic fans.",
]

NEGATIVE += [
    "12 in",
    "3.5 in",
    "10 in x 12 in",
    "2x4 8 ft",
    "built in 2000",
    "2000 sq ft",
    "in 1998 we",
    "Need 2 Hunter ceiling fans installed. Way too hot upstairs with 9 ft ceilings.",
    "I got 3 quotes already. Dr. Perez next door recommended you for the roof.",
    "Install 3 LED pendant lights over the kitchen island, 12'x14' kitchen.",
    "Pool pump is a Pentair IntelliFlo 3 HP. Pool pH 7.8, chlorine 3 ppm.",
    "Install 1 Denon AV 7.2 receiver in the living room",
    "Found you via Thumbtack 2 weeks ago, need the 200 amp panel replaced.",
    "I can send 100 via Zelle today for the deposit.",
    "Estoy a 2 cuadras de la Calle 8, cerca del parque.",
    "The wifi signal is weak in the back bedroom",
    "The pipe threads: 1.5 inch, galvanized, leaking at the joint.",
    "I got quotes 450/600/1200 for the same AC job, 3.5 ton R-410A.",
    "We are building 1 more closet in the garage, need 2 outlets.",
    "The AC unit 2 is not cooling, unit 1 is fine.",
    "Unit 2 AC and Unit 3 AC",
    "Home Depot order#12345678 has the vanity",
    "The leak is at home.Me and my wife can't sleep.",
    "Photos are at iCloud, I can share the link.",
    "Need 6 boards 2x4@8ft cut for the fence.",
    "Can you come @tomorrow? The pool pump is off.",
    "Do you accept Zelle as payment?",
    "Venmo is easiest for me",
    "I saw your ad on Facebook/Instagram",
    "Contact me by WhatsApp/text, either works",
    "I can pay Zelle $150 deposit today",
    "I bought it at Amazon last week",
    "I work at Yahoo as an engineer",
    "the router is at 192.168.1.100",
    "Quotes I got: 450.00 / 650.00",
    "I have 100 / 200 / 1500 sq ft rooms",
    "need 1/2 3/4 1/4 3/8 5/8 fittings",
    "I need 2 trees removed near the main road",
    "There are 2 big potholes on our private road",
    "Calle 8 está cerrada por obras",
    "mi casa está en la calle 8 cerca de la avenida 27",
    "Mount TV and AV 4K receiver",
    "The unit 3 times a day shuts off",
    "master suite 2 closets need doors",
    "apartamento 3 habitaciones",
    "Part# 12345 is broken",
    "2 faucets@150 each",
    "Replace 40 W 2nd floor bulbs",
    "it costs 50 $USD",
    "1º piso, 2 baños",
    "We are near Bird Rd 33155",
    "Kendall Dr 33176 area",
    "ft" + chr(0x00B2) + " of tile: 120",
]


def test_superscript_and_circled_digits_are_folded() -> None:
    # Superscript digits 0-9 and circled digits 0-9, by code point.
    superscript = (0x2070, 0x00B9, 0x00B2, 0x00B3, *range(0x2074, 0x207A))
    circled = (0x24EA, *range(0x2460, 0x2469))
    phone = "3055550199"

    for table in (superscript, circled):
        text = "call " + "".join(chr(table[int(digit)]) for digit in phone)
        assert redact_contacts(text).text == f"call {MASK}", text


def test_a_lone_superscript_stays_as_typed() -> None:
    text = "120 ft" + chr(0x00B2) + " of tile"

    assert redact_contacts(text).text == text


@pytest.mark.parametrize(
    ("sigil", "ascii_sigil"),
    [("\uff04", "$"), ("\ufe69", "$"), ("\uff20", "@"), ("\ufe6b", "@")],
    ids=["fullwidth_dollar", "small_dollar", "fullwidth_at", "small_at"],
)
def test_handle_sigils_fold_to_ascii_and_are_redacted(sigil: str, ascii_sigil: str) -> None:
    folded = redact_contacts(f"reach me at {ascii_sigil}testperson")
    exotic = redact_contacts(f"reach me at {sigil}testperson")

    assert folded.redacted is True
    assert exotic == folded == RedactionResult(f"reach me at {MASK}", True)


@pytest.mark.parametrize("word", ["home", "work", "casa", "noon", "tomorrow", "5pm"])
def test_an_exempt_word_is_only_exempt_as_a_whole_token(word: str) -> None:
    for whole in (f"@{word}", f"@{word}.", f"@{word}!", f"@{word} ", f"I'm @{word}, ok"):
        assert redact_contacts(whole) == RedactionResult(whole, False), whole
    overlay = chr(0x0335)  # a combining mark glued to the word
    for handle in (
        f"@{word}.fixit",
        f"@{word}_fixit",
        f"@{word}-fixit",
        f"@{word}.fix.it",
        f"@{word}--fixit",
        f"@{word}..fixit",
        f"@{word}._fixit",
        f"@{word}{overlay}fixit",
    ):
        result = redact_contacts(handle)
        assert result.redacted is True, handle
        assert f"@{word}" not in result.text, handle


# Every compatibility form of a handle separator reaches the handle pattern (#224 round 2):
# the fullwidth and presentation-form low lines (NFKC "_"), the dot leaders and the ellipsis
# (NFKC ".", "..", "..."), the hyphen and the superscript minus (dashes).
SEPARATOR_FORMS = [
    ("--", "two_dashes"),
    ("..", "two_dots"),
    ("._", "dot_underscore"),
    (chr(0xFF3F), "fullwidth_low_line"),
    (chr(0xFE4D), "dashed_low_line"),
    (chr(0xFE33), "vertical_low_line"),
    (chr(0xFE4F), "wavy_low_line"),
    (chr(0x2010), "hyphen"),
    (chr(0x2024), "one_dot_leader"),
    (chr(0x2025), "two_dot_leader"),
    (chr(0x2026), "ellipsis"),
    (chr(0xFE19), "vertical_ellipsis"),
    (chr(0x207B), "superscript_minus"),
]


@pytest.mark.parametrize(
    "separator", [form for form, _ in SEPARATOR_FORMS], ids=[name for _, name in SEPARATOR_FORMS]
)
def test_an_exempt_word_joined_to_more_by_any_separator_form_is_a_handle(separator: str) -> None:
    handle = f"@home{separator}x"

    assert redact_contacts(handle) == RedactionResult(MASK, True), ascii(handle)
    assert redact_contacts(f"find me {handle} today") == RedactionResult(
        f"find me {MASK} today", True
    ), ascii(handle)


# The typed forms, not ASCII ones: "jack..fixit.com", "see_fixit.com" and "jdoe@.fixit.com"
# are known gaps of the email and domain patterns (U+2024 already folds to "." in _clean).
BOUNDARY_FORMS = [(form, name) for form, name in SEPARATOR_FORMS if not form.isascii()]
BOUNDARY_FORMS.remove((chr(0x2024), "one_dot_leader"))


@pytest.mark.parametrize(
    "separator", [form for form, _ in BOUNDARY_FORMS], ids=[name for _, name in BOUNDARY_FORMS]
)
def test_a_separator_form_next_to_a_contact_keeps_its_boundary(separator: str) -> None:
    """The low lines and the dot leaders are not folded for every pattern: as typed they keep
    the boundary before a domain or a handle, as ASCII they would fall into the known gaps."""
    for text in (f"jack{separator}fixit.com", f"jdoe@{separator}gmail.com", f"x{separator}@jdoe"):
        result = redact_contacts(text)
        assert result.redacted is True, ascii(text)
        for contact in ("fixit.com", "gmail.com", "@jdoe"):
            assert contact not in result.text, ascii(text)


# Every combining mark continues the token (#229, the #224 round-3 reviews): the five Latin
# and generic blocks of the round-1 fix left a Cyrillic, Hebrew, Arabic, Thai, Devanagari,
# ideographic or musical mark as a boundary, so "@home" + U+0483 + "fixit" read as "@home".
# Me marks are dropped by _clean, so only Mn and Mc are probed.
COMBINING_MARKS = [
    (chr(0x0335), "latin_short_stroke"),  # the #224 probe, inside the old ranges
    (chr(0x0483), "cyrillic_titlo"),
    (chr(0x05B0), "hebrew_sheva"),
    (chr(0x0610), "arabic_sign"),
    (chr(0x0E31), "thai_mai_han_akat"),
    (chr(0x093F), "devanagari_vowel_sign_i_mc"),
    (chr(0x302A), "ideographic_level_tone"),
    (chr(0x1D167), "musical_tremolo"),
]
MARKS = [mark for mark, _ in COMBINING_MARKS]
MARK_IDS = [name for _, name in COMBINING_MARKS]
# Every exempt token shape of AT_HANDLE, "mañana" included (#236: the body takes any letter, so
# "@mañana" + a mark + "fixit" is masked whole).
EXEMPT_WORDS = [
    "home", "work", "casa", "noon", "night", "today", "tomorrow", "tonight", "manana", "mañana",
    "5pm", "6ft",
]  # fmt: skip


@pytest.mark.parametrize("word", EXEMPT_WORDS)
@pytest.mark.parametrize("mark", MARKS, ids=MARK_IDS)
def test_exempt_word_glued_to_any_combining_mark_is_a_handle(mark: str, word: str) -> None:
    handle = f"@{word}{mark}fixit"

    assert redact_contacts(handle) == RedactionResult(MASK, True), ascii(handle)
    assert redact_contacts(f"find me {handle} today") == RedactionResult(
        f"find me {MASK} today", True
    ), ascii(handle)


def test_mark_set_matches_unicodedata() -> None:
    """_MARK_RANGES is a generated constant (a scan of every code point at import costs about
    180 ms): the Mn and Mc ranges of this Python's unicodedata. A Python with a newer Unicode
    fails here; paste the ranges from the message into redaction.py and update its comment."""
    expected: list[tuple[int, int]] = []
    low: int | None = None
    for code in range(sys.maxunicode + 1):
        if unicodedata.category(chr(code)) in ("Mn", "Mc"):
            if low is None:
                low = code
        elif low is not None:
            expected.append((low, code - 1))
            low = None

    assert tuple(expected) == _MARK_RANGES, (
        f"regenerate _MARK_RANGES for Unicode {unicodedata.unidata_version}: "
        + ", ".join(f"(0x{lo:04X}, 0x{hi:04X})" for lo, hi in expected)
    )


@pytest.mark.parametrize("mark", MARKS, ids=MARK_IDS)
def test_non_exempt_handle_with_mark_masked_whole(mark: str) -> None:
    """The mark and what follows it belong to the handle: no readable piece of it is left
    ("@bob" + U+05B0 + "smith" used to come back as the mask followed by "smith")."""
    for handle in (
        f"@bob{mark}smith",
        f"@bob{mark}{mark}smith",
        f"@b{mark}o{mark}b",
        f"@bobsmith{mark}",
        f"@bob{mark}.smith",
    ):
        assert redact_contacts(handle) == RedactionResult(MASK, True), ascii(handle)
        assert redact_contacts(f"ping {handle} now") == RedactionResult(f"ping {MASK} now", True), (
            ascii(handle)
        )


ACCENTED_WORDS = [
    "café",
    "mañana",
    "João",
    "Ñandú",
    "crème brûlée",
    "नमस्ते",  # Devanagari, with a virama and a vowel sign
    "مَرْحَبًا",  # Arabic, with harakat
    "שָלוֹם",  # Hebrew, with points
    "สวัสดี",  # Thai, with U+0E31 and U+0E35
]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("word", ACCENTED_WORDS, ids=[ascii(w) for w in ACCENTED_WORDS])
def test_accented_words_untouched(word: str, form: Literal["NFC", "NFD"]) -> None:
    """Marks on ordinary words, composed or decomposed, with and without "@home" next to them.
    The output is the NFC form of the input (_clean normalizes) and nothing is masked."""
    for text in (f"Fix the {word} sink", f"{word} @home by {word}", f"@home, {word}!"):
        typed = unicodedata.normalize(form, text)

        result = redact_contacts(typed)

        assert result == RedactionResult(unicodedata.normalize("NFC", typed), False), ascii(typed)


# Review of #229: a spacing mark (Mc) is kept by _clean after a separator or the "@" (an Mn
# there is dropped), so those positions continue the token too.
SPACING_MARKS = [
    (chr(0x093F), "devanagari_vowel_sign_i"),
    (chr(0x0903), "devanagari_visarga"),
    (chr(0x0BBE), "tamil_vowel_sign_aa"),
    (chr(0x1D16D), "musical_combining_augmentation_dot"),
]


@pytest.mark.parametrize(
    "mark", [mark for mark, _ in SPACING_MARKS], ids=[name for _, name in SPACING_MARKS]
)
def test_spacing_mark_after_a_separator_or_the_at_sign_is_part_of_the_handle(mark: str) -> None:
    for handle in (
        f"@home.{mark}fixit",
        f"@home-{mark}fixit",
        f"@home..{mark}fixit",
        f"@5.{mark}fixit",
        f"@{mark}bobsmith",
        f"@{mark}home.fixit",
        f"@{mark}home{mark}fixit",
    ):
        assert redact_contacts(handle) == RedactionResult(MASK, True), ascii(handle)
        assert redact_contacts(f"find me {handle} today") == RedactionResult(
            f"find me {MASK} today", True
        ), ascii(handle)
    for whole in (f"@{mark}home", f"@{mark}5pm", f"@{mark}", f"@{mark} home"):
        assert redact_contacts(whole) == RedactionResult(whole, False), ascii(whole)


def test_spaced_handle_with_a_mark_is_masked() -> None:
    """The spaced form "@ bob.smith" keeps its parity with the glued one when a mark sits in
    the id."""
    for text in ("@ bob" + chr(0x0483) + ".smith", "@ bob." + chr(0x093F) + "smith"):
        assert redact_contacts(text) == RedactionResult(MASK, True), ascii(text)
    assert redact_contacts("@ home" + chr(0x0483)) == RedactionResult("@ home" + chr(0x0483), False)


# #236 (the Gatekeeper's N1 and N2 on #234): the handle body took ASCII letters only, so a
# Unicode letter ended the mask ("@mañana.fixit" came back as "•••ñana.fixit", and after NFC
# "@home" + U+0301 + "fixit" as "•••éfixit"); the platform handle, the reverse handle and the
# cashtag split at a mark ("insta: bob" + U+0483 + "smith" left the mark and "smith").
TITLO = chr(0x0483)  # COMBINING CYRILLIC TITLO (Mn): kept by _clean after a letter
VOWEL_SIGN_I = chr(0x093F)  # DEVANAGARI VOWEL SIGN I (Mc): kept by _clean after any character
CYRILLIC_NAME = "".join(map(chr, (0x043C, 0x0430, 0x0440, 0x0438, 0x044F)))  # "maria" in Cyrillic
UNICODE_HANDLES = [
    "@mañana.fixit",
    "@josé_silva",
    "@home" + chr(0x0301) + "fixit",  # NFC composes it to "@homéfixit": no exempt word in it
    "@" + CYRILLIC_NAME + ".ivanova",
    "@café",
    "@home" + chr(0x0663),  # ARABIC-INDIC DIGIT THREE continues the token as "3" would
]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("handle", UNICODE_HANDLES, ids=[ascii(h) for h in UNICODE_HANDLES])
def test_unicode_letter_handles_masked_whole(handle: str, form: Literal["NFC", "NFD"]) -> None:
    """The body is \\w (any letter, digit or "_") plus separators and marks: no readable tail,
    whether the letters come composed or decomposed."""
    typed = unicodedata.normalize(form, handle)

    assert redact_contacts(typed) == RedactionResult(MASK, True), ascii(typed)
    assert redact_contacts(f"find me {typed} today") == RedactionResult(
        f"find me {MASK} today", True
    ), ascii(typed)


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("word", ["home", "mañana", "casa", "5pm"])
def test_exempt_words_with_unicode_letters_pass(word: str, form: Literal["NFC", "NFD"]) -> None:
    for whole in (f"@{word}", f"@{word}.", f"@{word}!", f"I'm @{word}, ok"):
        typed = unicodedata.normalize(form, whole)
        expected = unicodedata.normalize("NFC", typed)  # the output is always composed

        assert redact_contacts(typed) == RedactionResult(expected, False), ascii(typed)


SIBLING_CASES = [
    # Platform handles: the probe, then a spacing mark after the colon and after a separator,
    # Unicode letters, and a mark inside a plain word after a weak platform.
    ("insta: bob" + TITLO + "smith", MASK),
    ("insta: " + VOWEL_SIGN_I + "bobsmith", MASK),
    ("insta: bob." + VOWEL_SIGN_I + "smith", MASK),
    ("insta: mañana", MASK),
    ("ig josé_silva", MASK),
    ("tiktok: " + CYRILLIC_NAME + ".ivanova", MASK),
    ("whatsapp bob" + TITLO + "smith", MASK),
    # Reverse handles: the match stops at the platform word, so a closing bracket stays.
    ("bob" + TITLO + "smith (insta)", MASK + ")"),
    ("bob" + TITLO + ".smith (insta)", MASK + ")"),
    ("bob" + TITLO + "smith on insta", MASK),
    ("mañana.fixit (insta)", MASK + ")"),
    (CYRILLIC_NAME + ".ivanova on tiktok", MASK),
    # Cashtags, in the cashtag rule and after a platform word.
    ("$bob" + TITLO + "smith", MASK),
    ("$" + VOWEL_SIGN_I + "bobsmith", MASK),
    ("$mañana", MASK),
    ("$ñandú", MASK),
    ("venmo $" + VOWEL_SIGN_I + "bob", MASK),
]


@pytest.mark.parametrize(
    ("text", "expected"), SIBLING_CASES, ids=[ascii(text) for text, _ in SIBLING_CASES]
)
def test_sibling_matchers_take_marks_and_letters(text: str, expected: str) -> None:
    assert redact_contacts(text) == RedactionResult(expected, True), ascii(text)
    assert redact_contacts(f"find me {text} today") == RedactionResult(
        f"find me {expected} today", True
    ), ascii(text)


def test_a_mark_is_handle_shape_only_on_a_latin_letter() -> None:
    """A mark on an ASCII letter after NFC is an evasion, so "bob" + U+0483 + "smith" is
    shaped like a handle where "bobsmith" is a plain word (the known bare-handle gap); a word
    of a script that writes with marks is not."""
    namaste = "".join(map(chr, (0x0928, 0x092E, 0x0938, 0x094D, 0x0924, 0x0947)))
    for plain in ("bobsmith (insta)", f"{namaste} (insta)", f"whatsapp {namaste}"):
        assert redact_contacts(plain) == RedactionResult(plain, False), ascii(plain)


# The audit of AC3 (#236): a mark or a non-ASCII letter inside the local part, the domain and
# the path, against every email and URL rule. A mark inside the TLD or a provider's name is
# test_b4_mark_inside_a_tld_or_provider_masks_whole_span (#240).
AUDIT_CASES = [
    # PLAIN_EMAIL: the local part, a label, the "@", a non-ASCII letter in the label.
    "jo" + TITLO + "se@gmail.com",
    "jose@gm" + TITLO + "ail.com",
    "jose@" + VOWEL_SIGN_I + "gmail.com",
    "jose@gmäil.com",
    "josé@gmail.com",
    # SPACED_EMAIL, SPELLED_EMAIL (EN and ES), PROVIDER_EMAIL, GLUED_EMAIL.
    "jose @ gm" + TITLO + "ail . com",
    "jo" + TITLO + "se at gmail dot com",
    "jose at gm" + TITLO + "ail dot com",
    "jose at gmäil dot com",
    "jose arroba gm" + TITLO + "ail punto com",
    "jo" + TITLO + "se at gmail",
    "jose@gm" + TITLO + "ail",
    "jose@gmäil",
    # SPACED_LETTERS_EMAIL.
    "j o s é @ g m a i l . c o m",
    "j" + TITLO + " a n e @ g m a i l",
    # A spacing mark before the token (review of #236: the lookbehinds refuse a start after a
    # mark, so the mark itself must be a legal start) in every email rule and the URL rules.
    VOWEL_SIGN_I + "jose@gmail.com",
    VOWEL_SIGN_I + "jose @ gmail . com",
    VOWEL_SIGN_I + "jose at gmail dot com",
    VOWEL_SIGN_I + "jose at gmail",
    VOWEL_SIGN_I + "jose@acme",
    VOWEL_SIGN_I + "jackfixit.com",
    VOWEL_SIGN_I + "jackfixit.com/x",
    VOWEL_SIGN_I + "jackfixit . com",
    VOWEL_SIGN_I + "jackfixit dot com",
    # URL: a label, a non-ASCII label, the path, the "www." form, a path TLD, the spaced and
    # the spelled dot.
    "gm" + TITLO + "ail.com",
    "gmäil.com",
    "ñandú.com/x",
    "jackfixit.com/jo" + TITLO + "se",
    "www.gm" + TITLO + "ail.com",
    "linktr" + TITLO + ".ee/bob",
    "jack" + TITLO + "fixit . com",
    "jackäfixit . com",
    "jack" + TITLO + "fixit dot com",
    "jackäfixit dot com",
]


@pytest.mark.parametrize("text", AUDIT_CASES, ids=[ascii(text) for text in AUDIT_CASES])
def test_email_url_mark_audit(text: str) -> None:
    assert redact_contacts(text) == RedactionResult(MASK, True), ascii(text)
    # A path, the "www." form and a spaced form take what follows them, as they always did.
    if "/" not in text and " @ " not in text and not text.startswith("www."):
        assert redact_contacts(f"write to {text}, thanks") == RedactionResult(
            f"write to {MASK}, thanks", True
        ), ascii(text)


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_an_accented_word_glued_to_a_word_tld_is_a_missing_space(
    form: Literal["NFC", "NFD"],
) -> None:
    """Review of #236: with Unicode letters in the labels, "baño.es" matched the domain rule.
    A word TLD after a label with a non-ASCII letter is Spanish or Portuguese typing; a domain
    with such a letter still needs a path, "www." or a non-word TLD."""
    for text in ("El baño.es muy pequeño", "la cocina está.me gusta", "não.me diga isso"):
        typed = unicodedata.normalize(form, text)

        assert redact_contacts(typed) == RedactionResult(text, False), ascii(typed)
    for domain in ("ñandú.com", "baño.es/x", "www.baño.es", "gmäil.com"):
        assert redact_contacts(f"see {domain}") == RedactionResult(f"see {MASK}", True), domain


# #240 review, round 1 (the Gatekeeper's B1 to B5): each probe is masked whole with
# redacted=True, in NFC and NFD, standalone and inside a sentence; the protected text next to
# it stays as typed.
def _assert_masked_whole(text: str, form: Literal["NFC", "NFD"]) -> None:
    typed = unicodedata.normalize(form, text)

    assert redact_contacts(typed) == RedactionResult(MASK, True), ascii(typed)
    assert redact_contacts(f"write to {typed} thanks") == RedactionResult(
        f"write to {MASK} thanks", True
    ), ascii(typed)


def _assert_unchanged(text: str, form: Literal["NFC", "NFD"]) -> None:
    typed = unicodedata.normalize(form, text)

    assert redact_contacts(typed) == RedactionResult(text, False), ascii(typed)


B1_EMAILS = [
    "josé (at) acme.es",
    "josé arroba acme.es",
    "josé at acme.es",
    "josé@acme.es",
    "jose (at) acme.Es",
    "jose arroba acme.Me",
    "jose (at) mañana.es",
    "jose arroba mañana.es",
    "jose at baño.es",
    "josé (at) mañana.es",
]
B1_PROSE = ["El baño.es muy pequeño", "la cocina está.me gusta", "Vivo en baño.es muy bien"]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("text", B1_EMAILS + B1_PROSE, ids=ascii)
def test_b1_explicit_email_cue_masks_whole_address(text: str, form: Literal["NFC", "NFD"]) -> None:
    """The missing-space exception reads only the label glued to the dot, and only without an
    explicit cue: "@", "(at)", "arroba" and "at" make an address whatever its letters."""
    if text in B1_PROSE:
        _assert_unchanged(text, form)
    else:
        _assert_masked_whole(text, form)


B2_CASHTAGS = [
    "$BOB" + TITLO + "smith",
    "$BOB" + TITLO,
    "$BO" + TITLO + "Bsmith",
    "$BOB" + VOWEL_SIGN_I + "smith",
    "$" + VOWEL_SIGN_I + "USD",
]
B2_CURRENCIES = [
    "$USD",
    "pay in $USD.",
    "$USD-50 deposit",
    "$USD-denominated invoice",
    "$EUR, $GBP",
]


@pytest.mark.parametrize("text", B2_CASHTAGS + B2_CURRENCIES, ids=ascii)
def test_b2_currency_exemption_needs_the_whole_token(text: str) -> None:
    """Three capitals are a currency only when nothing continues them: a mark or a word
    character makes a cashtag of the whole token."""
    if text in B2_CURRENCIES:
        _assert_unchanged(text, "NFC")
    else:
        _assert_masked_whole(text, "NFC")


# The reverse handle stops at the platform word, so a closing bracket stays.
B3_HANDLES = [
    ("josé" + TITLO + "smith (insta)", MASK + ")"),
    ("josé" + TITLO + "smith on insta", MASK),
    ("ação" + TITLO + "silva (insta)", MASK + ")"),
    ("insta josé" + TITLO + "smith", MASK),
    ("ñandú" + VOWEL_SIGN_I + "fixit on tiktok", MASK),
]
HEBREW_SHALOM = "".join(map(chr, (0x05E9, 0x05B8, 0x05DC, 0x05D5, 0x05B9, 0x05DD)))
ARABIC_MARHABA = "".join(map(chr, (0x0645, 0x064E, 0x0631, 0x0652, 0x062D, 0x064E, 0x0628, 0x0627)))
DEVANAGARI_NAMASTE = "".join(map(chr, (0x0928, 0x092E, 0x0938, 0x094D, 0x0924, 0x0947)))
B3_WORDS = [
    "josé (insta)",
    "ação (insta)",
    "insta mañana",
    f"{HEBREW_SHALOM} (insta)",
    f"{ARABIC_MARHABA} (insta)",
    f"insta {HEBREW_SHALOM}",
    f"whatsapp {DEVANAGARI_NAMASTE}",
]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize(
    ("text", "expected"),
    B3_HANDLES + [(word, word) for word in B3_WORDS],
    ids=[ascii(text) for text, _ in B3_HANDLES] + [ascii(word) for word in B3_WORDS],
)
def test_b3_mark_on_any_latin_letter_is_handle_shape(
    text: str, expected: str, form: Literal["NFC", "NFD"]
) -> None:
    """A mark that survives NFC on a Latin letter, accented or not, is an evasion; the words of
    scripts that write with marks are not Latin and stay plain words."""
    typed = unicodedata.normalize(form, text)

    assert redact_contacts(typed) == RedactionResult(expected, expected != text), ascii(typed)


B4_SPANS = [
    "gmail.c" + TITLO + "om",
    "jose at gm" + TITLO + "ail",
    "jose@gmail.c" + TITLO + "om",
    "jose@gmail.com" + TITLO,
    "jose@gm" + TITLO + "ail.c" + TITLO + "om",
    "jose@acme.i" + TITLO + "o",
    "jose @ gmail . c" + TITLO + "om",
    "jose at gmail dot c" + TITLO + "om",
    "jose arroba gmail punto c" + TITLO + "om",
    "jose (at) hotm" + TITLO + "ail.com",
    "jose en hotm" + TITLO + "ail",
    "jose at gmail c" + TITLO + "om",
    "jose at y" + TITLO + "ahoo",
    "josé at gm" + TITLO + "ail",
    "gm" + TITLO + "ail.c" + TITLO + "om",
    "gmail.c" + VOWEL_SIGN_I + "om",
    "linktr.e" + TITLO + "e/bob",
    "jackfixit . c" + TITLO + "om",
    "jackfixit dot c" + TITLO + "om",
]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("text", B4_SPANS, ids=ascii)
def test_b4_mark_inside_a_tld_or_provider_masks_whole_span(
    text: str, form: Literal["NFC", "NFD"]
) -> None:
    """The rules with a literal TLD or provider list also run on the text without its marks,
    and the mask covers the marks."""
    _assert_masked_whole(text, form)


def _spelled_chain(separator: str, pieces: int) -> str:
    return separator.join("abcdefghijk"[:pieces])


B5_CHAINS = [
    *(f"{_spelled_chain(' dot ', n + 1)} at gmail dot com" for n in range(5, 11)),
    *(f"{_spelled_chain(' dot ', n + 1)} at acme dot com" for n in range(5, 11)),
    f"{_spelled_chain(' punto ', 7)} arroba gmail punto com",
    f"{_spelled_chain(' (dot) ', 7)} (at) gmail (dot) com",
    f"{_spelled_chain(' dot ', 6)} at gmail.com",
    "josé dot b dot c dot d dot e dot f at gmail dot com",
    *(" dot ".join(["jack", *("fixit" for _ in range(n - 1)), "com"]) for n in range(5, 11)),
]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("text", B5_CHAINS, ids=ascii)
def test_b5_long_spelled_chain_masked_whole(text: str, form: Literal["NFC", "NFD"]) -> None:
    """A spelled-dot chain of 5 to 10 separators, before the "at" or in a domain, is masked
    from its first piece; the chain is scanned once per run, not bounded."""
    _assert_masked_whole(text, form)


@pytest.mark.parametrize(
    "text",
    [
        "jose dot at acme (dot) com",
        "jose punto arroba acme (punto) com",
        "jo dot en acme (punto) es",
    ],
)
def test_a_dot_word_before_the_at_cue_starts_the_address(text: str) -> None:
    """A spaced dot word starts a chain of its own (the words around it are its separators),
    so the search tries the "dot" before the at cue as a local part, as a search from every
    word start does (base parity)."""
    first = text.split()[0]
    assert redact_contacts(text) == RedactionResult(f"{first} {MASK}", True)


R2_B1_PIECES = [
    "jose dot dot at acme dot com",
    "josé dot punto at acme.com",
    "bob punto punto arroba acme punto com",
    "jose (dot) dot (at) acme (dot) com",
    "miweb dot dot dot com",
    "miweb punto punto punto com",
]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("text", R2_B1_PIECES, ids=ascii)
def test_r2_b1_literal_separator_words_as_pieces(text: str, form: Literal["NFC", "NFD"]) -> None:
    """A dot word is a piece of the chain as well as its separator, so the chain is masked from
    its first piece, as on base (round 2 of #240)."""
    _assert_masked_whole(text, form)


@pytest.mark.parametrize(
    "text",
    ["x (at) pérez.me@b.c (dot) es", "josé arroba baño.es arroba acme punto com"],
)
def test_an_address_starting_inside_a_masked_domain_joins_the_mask(text: str) -> None:
    """An explicit cue masks "x (at) pérez.me" whatever its labels (#240); the address that
    starts inside that domain and runs past it joins the mask instead of being cut in two."""
    assert redact_contacts(f"write to {text} thanks") == RedactionResult(
        f"write to {MASK} thanks", True
    )


_FUZZ_WORDS = [
    *("jose", "josé", "bob", "acme", "gmail", "miweb", "a", "q", "x1", "jo-se", "_x", "b-"),
    *("it", "home", "pérez", "ñandú", "-b", "b.c", "+tag", "x%y", "e" + TITLO, TITLO + "a"),
    *("dot", "dot", "dot", "DOT", "Dot", "punto", "punto", "Punto", "at", "AT", "en"),
    *("arroba", "com", "com", "es", "me", "Me", "co", "mx", "net", "io"),
]
_FUZZ_JOINS = [
    *(" dot ", " dot ", " dot ", " DOT ", "  dot  ", "\tdot\t", " punto ", " punto "),
    *(" (dot) ", " [punto] ", " <dot> ", " {punto} ", " (dot)", "(dot) ", ".", ",", " "),
    *(" at ", " AT ", " arroba ", " (at) ", " [at] ", "@", " @ ", " en "),
]


def _fuzz_chain(rng: random.Random) -> str:
    words = [rng.choice(_FUZZ_WORDS) for _ in range(rng.randint(1, 11))]
    text = words[0] + "".join(rng.choice(_FUZZ_JOINS) + word for word in words[1:])
    if rng.random() < 0.3:
        text = f"write to {text} thanks"
    return unicodedata.normalize("NFD", text) if rng.random() < 0.3 else text


def _masked(search: _Search, replace: _Replace, text: str) -> set[int]:
    spans = _replacements(search, replace, text)
    return {index for start, end, _ in spans for index in range(start, end)}


def test_spelled_chain_parity_with_c6facaa() -> None:
    """Random chains of names, dot words, "(dot)", ".", at cues and TLDs through the spelled
    email and URL rules and through c6facaa's patterns, from before round 1 of #240: the rules
    mask every character the old grammar masked, and more where it was bounded."""
    rng = random.Random(240)  # noqa: S311 - reproducible test data, not secrets
    rules = [
        (_SPELLED_EMAILS, c6facaa.SPELLED_EMAIL, c6facaa.mask_spelled_email),
        (_SPELLED_URLS, c6facaa.SPELLED_URL, c6facaa.mask_spelled_url),
    ]
    narrower: list[str] = []
    masked_by_old = 0
    for _ in range(3000):
        text = _fuzz_chain(rng)
        for search, old, old_replace in rules:
            old_masked = _masked(old, old_replace, text)
            masked_by_old += bool(old_masked)
            if not old_masked <= _masked(search, _mask, text):
                narrower.append(text)

    assert narrower == []
    assert masked_by_old >= 500  # the chains do reach the rules


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Mi web es plomeriajose punto com.mx", f"Mi web es {MASK}.mx"),
        ("jackfixit dot co.uk", f"{MASK}.uk"),
        ("see miweb dot co.uk/contact", f"see {MASK}.uk/contact"),
    ],
)
def test_a_spelled_domain_before_a_country_code_keeps_its_name_masked(
    text: str, expected: str
) -> None:
    """The spelled-dot domain rule runs before the URL rule, so "com.mx" never takes the mask
    from the name before it (as on base, where both were one alternation)."""
    assert redact_contacts(text) == RedactionResult(expected, True)


@pytest.mark.parametrize("prefix", ["APT", "UNIT", "SUITE", "STE", "PO BOX"])
def test_a_phone_glued_to_a_unit_marker_is_masked(prefix: str) -> None:
    # Standalone, as a label is: inside a sentence the unit step leaves "unit 2 is not cooling"
    # alone, and a phone glued to a unit marker there is a documented gap of the phone step.
    assert redact_contacts(f"{prefix}3055550199") == RedactionResult(MASK, True)
    assert redact_contacts(f"{prefix} 3055550199") == RedactionResult(f"{prefix} {MASK}", True)


@pytest.mark.parametrize(("text", "secrets"), POSITIVE, ids=[t[:40] for t, _ in POSITIVE])
def test_contacts_are_masked(text: str, secrets: list[str]) -> None:
    result = redact_contacts(text)

    assert result.redacted is True
    assert MASK in result.text
    for secret in secrets:
        assert secret not in result.text, secret


@pytest.mark.parametrize("text", NEGATIVE, ids=[t[:40] for t in NEGATIVE])
def test_ordinary_repair_text_is_unchanged(text: str) -> None:
    result = redact_contacts(text)

    assert result.text == text
    assert result.redacted is False


def test_the_corpus_is_large_enough() -> None:
    assert len(POSITIVE) >= 25
    assert len(NEGATIVE) >= 15


def test_only_the_contact_is_masked_and_the_rest_stays_readable() -> None:
    result = redact_contacts("Kitchen sink leaks, call 305-555-0199 after 5pm. 2nd floor.")

    assert result.text == f"Kitchen sink leaks, call {MASK} after 5pm. 2nd floor."


def test_redacting_twice_changes_nothing_more() -> None:
    once = redact_contacts(POSITIVE[-1][0])
    twice = redact_contacts(once.text)

    assert twice.text == once.text
    assert twice.redacted is False


@pytest.mark.parametrize("text", KNOWN_FALSE_POSITIVES)
def test_known_false_positives_stay_masked(text: str) -> None:
    assert redact_contacts(text).redacted is True


# The known-value pass: the customer's own details, whatever the formatting.
KNOWN = KnownValues(
    emails=("Jane.Doe77@Example.com",),
    phones=("+13055550199",),
    streets=("742 Evergreen Terrace", "Apt 4B"),
)
LEGACY_KNOWN = redaction_legacy.KnownValues(KNOWN.emails, KNOWN.phones, KNOWN.streets)


@pytest.mark.parametrize(
    "text",
    [
        "call (305)555 0199",
        "call 305..555..0199",
        "call 305 - 555 - 01 99",
        "call +1 305/555/0199",
        "call 3 0 5 5 5 5 0 1 9 9",
        "call 001 305 555 0199",
        "call 1-305-5550199",
        "write JANE.DOE77@EXAMPLE.COM",
        "write jane.doe77 at example dot com",
        "my handle is jane.doe77",
        "come to 742 evergreen",
        "come to 742 Evergreen Ter",
        "come to Evergreen Terrace 742",
        "apt 4-b, upstairs",
    ],
)
def test_known_values_are_masked_in_any_format(text: str) -> None:
    result = redact_known(text, KNOWN)

    assert result.redacted is True
    for secret in ("0199", "01 99", "jane", "evergreen", "742", "4-b"):
        assert secret not in result.text.lower(), secret


# Round 4 review (#172): the known street parsed into its parts. The house number and the
# first name word are required; directions, the suffix and further name words are optional,
# in any form and anywhere around them.
KNOWN_STREETS = {
    "123 Main Street NW": [
        "at 123 main nw.",
        "123 main",
        "123 Main St",
        "123 nw main st",
        "123 main street northwest",
        "123 N.W. Main",
        "Main St NW 123",
        "123, main",
    ],
    "742 Evergreen Terrace Apt 4B": [
        "at 742 evergreen.",
        "742 Evergreen Ter.",
        "742 evergreen terrace apt 4b",
        "742 EVERGREEN TERR",
        "Evergreen 742",
    ],
    "45 Martin Luther King Jr Blvd": [
        "45 martin",
        "45 martin luther king",
        "45 Martin Luther King Jr Boulevard",
        "martin luther king 45",
    ],
    "123 1/2 N Ocean Dr": ["123 1/2 n ocean dr", "123 ocean", "123 n. ocean drive"],
}
STREET_CASES = [(line, text) for line, texts in KNOWN_STREETS.items() for text in texts]


@pytest.mark.parametrize(("line", "text"), STREET_CASES)
def test_a_known_street_is_masked_without_its_trailing_parts(line: str, text: str) -> None:
    number, name = line.split()[0], ("main", "evergreen", "martin", "ocean")
    result = redact_known(text, KnownValues(streets=(line,)))

    assert result.redacted is True
    lowered = result.text.lower()
    assert number not in lowered
    assert not any(word in lowered for word in name), result.text


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("123 Main Street NW", "the main water line"),
        ("123 Main Street NW", "123 mainly"),
        ("123 Main Street NW", "1123 main"),
        ("123 Main Street NW", "Main Street NW"),
        ("742 Evergreen Terrace Apt 4B", "evergreen trees"),
        ("742 Evergreen Terrace Apt 4B", "742 sq ft"),
        ("742 Evergreen Terrace Apt 4B", "742 evergreens"),
        ("123 1/2 N Ocean Dr", "ocean drive"),
        # Other words between the number and the name: a quantity, not the street.
        ("742 Evergreen Terrace Apt 4B", "Plant 742 small evergreen shrubs"),
        ("123 Main Street NW", "Fix 123 broken main valves"),
    ],
)
def test_a_known_street_needs_its_number_and_its_name(line: str, text: str) -> None:
    assert redact_known(text, KnownValues(streets=(line,))) == RedactionResult(text, False)


# Each part found anywhere in the stored line (adversarial review of round 5): units and
# building names before the number, dotted directions, house letters, punctuation, and name
# words with a period, an apostrophe or an accent. "{M}" stands for the mask.
CURLY = chr(0x2019)
PARSED_STREETS = [
    (
        "Apt 4B, 742 Evergreen Terrace",
        "Leak at 742 Evergreen, ring twice",
        "Leak at {M}, ring twice",
    ),
    ("Apt 4B, 742 Evergreen Terrace", "ring apt 4b", "ring {M}"),
    (
        "Unit 5, 1200 Brickell Ave",
        "desk at 1200 Brickell will let you up",
        "desk at {M} will let you up",
    ),
    ("Lot 12, 4500 Tamiami Trl", "trailer at 4500 Tamiami", "trailer at {M}"),
    ("Suite 300 - 9100 S Dadeland Blvd", "office at 9100 Dadeland", "office at {M}"),
    ("#12 450 Ocean Dr", "Parking behind 450 Ocean", "Parking behind {M}"),
    ("Brickell Tower 1200 Brickell Ave", "Front desk at 1200 Brickell", "Front desk at {M}"),
    ("#742 Evergreen Ter", "house at 742 Evergreen", "house at {M}"),
    ("Evergreen Ter 742", "Evergreen Ter 742", "{M}"),
    ("100 S.E. Ocean Blvd", "house is 100 Ocean, blue door", "house is {M}, blue door"),
    ("100 S.E. Ocean Blvd", "house is 100 S.E. Ocean Blvd", "house is {M}"),
    ("100 N.W. 5th Ave", "house is 100 NW 5th, blue door", "house is {M}, blue door"),
    ("123A Main St", "the house is 123 A Main", "the house is {M}"),
    ("123A Main St", "the house is 123-A Main", "the house is {M}"),
    ("123-A Main St", "the house is 123A Main", "the house is {M}"),
    ("12-14 Main St", "the house is 12-14 main", "the house is {M}"),
    ("742 Evergreen Ter", "742 - Evergreen", "{M}"),
    ("742 - Evergreen Terrace", "742 Evergreen", "{M}"),
    ("12 Mt. Vernon St", "house at 12 Mt. Vernon, by the park", "house at {M}, by the park"),
    ("12 Mt Vernon St", "house at 12 Mt. Vernon", "house at {M}"),
    ("12 O'Brien Rd", f"house at 12 O{CURLY}Brien", "house at {M}"),
    ("12 O'Brien Rd", "house at 12 OBrien", "house at {M}"),
    ("100 Pe" + chr(0xF1) + "a Blvd", "100 Pena, gate", "{M}, gate"),
    ("95 North St", "I live at 95 north st", "I live at {M}"),
    ("742 Evergreen Terrace Apt 4B", "unit 4-b please", "{M} please"),
    ("100 Main St #2A", "ring #2A", "ring {M}"),
    # The street ends where its words end: not inside "w/" or "e.g.", nor past a comma.
    ("742 Evergreen Terrace", "at 742 Evergreen Terrace w/ 2 baths", "at {M} w/ 2 baths"),
    ("1 Main St", "1 main e.g. the hall", "{M} e.g. the hall"),
    # Round 7: punctuation no longer stops the street's further words (the trade-off below).
    ("742 Evergreen Terrace", "742 Evergreen Terrace, north wall", "{M} wall"),
    ("742 Evergreen Terrace", "it's Evergreen Terrace 742 by the way", "it's {M} by the way"),
]


@pytest.mark.parametrize(("line", "text", "expected"), PARSED_STREETS)
def test_each_part_of_the_street_line_is_found_anywhere(
    line: str, text: str, expected: str
) -> None:
    result = redact_known(text, KnownValues(streets=(line,)))

    assert result == RedactionResult(expected.replace("{M}", MASK), True)


@pytest.mark.parametrize(
    ("line", "text"),
    [
        # A unit's id alone is an everyday number or word: it needs its unit word or "#".
        ("742 Evergreen Terrace #12", "Need 12 outlets replaced, 12 total"),
        ("#12 450 Ocean Dr", "need 12 outlets"),
        ("100 Main St #2A", "Service 2 A/C units"),
        ("742 Main St Apt", "the apt is upstairs"),
        # A street named by a direction never matches inside a word ("N95").
        ("95 North St", "Please wear N95 masks"),
        ("60 West St", "a 60W bulb"),
    ],
)
def test_a_unit_or_direction_alone_stays_unmasked(line: str, text: str) -> None:
    assert redact_known(text, KnownValues(streets=(line,))) == RedactionResult(text, False)


@pytest.mark.parametrize(
    "line",
    ["100 N N N N N", "12 N N N N Ave", "100 N. N. N. N. N.", "45 Martin Luther King Jr Blvd"],
)
@pytest.mark.parametrize(
    "text", ["n " * 1000, "n, " * 666, "n. " * 666, "N.E. " * 400, "north n " * 250, "100 n " * 333]
)
def test_hostile_inputs_against_odd_street_lines_finish_quickly(line: str, text: str) -> None:
    known = KnownValues(streets=(line,))

    assert_fast(lambda: redact_text(text[:2000], known))


# Round 5 review (#172): the known street became a token scan. A dotted direction without its
# final period, ordinary repair language, generated addresses, and the worst inputs for time.
@pytest.mark.parametrize(
    "text", ["123 n.w main", "123 n.w. main", "123 N W main", "123 northwest main", "123 NW. Main"]
)
def test_a_direction_in_any_form_between_number_and_name(text: str) -> None:
    result = redact_known(f"at {text} today", KnownValues(streets=("123 Main Street NW",)))

    assert result == RedactionResult(f"at {MASK} today", True)


ORDINARY_REPAIR_TEXT = [
    "The main water line leaks under the kitchen sink.",
    "Trim the evergreen trees beside the fence.",
    "Replace 742 sq ft of flooring and 12 outlets.",
    "Install a 120 V outlet and replace the 60W bulb.",
    "The pressure is 123 psi and the main valve is stuck.",
    "Replace 123 main valve washers in the commercial building.",
    "Need 12 outlets replaced, 12 total.",
    "Service 2 A/C units and replace their filters.",
    "Replace the 3/4 inch fitting; pipe is 20 ft long.",
    "Built in 2000; two rooms need painting.",
    "One 4 by 8 sheet and six 2 by 4 boards are damaged.",
    "Use N95 masks for sanding; no mold is visible.",
    "The north wall is damp and the south wall is dry.",
    "Repair the main pump w/ 2 replacement seals.",
    "The hall is damaged, e.g. the ceiling and trim.",
    "The total floor area is 1800 sq ft.",
    "The 742 bus stops nearby, so parking is difficult.",
    "Install 4 brackets with 12 screws.",
    "The freezer reaches -10 degrees but the fridge is warm.",
    "Please come after 5pm or before 8am.",
]


@pytest.mark.parametrize("text", ORDINARY_REPAIR_TEXT)
def test_ordinary_repair_text_keeps_its_meaning(text: str) -> None:
    known = KnownValues(streets=("742 Evergreen Terrace NW Apt 4B",))

    assert redact_text(text, known) == RedactionResult(text, False)


_NAME_WORDS = (
    "Oak", "Maple", "Evergreen", "Ocean", "Martin", "Luther", "Vernon", "Sequoia", "Brickell",
    "Tamiami", "Dadeland", "Palm", "Coral", "Biscayne", "Flagler", "Cedar", "Willow", "Harbor",
)  # fmt: skip
_SUFFIX_FORMS = ("Street", "St", "St.", "Avenue", "Ave", "Terrace", "Ter", "Blvd", "Drive", "Dr")
_DIRECTION_FORMS = ("N", "NW", "N.W.", "South", "SE", "E", "W.", "Northwest")


def _generated_streets(count: int) -> list[tuple[str, str, str]]:
    """(stored line, house number, first name word): random names, suffixes and directions,
    duplicates included, the same every run."""
    rng = random.Random(172)  # noqa: S311 - reproducible test data, not secrets
    streets = []
    for _ in range(count):
        number = str(rng.randint(1, 99_999))
        names = rng.sample(_NAME_WORDS, rng.randint(1, 3))
        parts = [number]
        if rng.random() < 0.4:
            parts.append(rng.choice(_DIRECTION_FORMS))
        parts += names
        parts += [rng.choice(_SUFFIX_FORMS) for _ in range(rng.randint(0, 4))]
        if rng.random() < 0.4:
            parts.append(rng.choice(_DIRECTION_FORMS))
        streets.append((" ".join(parts), number, names[0]))
    return streets


GENERATED_STREETS = _generated_streets(200)


def test_generated_streets_mask_number_and_name_and_nothing_less() -> None:
    rng = random.Random(173)  # noqa: S311 - reproducible test data, not secrets
    for line, number, name in GENERATED_STREETS:
        known = KnownValues(streets=(line,))
        spelled = rng.choice([name.lower(), name.upper(), name.title()])
        joiner = rng.choice([" ", "  ", ", ", " - ", " n.w "])
        text = f"Meet me at {number}{joiner}{spelled}{rng.choice(['', '.', ',', ' today'])}"

        result = redact_known(text, known)

        assert result.redacted is True, (line, text)
        assert number not in result.text, (line, text)
        assert name.lower() not in result.text.lower(), (line, text)
        for alone in (f"The {spelled} one is fine.", f"Replace {number} tiles."):
            assert redact_known(alone, known) == RedactionResult(alone, False), (line, alone)


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("100 " + " ".join(["St"] * 80), "st " * 666),
        ("100 " + " ".join(["St"] * 80), "100 " + "st " * 660),
        ("100 " + " ".join(["St"] * 80), "100 " * 499),
        ("100 " + " ".join(["Main"] * 60), "100 " + "main " * 380),
        ("100 " + " ".join(["N"] * 60) + " Main", "100 " + "n " * 940),
        ("12 " + " ".join(_NAME_WORDS * 3) + " Apt 4B", ("12 oak apt 4b " * 150)),
        ("100 " + " ".join(["St"] * 80), ("100 " + "st" * 20 + " ") * 45),
        ("100 N Main", ("100 n." + "nw" * 19 + " ") * 45),
    ],
    ids=[
        "suffixes",
        "number-and-suffixes",
        "numbers",
        "names",
        "directions",
        "long-line",
        "glued-suffixes",
        "glued-directions",
    ],
)
def test_long_or_repetitive_streets_finish_quickly(line: str, text: str) -> None:
    known = KnownValues(streets=(line,))
    text = text[:2000]

    assert_fast(lambda: redact_known(text, known), 0.05)
    assert_fast(lambda: redact_text(text, known))


# The scan reads word pieces and judges what stands between them: a period, a slash or an
# apostrophe glued to the address never hides it, and never joins it to the next sentence.
EVERGREEN = "742 Evergreen Terrace Apt 4B"
SCANNED = [
    (EVERGREEN, "I live at 742 Evergreen.Need help asap", "I live at {M}.Need help asap"),
    (EVERGREEN, "742 evergreen.thx", "{M}.thx"),
    (EVERGREEN, "at Evergreen 742.Thanks", "at {M}.Thanks"),
    (EVERGREEN, "Dir.742 Evergreen", "Dir.{M}"),
    (EVERGREEN, "Dir.Evergreen 742", "Dir.{M}"),
    (EVERGREEN, "742 Evergreen/Springfield, gate code", "{M}/Springfield, gate code"),
    (EVERGREEN, "Apt 4B/742 Evergreen please", "{M}/{M} please"),
    (EVERGREEN, "Address: 742 Evergreen's back gate", "Address: {M}'s back gate"),
    ("12 Elm St", f"12 Elm{CURLY}s", f"{{M}}{CURLY}s"),
    ("123 O'Brien Rd", "123 O'Brien's yard", "{M}'s yard"),
    ("123 Main St", "at 123 Main/Elm corner", "at {M}/Elm corner"),
    ("123 Main St", "at 123 N.Main today", "at {M} today"),
    ("123 Main Street NW", "at 123 N.W.Main today", "at {M} today"),
    (EVERGREEN, "My Apt.4B has a leak", "My {M} has a leak"),
    (EVERGREEN, "Ste.4B leaks", "{M} leaks"),
    (EVERGREEN, "Apt: 4B has a leak", "{M} has a leak"),
    (EVERGREEN, "Apt No. 4B has a leak", "{M} has a leak"),
    (EVERGREEN, "apartamento 4B tiene una fuga", "{M} tiene una fuga"),
    (EVERGREEN, "vivo en el 742 de la Evergreen, hay fuga", "vivo en el {M}, hay fuga"),
    ("100 Avenue of the Americas", "at 100 Avenue of the Americas", "at {M}"),
    ("100 Avenue of the Americas", "at 100 americas", "at {M}"),
    (
        "742 Evergreen Terrace",
        "Address is 742 Evergreen. S wall leaks.",
        "Address is {M} wall leaks.",
    ),
    # A stored line without a house number: its whole name and suffix.
    ("One Infinite Loop", "at One Infinite Loop today", "at {M} today"),
    ("Evergreen Terrace", "at Evergreen Terrace today", "at {M} today"),
]


@pytest.mark.parametrize(("line", "text", "expected"), SCANNED)
def test_the_scan_reads_pieces_and_the_gaps_between_them(
    line: str, text: str, expected: str
) -> None:
    result = redact_known(text, KnownValues(streets=(line,)))

    assert result == RedactionResult(expected.replace("{M}", MASK), True)


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("100 Avenue of the Americas", "Replace 100 of the tiles in the bath."),
        ("742 Evergreen Terrace Apt 2", "The living room 2 outlets are dead."),
        ("742 Evergreen Terrace Apt 74", "Pool pH 7.4 is low."),
        ("250 Oak St", "Lumber: oak 2.50 per foot."),
        ("742 Oak St", "We need 1,742 oak boards."),
        ("Evergreen Terrace", "Trim the evergreen trees."),
        ("1 Main St", "1 e.g. main"),
    ],
)
def test_the_scan_needs_the_exact_number_and_the_name(line: str, text: str) -> None:
    assert redact_known(text, KnownValues(streets=(line,))) == RedactionResult(text, False)


# Round 6 review (#172): abbreviation punctuation hid the known street. The scan now ignores
# whatever punctuation stands between pieces; the limits are the 6-piece distance and the
# exact house number.
@pytest.mark.parametrize(
    ("line", "text", "expected"),
    [
        ("742 Evergreen Terrace", "at evergreen No. 742.", "at {M}."),
        ("742 Evergreen Terrace", "at evergreen ter. 742.", "at {M}."),
        ("123 Main Street NW", "at 123 n.w., main.", "at {M}."),
        ("742 Evergreen Terrace", "at No.742 evergreen", "at No.{M}"),
        (
            "742 Evergreen Terrace",
            "at n" + chr(0xBA) + " 742 evergreen",
            "at n" + chr(0xBA) + " {M}",
        ),
        ("742 Evergreen Terrace", "at evergreen. 742", "at {M}"),
        ("742 Evergreen Terrace", "at 742, evergreen", "at {M}"),
        ("742 Evergreen Terrace", "at 742 / evergreen", "at {M}"),
        ("123 Main Street NW", "at 123 N.W.: main", "at {M}"),
    ],
)
def test_punctuation_between_number_and_name_never_hides_the_street(
    line: str, text: str, expected: str
) -> None:
    result = redact_known(text, KnownValues(streets=(line,)))

    assert result == RedactionResult(expected.replace("{M}", MASK), True)


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("742 Evergreen Terrace", "Lot 742 is far from the tall evergreen hedge"),
        ("742 Evergreen Terrace", "Check 742 of the pipes; they run under every tall evergreen."),
    ],
)
def test_a_number_more_than_six_pieces_from_the_name_stays(line: str, text: str) -> None:
    assert redact_known(text, KnownValues(streets=(line,))) == RedactionResult(text, False)


@pytest.mark.parametrize(
    ("line", "text", "expected"),
    [
        (
            "200 Main St",
            "Budget is about 200. Main issue is the leak.",
            "Budget is about {M} issue is the leak.",
        ),
        ("742 Evergreen Terrace", "Check the evergreen. 742 feet away", "Check the {M} feet away"),
    ],
)
def test_the_known_street_is_masked_across_a_sentence_by_design(
    line: str, text: str, expected: str
) -> None:
    # The accepted trade-off (round 7): the customer's own number and street name within six
    # pieces are masked even across a sentence. A few words more hidden cost little; a leak of
    # the address costs much.
    result = redact_known(text, KnownValues(streets=(line,)))

    assert result == RedactionResult(expected.replace("{M}", MASK), True)


# Round 7 review (#172): punctuation glued to the house number ("ter.742"). Every glue variant
# of 7 stored streets, number first and name first, is masked.
def test_every_glue_variant_of_the_known_street_is_masked() -> None:
    cases = all_glue_cases()
    leaks = []
    for line, text, number, name in cases:
        result = redact_known(text, KnownValues(streets=(line,)))
        lowered = result.text.lower()
        unquoted = lowered.replace("'", "")
        if not result.redacted or number in lowered or name.replace("'", "") in unquoted:
            leaks.append((line, text, result.text))

    assert len(cases) > 3000
    assert leaks == []


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("742 Evergreen Terrace", "742.5 sq ft of evergreen"),
        ("742 Evergreen Terrace", "1,742 sq ft of evergreen"),
        ("742 Evergreen Terrace", "742/12 evergreen"),
        ("742 Evergreen Terrace", "evergreen 742/12"),
        ("742 Evergreen Terrace", "evergreen 12/742"),
        ("742 Evergreen Terrace", "evergreen 1.742"),
        ("742 Evergreen Terrace", "the main water line"),
        ("742 Evergreen Terrace", "evergreen trees"),
        ("742 Evergreen Terrace", "742 evergreens"),
    ],
)
def test_a_number_joined_to_another_digit_is_never_the_house(line: str, text: str) -> None:
    assert redact_known(text, KnownValues(streets=(line,))) == RedactionResult(text, False)


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("742 Evergreen Terrace", "at evergreen ter.742."),
        ("123 Main Street", "at main st.123."),
        ("123 Main Street NW", "at main nw.123."),
        ("742 Evergreen Terrace", "at evergreen w/742."),
        ("742 Evergreen Terrace Apt 4B", "ring apt4b."),
    ],
)
def test_punctuation_glued_to_the_number_never_hides_the_street(line: str, text: str) -> None:
    result = redact_known(text, KnownValues(streets=(line,)))

    assert result.redacted is True
    for secret in ("742", "123", "4b"):
        assert secret not in result.text.lower(), secret


def test_a_unit_inside_the_street_line_is_masked_on_its_own() -> None:
    result = redact_known("ring apt 4-b", KnownValues(streets=("742 Evergreen Terrace Apt 4B",)))

    assert result == RedactionResult(f"ring {MASK}", True)


def test_known_values_leave_other_text_alone() -> None:
    text = "The 742 bus stops near 5 units; call after 5pm, 3 bedrooms."

    assert redact_known(text, KNOWN) == redact_known(text, KnownValues())
    assert redact_known(text, KNOWN).redacted is False


def test_redact_text_runs_both_passes() -> None:
    result = redact_text(
        "742 evergreen ter, or bob@x.co", KnownValues(streets=("742 Evergreen Ter",))
    )

    assert result.text == f"{MASK}, or {MASK}"
    assert result.redacted is True


HOSTILE: list[str] = [
    # Long runs of near-matches, each about 2,000 characters (the description limit). Found
    # slow (seconds to minutes) by the adversarial sweep before the patterns were anchored.
    "a . " * 500,
    "1 " * 1000,
    "@" * 2000,
    "x at y dot " * 180,
    "12 " + "Main " * 400,
    "5" * 2000,
    "calle " * 333,
    "12 " * 666,
    "12/" * 666,
    "12-" * 666,
    "a." * 1000,
    "a-" * 1000,
    "www." * 500,
    "1.2." * 500,
    "de la " * 333,
    "kitchen.bathroom.garage.roof." * 68,
    "I.need.help.with.my.ac.it.is.not.working." * 48,
    "ab." * 600 + "ab at gmail",
    " ".join(str(110 + (i % 15)) for i in range(400)),
    " ".join(f"{m}/{d}" for m in (10, 11) for d in range(1, 31)) * 4,
]


@pytest.mark.parametrize("text", HOSTILE, ids=[f"{t[:12]}x{len(t)}" for t in HOSTILE])
def test_hostile_inputs_finish_quickly(text: str) -> None:
    # Both passes, with known values that look like the hostile runs.
    assert len(text) <= 2100
    assert_fast(lambda: redact_text(text, KNOWN))


@pytest.mark.parametrize(
    "text",
    ["3 0 5 " * 333, "742 " * 500, "evergreen " * 200, "3-0-5-" * 333, "jane.doe77 at " * 140],
)
def test_hostile_inputs_against_the_known_values_finish_quickly(text: str) -> None:
    assert_fast(lambda: redact_text(text, KNOWN))


@pytest.mark.parametrize(
    "text",
    [
        "@home" + chr(0x093F) * 5000 + "fixit",  # Mc: _clean keeps the run, _MARKED takes it
        "@home" + chr(0x0483) * 5000 + "fixit",  # Mn: _clean keeps one mark after a letter
        "@home" + chr(0x093F) * 5000,
        ("@home" + chr(0x093F)) * 400,
        "@" + ("a" + chr(0x093F)) * 1000,
        ("x" + chr(0x093F) + ".") * 700,
        "@" + ("1" + chr(0x093F) + ".") * 700,
    ],
    ids=[
        "5000_mc_then_fixit",
        "5000_mn_then_fixit",
        "5000_mc",
        "home_mc_x400",
        "letter_mc_x1000",
        "letter_mc_dot_x700",
        "digit_mc_dot_x700",
    ],
)
def test_many_marks_after_exempt_word_is_fast(text: str) -> None:
    """The mark runs are possessive (_MARKED) and the body counts characters, not marks."""
    assert_fast(lambda: redact_text(text, KNOWN))


MARKED_LETTER = "é" + chr(0x0483)  # a non-ASCII letter with a mark: 2,500 of them is 5,000 chars


@pytest.mark.parametrize(
    "text",
    [
        "@" + MARKED_LETTER * 2500,
        "insta: " + MARKED_LETTER * 2500,
        MARKED_LETTER * 2500 + " (nope)",
        "$" + MARKED_LETTER * 2500,
        MARKED_LETTER * 2500 + "@",
        "x@" + MARKED_LETTER * 2500,
        "jose at " + MARKED_LETTER * 2500 + " dot x",
        (MARKED_LETTER + " ") * 1667 + "@",
        MARKED_LETTER * 2500 + ".c",
        (MARKED_LETTER + ".") * 1667,
        MARKED_LETTER * 2500 + " dot x",
        # Review of #236: a spacing mark at every word start, and the spelled-dot chains.
        (chr(0x093F) + "a") * 2500,
        (" " + chr(0x093F)) * 2500,
        "aé dot " * 714 + "zz",
        "a punto " * 625,
    ],
    ids=[
        "at_handle",
        "platform_handle",
        "reverse_handle",
        "cashtag",
        "email_local",
        "email_domain",
        "spelled_email",
        "spaced_letters_email",
        "url_label",
        "url_dotted_labels",
        "url_spelled_dot",
        "mark_led_tokens",
        "mark_after_every_space",
        "accented_dot_chain",
        "punto_chain",
    ],
)
def test_many_unicode_letters_with_marks_are_fast(text: str) -> None:
    """One 5,000-character case per pattern changed in #236: the lookbehinds refuse a start
    after a mark, so a marked token is scanned once, the counted bodies stay possessive, and
    the spelled-dot chains are scanned once per run."""
    assert len(text) >= 5000
    assert_fast(lambda: redact_text(text, KNOWN))


# #300: a full parallel run stretched one 10,000-character call to 3.56 s, past develop's time
# plus 0.25 s measured seconds before. The floor budget is now read on this thread's CPU time,
# which leaves out the time other processes hold the core but still grows when they share it
# (cache, clock speed), so it is counted in units of a reference timed in the same round: the
# regex engine backtracking a word chain without a possessive quantifier (quadratic), about
# 0.16 s on the dev machine. Standard library only, so no change to app code moves it; long
# enough for Windows, which reads CPU time in 15.6 ms ticks.
_REFERENCE_PATTERN: Final = re.compile(r"(?:\w+\s+)+at\b")
_REFERENCE_TEXT: Final = "dot " * 1100
# The 0.25 s budget of #240 in references: 0.25 s / 0.16 s.
_BUDGET_IN_REFERENCES: Final = 1.6


def _cpu_seconds(work: Callable[[], object]) -> float:
    return seconds_without_gc(work, clock=time.thread_time)


class _FloorRound(NamedTuple):
    """One round, timed back to back so that the load is the same for all four calls."""

    reference: float
    capped: float
    develop: float
    whole: float

    def fits(self, budget: float) -> bool:
        return self.capped < budget and self.whole < self.develop + budget


def _floor_round(text: str) -> _FloorRound:
    return _FloorRound(
        reference=_cpu_seconds(lambda: _REFERENCE_PATTERN.search(_REFERENCE_TEXT)),
        capped=_cpu_seconds(lambda: redact_text(text[:2000], KNOWN)),
        develop=_cpu_seconds(lambda: redaction_legacy.redact_text(text, LEGACY_KNOWN)),
        whole=_cpu_seconds(lambda: _read_contacts(redact_known(text, KNOWN).text)),
    )


def assert_within_the_floor_budget(text: str) -> None:
    """The budget (0.25 s on the dev machine, as a multiple of the reference) at the field cap
    (2,000 characters: the description, the quote scope and the approach), with every reading the
    text needs (#1014). No caller takes a longer one, so the whole text is timed for one reading,
    for how the rules grow with it: it may take what develop's filter takes on it, plus that
    budget, as the safety floor runs develop's filter (app.redaction_legacy), which is quadratic on
    spelled-dot chains (0.3 to 0.5 s at 5,000 characters). Cesar's decision on #240 fix round 5;
    #267 removes the floor.

    The first round that fits passes: one stalled round cannot fail the budget, and a
    regression that slows redact_text fails every round (#300)."""
    rounds: list[_FloorRound] = []
    while len(rounds) < TIMED_RUNS:
        rounds.append(_floor_round(text))
        # The smallest reference so far: a round that read it high cannot loosen its budget.
        budget = _BUDGET_IN_REFERENCES * min(done.reference for done in rounds)
        if rounds[-1].fits(budget):
            return
    pytest.fail(f"over the floor budget in all {TIMED_RUNS} rounds: {rounds}")


# The reference's time on the dev machine (CPU seconds): budgets given in seconds there are
# read in references.
_REFERENCE_SECONDS: Final = 0.16


def assert_fast(work: Callable[[], object], seconds: float = 0.25) -> None:
    """`work` within `seconds` as measured on the dev machine, read on this thread's CPU time in
    units of the reference timed just before it, as the floor budget is (#300). These budgets
    read the wall clock before and failed under load (#448): a full parallel run stretches
    every call. The first round that fits passes; backtracking (quadratic and worse) misses the
    budget in every round."""
    in_references = seconds / _REFERENCE_SECONDS
    rounds: list[tuple[float, float]] = []
    while len(rounds) < TIMED_RUNS:
        reference = _cpu_seconds(lambda: _REFERENCE_PATTERN.search(_REFERENCE_TEXT))
        took = _cpu_seconds(work)
        rounds.append((reference, took))
        # The smallest reference so far: a round that read it high cannot loosen its budget.
        if took < in_references * min(done for done, _ in rounds):
            return
    pytest.fail(f"over {seconds} s (in references) in all {TIMED_RUNS} rounds: {rounds}")


@pytest.mark.parametrize(
    "text",
    [
        "a dot " * 833 + "zz",
        "a dot " * 832 + "a at home.Me",
        "a  dot  " * 625,
        ("a" + TITLO + " dot ") * 715,
        "aa dot " * 714 + "zz",
        "dot " * 1250,
        "a dot at " * 556,
        ("gmail.c" + TITLO + "om ") * 500,
        ("jose at gm" + TITLO + "ail ") * 334,
        ("a" + TITLO + " at ") * 1000,
        ("$BOB" + TITLO) * 1000,
        MARKED_LETTER * 2499 + " (insta)",
        "x en " + "ñ" * 4992 + ".es",
    ],
    ids=[
        "local_chain",
        "local_chain_refused",
        "local_chain_double_spaces",
        "local_chain_marked",
        "domain_chain",
        "dot_words",
        "dot_word_before_at",
        "unmarked_url",
        "unmarked_provider",
        "unmarked_spelled_email",
        "cashtag_marked_currency",
        "latin_mark_shape",
        "accented_label",
    ],
)
def test_round_one_rules_are_fast(text: str) -> None:
    """One 5,000-character case per rule changed in round 1 of #240: the spelled-dot chains
    are scanned once per run, and the run without marks is one more linear pass."""
    assert len(text) >= 5000
    assert_within_the_floor_budget(text)


@pytest.mark.parametrize(
    "text",
    [
        "jose " + "dot " * 1250 + "at x",
        "dot dot at " * 455,
        "punto punto arroba " * 264,
        "a dot dot " * 500 + "at x",
        "dot " * 625 + "at " + "dot " * 625,
        "a (dot) dot " * 455 + "(at) x",
        "x dot dot dot " * 358 + "at gmail",
        "a dot dot dot b dot dot dot " * 179 + "at x",
        "miweb " + "dot " * 1250,
        "punto " * 834 + "x",
        "x" + " arroba ñ punto me" * 300,
    ],
    ids=[
        "dot_run_then_at",
        "dot_dot_at",
        "punto_punto_arroba",
        "piece_dot_dot_at",
        "dot_run_on_both_sides",
        "bracketed_and_spaced",
        "chains_past_their_run",
        "swapped_chains",
        "domain_dot_run",
        "domain_punto_run",
        "overlapping_addresses",
    ],
)
def test_round_two_dot_word_pieces_are_fast(text: str) -> None:
    """Round 2 of #240: dot words are pieces again. A dot word read as a piece starts a chain
    of its own, and each piece is read by one chain only, even past its run."""
    assert len(text) >= 5000
    assert_within_the_floor_budget(text)


# Vault round 1 on #240: a phone an email overlaps (#257), and the reverse handle's spaces (#260)

OVERLAP_SENTENCES = [
    "{}",
    "Call me at {} tonight.",
    "Llámame al {} esta noche.",
    "Me liga no {} hoje à noite.",
]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("sentence", OVERLAP_SENTENCES, ids=["standalone", "en", "es", "pt"])
@pytest.mark.parametrize("contact", PHONE_EMAIL_OVERLAPS, ids=OVERLAP_IDS)
def test_phone_and_email_overlap_masks_the_union(
    contact: str, sentence: str, form: Literal["NFC", "NFD"]
) -> None:
    """The email reads the phone's last group; the phone rule still reads all ten digits on the
    text without masks, so the phone and the email are one mask and no group stays."""
    text = unicodedata.normalize(form, sentence.format(contact))
    expected = RedactionResult(sentence.format(MASK), True)

    assert redact_contacts(text) == expected
    assert redact_text(text, KnownValues()) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Call me at jose at gmail tonight.", f"Call me at {MASK} tonight."),
        ("Call me at 305 555 0199 at gmail tonight.", f"Call me at {MASK} tonight."),
        ("Email me at jane.doe+repairs@gmail.com please", f"Email me at {MASK} please"),
        ("see site.com/2 new drive belts", f"see {MASK} new drive belts"),
        ("APT 3055550199", f"APT {MASK}"),
        ("We need 2 Amazon.com Key pads by Friday", f"We need 2 {MASK} Key pads by Friday"),
        ("Unit 4B ig.com please Bay windows", f"{MASK} {MASK} please Bay windows"),
        ("apt 4B@x.com on the left", f"apt {MASK} on the left"),
    ],
)
def test_a_mask_joins_only_the_contacts_it_cut(text: str, expected: str) -> None:
    """The platform rule reads "gmail tonight." as a handle and "Email me at jane..." as one:
    its platform comes first, so the email's mask hides its id and it never joins a mask. A
    street or a unit a mask starts before took its number from another contact (a URL's path,
    a phone): the rules in order read what is left, so "new drive belts" and "APT" stay. A URL
    that took a street's name word, not its suffix ("Amazon.com Key"), or a handle's word, not
    its platform ("ig.com please Bay", where the unit's mask also broke the street), is another
    contact too. A unit's word comes before its number, like a platform before its id: an email
    that takes the number leaves "apt"."""
    assert redact_contacts(text) == RedactionResult(expected, True)


@pytest.mark.parametrize("length", [2000, 5000, 10000])
def test_reverse_handle_whitespace_is_linear(length: int) -> None:
    """#260: the spaces before and after the optional bracket are possessive, so a long run
    of spaces is not split between them again and again when no platform follows."""
    text = "a" + " " * (length - 2) + "b"

    assert_fast(lambda: redact_contacts(text))
    for handle, expected in [
        ("j.doe.fixit (insta)", f"{MASK})"),
        ("j.doe.fixit(insta)", f"{MASK})"),
        ("j.doe.fixit  [ insta", MASK),
        ("j.doe.fixit\t(\tig", MASK),
        ("j.doe.fixit on insta", MASK),
        ("j.doe.fixit [en tiktok]", f"{MASK}]"),
    ]:
        assert redact_contacts(handle) == RedactionResult(expected, True)


# Vault round 2 on #240: a reverse handle or an address an email or a URL cuts

R4_CUT_CONTACTS = [
    *(contact for contact, _ in CUT_CONTACTS),
    "jdoe1 insta dot com",  # the same cut in ASCII, on base too
    "1250 Ocean Dr at gmail",
    "j.doe.fixit (tiktok.c" + chr(0x093F) + "om",
    "maria_88 on instagram punto c" + chr(0x093F) + "om",
    "742 Evergreen Ter arroba gm" + chr(0x0483) + "ail punto com",
    "88 Coral Way (at) acme (dot) c" + chr(0x0483) + "om",
    "1250 Ocean St.c" + chr(0x0483) + "om",
    "Brickell Ave 1200@gm" + chr(0x0483) + "ail.com",  # the reversed street
    "8800 SW 72nd at gm" + chr(0x0483) + "ail",  # the Miami grid
    "Calle Flagler 742 at gm" + chr(0x0483) + "ail",  # the Spanish street
]
R4_CUT_IDS = [
    *CUT_IDS,
    "ascii_reverse_handle",
    "ascii_street",
    "bracketed_platform",
    "on_platform",
    "spelled_email",
    "bracketed_email",
    "url_after_suffix",
    "reversed_street",
    "grid",
    "spanish_street",
]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("sentence", OVERLAP_SENTENCES, ids=["standalone", "en", "es", "pt"])
@pytest.mark.parametrize("contact", R4_CUT_CONTACTS, ids=R4_CUT_IDS)
def test_r4_reverse_handle_and_street_recovered(
    contact: str, sentence: str, form: Literal["NFC", "NFD"]
) -> None:
    """The email or URL rule runs first and takes the platform ("insta dot com") or the suffix
    ("Dr at gmail"); the handle and the address rules read the text without masks again, so the
    handle and the house join the mask that cut them."""
    text = unicodedata.normalize(form, sentence.format(contact))
    expected = RedactionResult(sentence.format(MASK), True)

    assert redact_contacts(text) == expected
    assert redact_text(text, KnownValues()) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("@jdoe1@acme.c" + chr(0x0483) + "om", MASK),
        ("write @jdoe1@acme.co thanks", f"write {MASK} thanks"),
        ("a@bob@x.com", "a@bob@x.com"),
    ],
)
def test_an_at_sign_that_starts_a_token_may_precede_the_local_part(
    text: str, expected: str
) -> None:
    """The handle written as the address: base left "@acme.co" (the URL rule never starts after
    an "@") and, with a mark in the domain, the part after the mark. Base masks "@jdoe1" as a
    handle, so the floor takes the "@" too. An "@" inside a word stays out ("a@bob@x.com",
    unchanged as on base)."""
    assert redact_contacts(text) == RedactionResult(expected, expected != text)


_PAIR_MARKS = ["", chr(0x0483), chr(0x093F)]
_PAIR_PLATFORMS = ["insta", "ig", "tiktok", "facebook"]
# What the email or the URL reads after the shared word: "insta" + " dot c" + mark + "om".
_PAIR_TAILS = [
    " at gm{m}ail",
    " at gmail dot c{m}om",
    "@gm{m}ail.com",
    " arroba gm{m}ail punto com",
    " (at) acme (dot) c{m}om",
    " en hotm{m}ail",
    " dot c{m}om",
    ".c{m}om",
    " punto c{m}om",
    ".com/jose",
]
_PAIR_CONTACTS = [
    "jdoe1 (insta)",
    "insta: maria_88",
    "@j.doe.fixit",
    "1250 Ocean Dr",
    "Brickell Ave 1200",
    "786 555 0142",
]
_PAIR_EMAILS_AND_URLS = [
    "jose at gm{m}ail",
    "ana.r@gm{m}ail.com",
    "fixjose punto c{m}om",
    "www.fixjose.c{m}om",
]
_PAIR_JOINS = [" ", ", ", " or ", " y ", " / ", "; ", "\n", " ("]
# Cue words: no part of the contact itself, and on base they show beside a mask too.
_PAIR_CUES = frozenset({"at", "dot", "on", "en", "arroba", "punto", "www", "com", *_PAIR_PLATFORMS})


def _contact_pair(rng: random.Random) -> tuple[str, list[str]]:
    """Two contacts side by side, one of them an email or a URL, or sharing a word: the handle's
    platform, the street's suffix or the phone's last group starts an email or a URL ("jdoe1
    insta dot com")."""
    mark = rng.choice(_PAIR_MARKS)
    if rng.random() < 0.5:
        kind = rng.choice(["handle", "street", "phone"])
        if kind == "handle":
            body = rng.choice(["jdoe1 ", "j.doe.fixit (", "maria_88 on ", "bob2smith ["])
            word = rng.choice(_PAIR_PLATFORMS)
        elif kind == "street":
            body = rng.choice(["1250 Ocean ", "742 Evergreen ", "4100 NW 7th ", "8800 SW "])
            word = rng.choice(["Dr", "Ter", "St", "Ave", "Way", "72nd"])
        else:
            body, word = rng.choice(["786 555 ", "(305) 555-", "+1 954 555 "]), "0142"
        tail = word + rng.choice(_PAIR_TAILS).format(m=mark)
        return body + tail, [body + word, tail]
    pair = [
        rng.choice(_PAIR_EMAILS_AND_URLS).format(m=mark),
        rng.choice(_PAIR_CONTACTS + _PAIR_EMAILS_AND_URLS).format(m=mark),
    ]
    rng.shuffle(pair)
    return pair[0] + rng.choice(_PAIR_JOINS) + pair[1], pair


def _shown_words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text)))


def _shown_in(sentence: str, form: Literal["NFC", "NFD"], contact: str) -> set[str]:
    text = unicodedata.normalize(form, sentence.format(contact))
    return _shown_words(redact_contacts(text).text)


def test_adjacent_contact_pairs_never_show_what_each_contact_alone_hides() -> None:
    """Pairs of an email or a URL and a handle, a street, a phone, an email or a URL, side by
    side or sharing a word, with marked and spelled cues, in sentences, NFC or NFD. The
    reference is each contact read alone: a word of a contact the redactor hides alone never
    shows in the pair. That is where base and the ordered pass failed (an email or a URL that
    took a cue left the rest of the contact). The same pairs against base itself (develop's
    redactor) are in the PR: none shows more than base. Two addresses side by side ("1250 Ocean
    Dr y Brickell Ave 1200") read as one street and leave "1200", as on base: no email or URL
    takes part, so they stay out of this test."""
    rng = random.Random(4240)  # noqa: S311 - reproducible test data, not secrets
    exposed: list[tuple[str, set[str]]] = []
    for _ in range(3000):
        pair, contacts = _contact_pair(rng)
        sentence = rng.choice(OVERLAP_SENTENCES)
        form: Literal["NFC", "NFD"] = rng.choice(["NFC", "NFD"])
        in_pair = _shown_in(sentence, form, pair)
        for contact in contacts:
            hidden_alone = _shown_words(contact) - _PAIR_CUES - _shown_in(sentence, form, contact)
            if hidden_alone & in_pair:
                exposed.append((pair, hidden_alone & in_pair))

    assert exposed == []


@pytest.mark.parametrize("length", [5000, 10000])
@pytest.mark.parametrize(
    "unit",
    [
        "jdoe1 insta dot c" + chr(0x0483) + "om 1250 Ocean Dr at gm" + chr(0x0483) + "ail ",
        "12 Main St jose@gmail.com ",
        "jdoe1 (insta) acme.com ",
        "Calle 8 #12 apt 4B 8800 SW 72nd at gmail ",
    ],
    ids=["cut_pairs", "streets_and_emails", "handles_and_urls", "addresses_and_emails"],
)
def test_the_recovery_of_cut_contacts_is_fast(unit: str, length: int) -> None:
    """Dense contacts an email or a URL cuts: the handle and address rules read the text once
    more, and each span finds the next email or URL mask by bisection."""
    text = (unit * (length // len(unit) + 1))[:length]

    assert_fast(lambda: redact_contacts(text))


# Fix round 5 on #240: the safety floor (Cesar's decision). redact_contacts also masks every
# character develop's filter masks (app.redaction_legacy, until #267).

# A comma after the contact: both filters read a period after a handle as part of it, and a
# unit before an ordinary word as prose ("apt 4B tonight").
FLOOR_SENTENCES = [
    "{}",
    "Call me at {}, thanks.",
    "Escríbeme a {}, gracias.",
    "Me liga no {}, obrigado.",
]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("sentence", FLOOR_SENTENCES, ids=["standalone", "en", "es", "pt"])
@pytest.mark.parametrize(("contact", "secret", "masked"), FLOOR_CONTACTS, ids=FLOOR_IDS)
def test_the_floor_hides_what_the_recovery_missed(
    contact: str, secret: str, masked: str, sentence: str, form: Literal["NFC", "NFD"]
) -> None:
    """Vault R3-B1 (a URL or an email takes the contact's number or cue), Gatekeeper F-B1 (the
    street inside a refused match) and F-B2 (the unit beside a recovered handle): develop's
    filter hid them, so the floor does."""
    text = unicodedata.normalize(form, sentence.format(contact))
    expected = RedactionResult(sentence.format(masked), True)

    assert redact_contacts(text) == expected
    assert redact_text(text, KnownValues()) == expected
    assert secret not in expected.text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Email me at jane.doe+repairs@gmail.com please", f"Email me at {MASK} please"),
        ("see site.com/2 new drive belts", f"see {MASK} new drive belts"),
        ("We need 2 Amazon.com Key pads by Friday", f"We need 2 {MASK} Key pads by Friday"),
        ("Call me at jose at gmail tonight.", f"Call me at {MASK} tonight."),
        ("El baño.es muy pequeño", "El baño.es muy pequeño"),
    ],
)
def test_the_floor_keeps_the_prose_both_filters_keep(text: str, expected: str) -> None:
    """The union hides only what one of the two filters hides: words both keep stay."""
    assert redact_contacts(text) == RedactionResult(expected, expected != text)
    assert redaction_legacy.redact_contacts(text).text == expected


@pytest.mark.parametrize("text", ["dot " * 2500], ids=["dot_words_x10000"])
def test_a_dot_chain_past_the_field_cap_takes_develops_time(text: str) -> None:
    """Develop's filter takes about 1.9 s on 10,000 characters of spelled dots; the floor runs
    it, so the budget is its time plus 0.25 s on the dev machine (Cesar's decision on #240 fix
    round 5), measured in the same round and scaled by the reference (#300)."""
    assert_within_the_floor_budget(text)


_FLOOR_MARKS = [chr(0x0483), chr(0x093F), chr(0x0301)]
_FLOOR_FILLERS = [chr(0x200B), chr(0x3164), chr(0x2800), chr(0xFE0F), chr(0x00AD)]
_FLOOR_CUES = [
    *("Call me at ", "email me: ", "find me on ", "text ", "my insta is "),
    *("Llámame al ", "escríbeme a ", "mi correo es ", "búscame en "),
    *("Me liga no ", "meu zap é ", "manda para "),
]
_FLOOR_PREFIXES = [
    *("acme.c{m}om/", "acme.c{m}om@", "site.com/", "www.fixjose.c{m}om/", "jose@", "@"),
    *("linktr.ee/", "x at ", "gm{m}ail ", "jdoe1 ", "Unit 4B ", "apt 4B "),
]
_FLOOR_CONTACTS = [
    *(contact for contact, _, _ in FLOOR_CONTACTS),
    *(contact for contact, _ in CUT_CONTACTS),
    *PHONE_EMAIL_OVERLAPS,
    *_PAIR_CONTACTS,
    *_PAIR_EMAILS_AND_URLS,
    *("jane.doe@gmail.com", "305-555-0199", "(305) 555 0199", "+1 954 555 0142", "@bob_smith"),
    *("$jdoe", "insta: maria_88", "jdoe1 (insta)", "j.doe.fixit on tiktok", "apt 4B", "Unit 4B"),
    *("PO Box 12", "8800 SW 72nd", "Calle 8 #12", "Brickell Ave 1200", "742 Evergreen Ter"),
    *("www.fixjose.com/2", "linktr.ee/x", "maria arroba gmail punto com", "bob at yahoo dot com"),
]
_FLOOR_ENDINGS = ["", ".", ",", " tonight.", " mañana", " hoje.", " please", "!", ")"]


def _floor_text(rng: random.Random) -> str:
    """A sentence of one to three contacts: cued in EN, ES or PT, behind a URL, an email, an
    "@", a unit or a handle that shares their first word, side by side or as adjacent pairs,
    with marks, fillers, fullwidth letters and NFD."""
    mark = rng.choice(_FLOOR_MARKS)
    segments = []
    for _ in range(rng.randint(1, 3)):
        if rng.random() < 0.25:
            segments.append(_contact_pair(rng)[0])
            continue
        segment = rng.choice(_FLOOR_CONTACTS).format(m=mark)
        if rng.random() < 0.5:
            segment = rng.choice(_FLOOR_PREFIXES).format(m=mark) + segment
        if rng.random() < 0.5:
            segment = rng.choice(_FLOOR_CUES) + segment
        segments.append(segment)
    joined = segments[0] + "".join(rng.choice(_PAIR_JOINS) + segment for segment in segments[1:])
    chars = list(joined + rng.choice(_FLOOR_ENDINGS))
    for _ in range(rng.choice([0, 0, 1, 2])):
        chars.insert(rng.randrange(len(chars) + 1), rng.choice(_FLOOR_MARKS + _FLOOR_FILLERS))
    if rng.random() < 0.2:
        chars = [
            chr(ord(char) + 0xFEE0) if char.isascii() and char.isalnum() and rng.random() < 0.3
            else char
            for char in chars
        ]  # fmt: skip
    text = "".join(chars)
    return unicodedata.normalize("NFD", text) if rng.random() < 0.3 else text


def _visible_runs(text: str) -> list[str]:
    """The text between masks: a mask is a run of its dots, however many masks touch."""
    return [run for run in re.split("•+", text) if run]


def test_floor_never_shows_what_legacy_hides() -> None:
    """The safety floor by construction (fix round 5 on #240): on 20,000 seeded sentences no
    character develop's filter hides shows in the output. Each output character is placed in
    the cleaned text through the masks (_hidden); none is inside a mask of the floor, and one
    reading gives exactly the cleaned text with those masks. Without the positions, for that
    reading and for the output, which can mask more (#1014): each run of text it shows is part of
    a run develop's output shows, and the flag holds. The output is cleaned once a reading, so it
    is compared with develop's output cleaned too (an accent typed apart joins its letter)."""
    rng = random.Random(5240)  # noqa: S311 - reproducible test data, not secrets
    exposed: list[tuple[str, str, str]] = []
    for _ in range(20000):
        text = _floor_text(rng)
        cleaned = _clean(text)
        hidden = _hidden(cleaned)
        readings: list[RedactionResult] = []

        def read(text: str, readings: list[RedactionResult] = readings) -> RedactionResult:
            readings.append(_read_contacts(text))
            return readings[-1]

        result = _settled(text, read)  # redact_contacts, its first reading kept
        reading = readings[0]
        legacy = redaction_legacy.redact_contacts(text)
        assert reading.text == _mask_spans(cleaned, hidden)[0]
        shown = set(range(len(cleaned))).difference(*(range(*span) for span in hidden))
        in_floor = shown & set().union(*(range(*span) for span in _floor_masks(cleaned)))
        legacy_runs = _visible_runs(legacy.text)
        beyond = [run for run in _visible_runs(reading.text) if not _within(run, legacy_runs)]
        legacy_runs += _visible_runs(_clean(legacy.text))
        beyond += [run for run in _visible_runs(result.text) if not _within(run, legacy_runs)]
        if in_floor or beyond or (legacy.redacted and not result.redacted):
            exposed.append((text, result.text, legacy.text))

    assert exposed == []


def _within(run: str, runs: list[str]) -> bool:
    return any(run in other for other in runs)


def test_the_floor_reads_develops_text_in_the_same_coordinates() -> None:
    """The span alignment: develop's filter cleans the text exactly as this one does, so the
    floor's masks are positions in the same cleaned text; drawn there, they give develop's
    output (masks compared as runs of dots, touching or not). The known values are masked as
    develop masks them too, so redact_text's floor reads develop's own second pass."""
    rng = random.Random(5241)  # noqa: S311 - reproducible test data, not secrets
    for _ in range(5000):
        text = _floor_text(rng)
        cleaned = _clean(text)
        assert redaction_legacy._clean(text) == cleaned
        floor = _mask_spans(cleaned, _floor_masks(cleaned))[0]
        legacy = redaction_legacy.redact_contacts(text).text
        assert re.sub("•+", MASK, floor) == re.sub("•+", MASK, legacy), ascii(text)
        known = KnownValues(
            emails=(rng.choice(["jane.doe@gmail.com", "ana.r@gmail.com", "x@y.co"]),),
            phones=(rng.choice(["+13055550199", "+17865550142", "+19545550142"]),),
            streets=(rng.choice(["742 Evergreen Terrace", "1250 Ocean Dr"]), "Apt 4B"),
        )
        develop = redaction_legacy.KnownValues(known.emails, known.phones, known.streets)
        ours, theirs = redact_known(text, known), redaction_legacy.redact_known(text, develop)
        assert (ours.text, ours.redacted) == (theirs.text, theirs.redacted), ascii(text)


# Address fields shown to the pro of a paid job (#63, Gatekeeper round 1): contacts masked, the
# address itself kept.

_CUSTOMER = KnownValues(emails=("probe-customer-63@example.com",), phones=("+13055550163",))


@pytest.mark.parametrize(
    "address",
    [
        "742 Evergreen Terrace",
        "Apt 63",
        "Unit 4B, gate code 1234",
        "PO Box 1234",
        "1200 NW 7th St",
        "15500 SW 117th Ave",
        "Calle 8 #1500",
    ],
)
def test_address_contacts_keep_the_address_the_contact_filter_masks(address: str) -> None:
    assert redact_contacts(address).redacted  # an address is a contact in free text
    assert redact_address_contacts(address, _CUSTOMER) == RedactionResult(address, False)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Apt 63; contact jane@example.com", f"Apt 63; contact {MASK}"),
        ("742 Evergreen Terrace; call +13055550963", f"742 Evergreen Terrace; call {MASK}"),
        ("Apt 2 call 305 555 0100", f"Apt 2 call {MASK}"),
        ("Apt 5 www.jdoe.com", f"Apt 5 {MASK}"),
        ("Apt 5 @jdoe", f"Apt 5 {MASK}"),
        ("Apt 5 ig jdoe_1", f"Apt 5 {MASK}"),
        ("jdoe1 insta dot com", MASK),  # a reverse handle the URL mask cut, joined back
        ("3055550100 Main St", f"{MASK} Main St"),
    ],
)
def test_address_contacts_mask_the_contacts(text: str, expected: str) -> None:
    assert redact_address_contacts(text, KnownValues()) == RedactionResult(expected, True)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Apt 63 probe-customer-63", f"Apt 63 {MASK}"),
        ("Orlando 3055 550 163", f"Orlando {MASK}"),
    ],
)
def test_address_contacts_known_values_first(text: str, expected: str) -> None:
    """Forms only the known-value pass reads: without the customer's values they stay."""
    assert redact_address_contacts(text, KnownValues()) == RedactionResult(text, False)
    assert redact_address_contacts(text, _CUSTOMER) == RedactionResult(expected, True)


def test_address_contacts_do_not_mask_the_known_street() -> None:
    known = KnownValues(streets=("742 Evergreen Terrace", "Apt 63"))
    text = "742 Evergreen Terrace, Apt 63"
    assert redact_address_contacts(text, known) == RedactionResult(text, False)


# #528 (found by the #96 review): the glued-code check walked back over the whole run of letters
# and digits for every digit run in it, so "a1" * 1000 cost about 0.16 s a call, and a page of
# 20 such rows over 3 s of one read. The walk now stops at the first digit, so each character
# is read about once per text, in both passes.
LETTER_DIGIT_RUNS: Final = [
    "a1" * 1000,
    "A1" * 1000,
    "1a" * 1000,
    "aB3" * 666,
    ("x" + "A" * 9 + "1") * 200,
    ("Q" * 98 + "7") * 20,
    "word " * 400,
]


class CountingText(str):
    """A text that counts the characters read from it, one per index and each of a slice's."""

    reads: int

    def __new__(cls, value: str) -> "CountingText":
        text = super().__new__(cls, value)
        text.reads = 0
        return text

    def __getitem__(self, key: SupportsIndex | slice) -> str:
        if isinstance(key, slice):
            self.reads += len(range(*key.indices(len(self))))
        else:
            self.reads += 1
        return str.__getitem__(self, key)


@pytest.mark.parametrize("unit", ["a1", "A1", "1a"])
def test_letter_digit_runs_are_fast(unit: str) -> None:
    """The #240 timing cases gain the #528 runs, at 5,000 characters as round one's: quadratic,
    "a1" * 2500 took about a second; the whole text is within the floor budget now."""
    text = unit * 2500
    assert len(text) >= 5000
    assert_within_the_floor_budget(text)


@pytest.mark.parametrize("module", [redaction, redaction_legacy], ids=["filter", "floor"])
@pytest.mark.parametrize("text", LETTER_DIGIT_RUNS, ids=lambda text: text[:6])
def test_the_glued_code_check_reads_each_character_about_once(
    module: ModuleType, text: str
) -> None:
    counted = CountingText(text)

    for match in module.DIGIT_RUN.finditer(counted):
        module._glued_to_a_code(match)

    assert counted.reads <= 3 * len(text), f"{counted.reads} reads of {len(text)} characters"


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("WH3055550199", False),  # an uppercase code prefix: a serial, not a phone
        ("cell3055550199", True),  # a cue word glued to the number
        ("x9" + "A" * 40 + "3055550199", False),  # a digit far back in the run: a code
        ("q" + "A" * 40 + "3055550199", True),  # a lowercase letter far back: not all uppercase
        ("ab3055550199 and AB12 then 3055550188", True),
    ],
)
def test_the_glued_code_rule_reads_the_whole_run(text: str, masked: bool) -> None:
    """The walk back stops at the first digit, but what it decides is unchanged: the whole run
    before the number counts, however long."""
    assert (MASK in redact_text(text, KnownValues()).text) is masked
    floor = redaction_legacy.redact_text(text, redaction_legacy.KnownValues())
    assert (MASK in floor.text) is masked


@pytest.mark.parametrize("module", [redaction, redaction_legacy], ids=["filter", "floor"])
@pytest.mark.parametrize(
    ("prefix", "code"),
    [
        ("WH", True),  # uppercase: a model or serial code
        ("1Z999AA", True),  # letters and digits: a tracking code
        ("cell", False),  # a cue word
        ("CELL", False),  # a cue word, whatever its case
        ("ab", False),  # a word
        ("Ab", False),  # a capitalized word
        ("x9" + "A" * 40, True),  # a digit far back in the run
        ("q" + "A" * 40, False),  # a lowercase letter far back: not all uppercase
        ("A" * 40, True),
    ],
)
def test_the_glued_code_decision_of_each_pass(module: ModuleType, prefix: str, code: bool) -> None:
    """Each pass's own decision (the end-to-end mask above is the union of both passes)."""
    *_, match = module.DIGIT_RUN.finditer(prefix + "3055550199")  # the number's run

    assert module._glued_to_a_code(match) is code


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "Paid 2 of 3 on 12/03 at 8:30: $350 back",
        "Replaced a 2\u00d74 stud \u2013 photos 2 and 3",
        f"{MASK} replaced a 2\u00d74 stud \u2013 photos 2 and 3",
    ],
    ids=["empty", "ordinary", "with a dimension", "with a mask"],
)
def test_text_to_store_with_no_contact_is_as_typed(typed: str) -> None:
    assert without_contacts(typed) == typed


def test_text_to_store_that_already_has_a_mask_is_masked_too() -> None:
    """Staff can paste a masked text and type a contact beside it (#984)."""
    stored = without_contacts(f"{MASK} wrote again from ana@example.com")

    assert stored == f"{MASK} wrote again from {MASK}"


SHARED: Final = pytest.mark.parametrize(
    "shared",
    [
        lambda text: redact_contacts(text).text,
        lambda text: redact_text(text, KnownValues()).text,
        lambda text: redact_address_contacts(text, KnownValues()).text,
        without_contacts,
    ],
    ids=["contacts", "text", "address", "to store"],
)


@SHARED
@pytest.mark.parametrize("contacts", range(1, _MOST_READINGS))
def test_what_the_redactor_returns_is_stable(
    monkeypatch: pytest.MonkeyPatch, shared: Callable[[str], str], contacts: int
) -> None:
    """Whatever the readings it needs (here one for each contact), and the words around the
    contacts stay (#1014)."""

    def first_contact(text: str, *, addresses: bool = True) -> list[tuple[int, int]]:
        start = text.find("<contact>")
        return [] if start < 0 else [(start, start + len("<contact>"))]

    monkeypatch.setattr(redaction, "_hidden", first_contact)
    shown = shared("the leak" + " <contact>" * contacts + " again")

    assert shown == "the leak" + f" {MASK}" * contacts + " again"
    assert shared(shown) == shown


def one_a_reading(text: str) -> RedactionResult:
    return RedactionResult(text.replace("<contact>", MASK, 1), "<contact>" in text)


@pytest.mark.parametrize(
    ("typed", "shown"),
    [
        ("the leak/<contact> again", f"the leak/{MASK} again"),
        ("the leak/<contact>/<contact> again", f"the leak/{MASK}/{MASK} again"),
        ("the leak/<contact>/<contact>/<contact> again", f"the {MASK} again"),
        ("the leak/" + "<contact>/" * 200 + " again", f"the {MASK} again"),
    ],
    ids=["one", "two", "three", "many"],
)
def test_a_word_that_still_changes_is_masked_whole(typed: str, shown: str) -> None:
    """And only that word: the time has a limit, and the rest of the text is not lost (#1014)."""
    assert _settled(typed, one_a_reading) == RedactionResult(shown, True)


def test_a_text_that_does_not_settle_is_the_mask_alone() -> None:
    """After a fixed number of readings: nothing still changing is shown or stored (#1014)."""
    read: list[str] = []

    def never_settled(text: str) -> RedactionResult:
        read.append(text)
        return RedactionResult(f"{text} {len(read)}", True)

    assert _settled("the leak", never_settled) == RedactionResult(MASK, True)
    assert len(read) == _MOST_READINGS


def test_a_text_with_no_contact_is_read_once() -> None:
    read: list[str] = []

    def nothing_found(text: str) -> RedactionResult:
        read.append(text)
        return RedactionResult("a 2-4 stud", False)

    assert _settled("a 2\u00d74 stud", nothing_found) == RedactionResult("a 2-4 stud", False)
    assert len(read) == 1


def test_a_reading_that_changes_nothing_ends_it() -> None:
    """A mask masked again is the same text."""
    read: list[str] = []

    def the_same(text: str) -> RedactionResult:
        read.append(text)
        return RedactionResult(f"call {MASK}", True)

    assert _settled("call <contact>", the_same) == RedactionResult(f"call {MASK}", True)
    assert len(read) == 2
