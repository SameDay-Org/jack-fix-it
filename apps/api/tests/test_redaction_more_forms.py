"""The contact redactor, more forms (#978): the rules that joined those of #962 on top of the older
ones (app.redaction._MORE_STEPS), and the care they take in an address field.

Each rule has a set it masks and a set of ordinary lines it leaves alone: lists, sums, sizes,
fittings, percentages, dates, model codes, plates, people talking about their mail, and the units,
buildings and gates of an address. Every contact is made up: area code 245 is nobody's, the lines
0100 to 0199 of exchange 555 are kept for fiction, and the numbers of other countries are runs of
digits like 123 4567 or 612 345 678.
"""

import random
from typing import Final

import pytest

from app.redaction import (
    MASK,
    KnownValues,
    RedactionResult,
    _clean,
    redact_address_contacts,
    redact_contacts,
    redact_text,
)
from tests.test_redaction import KNOWN, assert_fast, assert_within_the_floor_budget
from tests.test_redaction_separators import MARK_IDS, MARKS, TITLO

NO_SUM: Final = [mark for mark in MARKS if mark not in "$+"]
NO_SUM_IDS: Final = [f"mark_{number}" for number in range(len(NO_SUM))]


def assert_masked(sentence: str, contact: str) -> None:
    """The contact goes, whole, and the sentence stays."""
    text = sentence.format(contact)
    assert redact_contacts(text) == RedactionResult(_clean(sentence.format(MASK)), True), text


def assert_as_typed(text: str) -> None:
    assert redact_contacts(text) == RedactionResult(_clean(text), False), text


def in_an_address(text: str) -> RedactionResult:
    return redact_address_contacts(text, KnownValues())


def lines(rows: list[str] | list[tuple[str, str]] | list[tuple[str, str | None]]) -> list[str]:
    """Neutral ids: a failing row is found by its number."""
    return [f"line_{number}" for number in range(len(rows))]


# --- Phones of Latin America and Spain -------------------------------------------------------

MOBILES: Final = [
    ("0414", "123", "4567"), ("0424", "1234567"), ("0412", "123", "45", "67"),
    ("0416", "123", "4567"), ("0426", "1234567"), ("53", "5123", "4567"), ("53", "5", "1234567"),
    ("53", "5", "123", "4567"), ("53", "5", "123", "45", "67"),
]  # fmt: skip
ABROAD: Final = [
    ("+58", "414", "123", "4567"), ("+58", "0414", "1234567"), ("+58", "212", "123", "4567"),
    ("0058", "414", "1234567"), ("01158", "414", "123", "4567"), ("+53", "5", "1234567"),
    ("+53", "5123", "4567"), ("+57", "300", "123", "4567"), ("+57", "1", "123", "4567", "89"),
    ("+52", "55", "1234", "5678"), ("+52", "1", "55", "1234", "5678"),
    ("+34", "612", "345", "678"), ("+51", "912", "345", "678"), ("+51", "1", "234", "5678"),
    ("+56", "9", "1234", "5678"), ("+56", "2", "1234", "5678"), ("+54", "11", "1234", "5678"),
    ("+54", "9", "11", "1234", "5678"), ("+55", "11", "1234", "5678"),
    ("+55", "11", "91234", "5678"), ("+502", "5123", "4567"), ("+503", "7123", "4567"),
    ("+504", "9123", "4567"), ("+505", "8123", "4567"), ("+506", "8123", "4567"),
    ("+507", "6123", "4567"), ("+509", "3123", "4567"), ("+591", "7123", "4567"),
    ("+593", "2", "123", "4567"), ("+593", "99", "123", "4567"), ("+595", "21", "123", "456"),
    ("+595", "981", "123", "456"), ("+598", "94", "123", "456"), ("+598", "2", "123", "4567"),
]  # fmt: skip


@pytest.mark.parametrize("mark", NO_SUM, ids=NO_SUM_IDS)
def test_a_mobile_of_these_countries_is_masked_whole(mark: str) -> None:
    joints = (mark, mark * 2, f"{mark} ", f" {mark} ")
    for number, groups in enumerate(MOBILES + ABROAD, start=NO_SUM.index(mark)):  # in turns
        assert_masked("it is {} if you need it", joints[number % 4].join(groups))


def test_the_code_of_a_country_may_stand_in_brackets() -> None:
    for phone in (
        "+(34) 612 345 678", "+(507) 6123-4567", "+(56) 9 1234 5678", "+[58];414;123;4567",
        "+ (34) 612 345 678", "+ 58;414;123;4567", "011 (34) 612 345 678", "00 (34) 612;345;678",
    ):  # fmt: skip
        assert_masked("it is {} if you need it", phone)


def test_a_number_after_a_phone_from_abroad_stays() -> None:
    for groups in ABROAD:
        for joint in (" ", ", ", ";"):
            assert_masked("it is {}, 3 bedrooms need paint", joint.join(groups))


@pytest.mark.parametrize(
    ("sentence", "phone"),
    [
        ("it is {} if you need it", "0414;12;345;67"),  # glued by its marks
        ("it is {} if you need it", "0414, 1, 023, 456"),  # no amount starts with 0
        ("it is {} if you need it", "0414; 1; 2; 3; 4; 5; 6; 7"),  # one digit at a time
        ("it is {} if you need it", "53 51 02 34 56"),  # in pairs
        ("it is {} if you need it", "53.51.02.34.56"),
        ("it is {} if you need it", "04141234567"),  # with no joint at all
        ("mi cel es {}, gracias", "0414, 12, 345, 67"),  # after a phone word
        ("mi cel es {}, gracias", "53, 51, 12, 34, 56"),
        ("MOVIL{}", "0414;12;345;67"),  # also glued to it
    ],
)
def test_the_signs_of_a_mobile_without_its_usual_groups(sentence: str, phone: str) -> None:
    assert_masked(sentence, phone)


NO_MOBILES: Final = [
    # Lists, sizes and stock.
    "the sizes are 0414, 12, 345, 67 so far",
    "the codes are 0412, 0424 and 0416",
    "sizes 53-54-55-56-57 in stock",
    "sizes 53, 54, 55, 56, 57 in stock",
    "sizes 53, 55, 02, 04, 06 in stock",
    "sizes 53 550 600 75 in stock",
    "sizes 0414, 1, 0, 234, 56 so far",
    "sizes 0414,12,345,67 so far",
    "jobs 53;4501;4502 are done",
    "jobs 153;5501;5502 are done",
    "Building 53: 5301, 5302",
    "Units 0412, 0404, 413",
    "0412 & 0414: 9:00-10:30",
    "invoices 0051, 0052, 0053",
    "invoices 0053, 0054, 0055",
    "permits 0053, 1234, 5678",
    # Too few or too many digits, or a code that no mobile has.
    "it is 0414;123;456 if you need it",
    "it is 0414;123;45678 if you need it",
    "it is 10414;123;4567 if you need it",
    "it is 0413;123;4567 if you need it",
    "it is 0434;123;4567 if you need it",
    "it is 53;5123;456 if you need it",
    # A number that starts as no phone of the country does.
    "it is +57;000;123;4567 if you need it",
    "it is +34;112;145;678 if you need it",
    "it is +34;112;145;67 if you need it",
    "it is +502;1123;4567 if you need it",
    "it is +51;012;345;678 if you need it",
    # Sums, prices, sizes and degrees.
    "it is 2+34;612;345;678 in all",
    "it was $53, 5120, 6400 in all",
    "it was 53, 5120, 6400$ in all",
    "it was 53, $5120, $6400 in all",
    "extras this week: +57 +300 +123 +4567",
    "extras this week: +57, $300, $123, $4567",
    "Extras +550, 245, 318, 900",
    "Extras +570, 245, 318, 900",
    "Extras +583, 245, 318, 900",
    "Extras +341, 245, 318, 90",
    "Extras +531, 245, 318, 9",
    "Extras +510, 245, 318, 9",
    "Total: +550.50, 87.50, 60.00",
    "DP +55.5/-60.1, 58.3/-62.4",
    "today it was +34, 30, 29, 31, 35 degrees",
    "At 8:00 53, 57, 58, 60, 55 F.",
    "it is 1.0053;5123;4567 in all",
    "it is 1,0053;5123;4567 in all",
    "+58, 120, 345",
    # Dates and times.
    "meetings at 0800, 0930, 1045",
    "9:00 5201, 5202\n10:00 5203, 5204\n11:00 5205, 5206",
    "Ticket 0414: 9:00-11:00 window confirmed.",
    "Job 0412: 8:00-10:00",
    "Turno 0412, 5/01/2027, sin confirmar.",
    "Invoice 0424, 1/05/2027, $1,250",
    "House 53 5/15/2027 9 am",
    "Trabajo 53: 5/01/2027 9:00, cliente avisado.",
    # Models and serials.
    "model WH0414;120;3300 on the plate",
    "Serial A0053 2455 5013",
    "Serial SN0034245550134 on the plate.",
]


@pytest.mark.parametrize("text", NO_MOBILES, ids=lines(NO_MOBILES))
def test_numbers_that_are_none_of_these_mobiles_stay(text: str) -> None:
    assert_as_typed(text)


# --- The last seven digits together ----------------------------------------------------------


@pytest.mark.parametrize("mark", MARKS, ids=MARK_IDS)
def test_seven_digits_glued_to_the_area_code_are_masked_whole(mark: str) -> None:
    for joint in (mark, mark * 2):
        for phone in (f"245{joint}3187642", f"+1 245{joint}3187642"):
            assert_masked("it is {} if you need it", phone)


def test_an_area_code_and_seven_digits() -> None:
    for joint in (", ", "; ", " | ", " & "):
        assert_masked("call me at {}, thanks", f"245{joint}3187642")
        assert_masked("it is {} if you need it", f"(245){joint}3187642")
        assert_masked("it is {} if you need it", f"+1 245{joint}3187642")
    assert_masked("it is {} if you need it", "1245;3187642")
    assert_masked("call me at {} sq ft and more", "482, 6972106")
    for text in (
        "permit 482, 6972106 is closed", "aisle 412; 5550142 is the permit",
        "box 412 | 5550106", "it is 482, 0972106 on the plate", "it is 145;3187642 on the plate",
        "model RX482;6972106 on the plate", "it is 482;69721061 on the plate",
        "it is 482;6972106 sq ft",
    ):  # fmt: skip
        assert_as_typed(text)


# --- What stands beside a phone --------------------------------------------------------------

USUAL: Final = [
    "245-318-7642", "245.318.7642", "245/318/7642", "245 318 7642", "245 318-7642", "245-3187642",
    "245 3187642", "2453187642", "(245) 318-7642", "(245)318-7642", "(245)-318-7642",
    "( 245 ) 318 7642", "[245] 318 7642", "+1 245 318 7642", "1-245-318-7642", "1 (245) 318-7642",
    "12453187642", "+12453187642",
]  # fmt: skip
BESIDE: Final = [
    "{} 10% off",
    "call me at {} 20% off this week",
    "{}\n15% de descuento",
    "{} 100% free estimates",
    "{} yard work",
    "text {} yard cleanups",
    "{} tons of experience",
    "{} ton of jobs open",
    "{} Metro Plumbing",
    "{}\nTons of experience",
    "{}\nfeet first",
    "Unit B2 {}",
    "Unit B12 {} please",
    "Unit A1-204 {}",
    "Apto B3/305 {}",
    "Bldg A1 {}",
    "C201 {}",
    "License CFC1000245\n{}",
    "Unit B2 {}. 3 ft of pipe",
    "Unit B2 {} in the afternoon",
    "LLAMAR{}URGENTE",
]


@pytest.mark.parametrize("sentence", BESIDE, ids=lines(BESIDE))
def test_a_phone_is_masked_whatever_stands_beside_it(sentence: str) -> None:
    for phone in USUAL:
        assert_masked(sentence, phone)


def test_a_number_before_a_measure_word() -> None:
    for phone in ("(245) 318-7642", "+1 245-318-7642", "245-318-0142", "245 3187642", "2453187642"):
        assert_masked("it is {} sq ft and more", phone)
    assert_masked("call me at {} amps and more", "245-318-7642")
    assert_masked("it is {} sq ft and more", "( 2453187642")
    assert_masked("{} square footage is 900", "245-318-7642")
    for text in (
        "it is 595-635-3870 mm", "rooms of 245 318 1764 square feet", "a run of 245 318 1764 yards",
        "100 / 200 / 1500 sq ft", "24 318 7642 lbs",
    ):  # fmt: skip
        assert_as_typed(text)


def test_the_phone_words_in_capitals_are_no_model_code() -> None:
    for word in ("MOBILE", "SMS", "LLAMAR", "WSP", "TELEPHONE"):
        for phone in ("245-318-7642", "2453187642", "245;318;7642", "245;3187642"):
            assert_masked(f"{word}{{}} ok", phone)


def test_a_telephone_sign_is_a_phone_word() -> None:
    for sign in (0x260E, 0x1F4DE, 0x1F4F1):
        for phone in ("0414, 12, 345, 67", "245, 3187642", "245, 318, 1764"):
            assert_masked(f"{chr(sign)} {{}} thanks", phone)
        assert_masked(f"{chr(sign)} {{}} lbs of tile", "245-318-7642")
        assert_masked(f"{chr(sign)} {{}} thanks", "245, 315, 7640")
        for text in (
            "245, 315, 1760 thanks", "245, 315, 7640 dollars", "at the gate, sizes 245, 318, 1764",
        ):  # fmt: skip
            assert_as_typed(f"{chr(sign)} {text}")


NO_PHONES: Final = [
    # Models, serials, orders and tracking numbers.
    "MODEL145-018-7642 on the plate",
    "SERIAL1450187642 on the plate",
    "the plate says SN2457245013 on it",
    "model WH245-724-5013 on the plate",
    "part A1-245-724-5013 on it",
    "plate A1/2457245013 on it",
    "order 245-5550142-3187642 is late",
    "s/n 422523 3124",
    "UPS tracking 1Z 999 AA1 01 2345 6784",
    "Drill DCD771C2 1001234567 at Home Depot",
    "the plate says X9 on it",
    "B2",
    "it is 245-318-76421 on the plate",
    "call 112453187642 sq ft in all",
    # An area code or an exchange that no phone has.
    "it is 295;318;7642 if you need it",
    "it is 245;118;7642 if you need it",
    "it is 211;318;7642 if you need it",
    # The rows of a plate.
    "Serial 2457245013\nVolts 208/230\nAmps 22",
    "Serial 1907245013\nVolts 208/230\nAmps 22",
    # Sizes, volts and other units.
    "CAT6 250 325 1000 ft",
    "CAT6 245 350 1000ft in all",
    "SEER2 14 16 18 20 22",
    "20 T8 240 277 4000K tubes",
    "Need 20 T8 120/277 4000K tubes",
    "Fan motor M51 208-230 1075 RPM 1/4 HP",
    "Motor E145 208-230/460 3 ph",
    "Breaker QO260 120/240 60 10kA",
    "firmware V2 192.168.10.25",
    "a 2453187642btu unit",
    "it is 245 318 7642 metros",
    # Percentages, prices and dates.
    "it went up 1000000000% lol",
    "it is 2457245013% more",
    "it grew 245, 318, 7642% so far",
    "from 245-318.7642 10% off",
    "332 520 1050% more",
    "it is 245 318 20% more",
    "7% 8% 9%",
    "245;3187642% off",
    "sizes 245, 318, 1764 in stock",
    "450 650 1250 20% deposit",
    "were 245 319 1799 20% off",
    "the quotes were $245 318 1764 10% less",
    "Tile 120 144 1800 10% waste",
    "Labor 450 320 1200 (50% now)",
    "Payment plan:\n12/28/2026 1250 50%\n1/15/2027 1250 50%",
    "Deposito 28/12/2026 1500 30%, 15/01/2027 1750 35%, final 01/02/2027 1750 35%",
    "Room 214 1/08/2027 75% painted",
    "Unit B2 12/28/2026 1400",
    "A245 12/28/2026 1250.00\nA246 12/29/2026 1340.00",
]


@pytest.mark.parametrize("text", NO_PHONES, ids=lines(NO_PHONES))
def test_codes_sizes_and_percentages_stay(text: str) -> None:
    assert_as_typed(text)


# --- Phones in words -------------------------------------------------------------------------

IN_WORDS: Final = [
    ["two", "four", "five", "three", "one", "eight", "seven", "six", "four", "two"],
    ["dos", "cuatro", "cinco", "tres", "uno", "ocho", "siete", "seis", "cuatro", "dos"],
]


@pytest.mark.parametrize("mark", MARKS, ids=MARK_IDS)
def test_a_phone_in_words_is_masked_whole(mark: str) -> None:
    for words in IN_WORDS:
        area, exchange, line = " ".join(words[:3]), " ".join(words[3:6]), " ".join(words[6:])
        for joint in (mark, f"{mark} ", f" {mark} "):
            assert_masked("it is {} if you need it", joint.join(words))
            assert_masked("it is {} if you need it", joint.join((area, exchange, line)))
            assert_masked("it is {} if you need it", joint.join(("245", exchange, "7642")))
            assert_masked("it is {} if you need it", joint.join((area, "318", line)))
            assert_masked("it is {} if you need it", joint.join((area, "3187642")))


@pytest.mark.parametrize(
    ("sentence", "phone"),
    [
        ("it is {} if you need it", "2;4;5;three;one;eight;7;6;4;2"),
        ("it is {} if you need it", "1;2;3;three;one;eight;seven;six;four;two"),
        ("it is {} if you need it", "2º four º five º three º one º eight º 7º 6º four º two"),
        ("it is _{}_ if you need it", "two_four_five_three_one_eight_seven_six_four_two"),
        ("it is {}; 3 bedrooms", " ".join(IN_WORDS[0])),
        ("it is {}; 3 bedrooms, 2 baths", ";".join(IN_WORDS[0])),
        ("I have 3; {}", " ".join(IN_WORDS[0])),
    ],
    ids=[f"line_{number}" for number in range(7)],
)
def test_the_numerals_beside_a_phone_in_words(sentence: str, phone: str) -> None:
    assert_masked(sentence, phone)


NO_WORDED_PHONES: Final = [
    "I need one 1/2, two 3/4, three 1/4, one 3/8 couplings",
    "I need one 1 / 2, two 3 / 4, three 1 / 4, one 3 / 8 couplings",
    "necesito dos 1/2, uno 3/4, tres 3/8, dos 1/4 para el baño",
    "one 2-1/2 | two 1-1/4 | three 1 / 2 | one 3 / 4",
    "ratings 5;4;5;5;3;4;5;5;4;5;4 so far",
    "2º 4º 5º 3º 1º 8º 7º 6º 4º 2",
    "rooms one/two/three/four are done",
    "one; two; three; four; five; six; seven; eight; nine",
    "1) three\n2) two\n3) one\n4) zero\n5) two",
    "stone two four five three one eight seven six four",
    "two four five three one eight seven six four twofold",
    "1) tres\n2) dos\n3) uno\n4) cero\n5) dos",
    "1: two, 2: one, 3: three, 4: two, 5: one",
]


@pytest.mark.parametrize("text", NO_WORDED_PHONES, ids=lines(NO_WORDED_PHONES))
def test_words_and_digits_that_are_no_phone_stay(text: str) -> None:
    assert_as_typed(text)


# --- Emails ----------------------------------------------------------------------------------


@pytest.mark.parametrize("mark", MARKS, ids=MARK_IDS)
def test_an_email_with_marks_around_its_joints_is_masked_whole(mark: str) -> None:
    for at, dot in (("at", "dot"), ("arroba", "punto"), ("AT", "DOT")):
        for domain in ("gmail", "acme"):
            for typed in (
                f"analopez{mark}{at}{mark}{domain}{mark}{dot}{mark}com",
                f"analopez {mark}{at}{mark} {domain} {mark}{dot}{mark} com",
                f"analopez{mark} {at} {mark}{domain}{mark} {dot} {mark}com",
            ):
                assert_masked("send it to {} please", typed)


OTHER_JOINTS: Final = [
    "analopez(@)acme(.)com", "analopez (@) acme (.) com", "analopez[@]acme[.]com",
    "analopez{ @ }acme{ . }com", "analopez<@>acme.com", "analopez@acme(.)com",
    "analopez%40acme.com", "analopezatgmaildotcom", "ana.lopez88atgmaildotcom",
    "5%analopezatgmaildotcom", "anaatgmaildotcom", "analopezatyahoodotnet",
    "analopezarrobahotmailpuntocom", "analopezarrobahotmailpuntoes", "analopez#gmail com",
    "analopez#gmail,com", "analopez#gmailcom", "analopez # yahoo com", "analopez#gmail net",
    "analopez#gmail, com", "analopez#gmail ,com", "analopez;;at;acme;dot;com",
    "analopez--at--acme--dot--com", "analopez---at---acme---dot---com", "analopez-at-acme-dot-es",
    "analopez, arroba, acme, punto, es", "analopez-en-gmail.com",
    f"b{TITLO}-analopez -at- acme -dot- com", "analopez;yahoo-dot-es", "analopez # gmail-dot-es",
]  # fmt: skip


@pytest.mark.parametrize("typed", OTHER_JOINTS, ids=lines(OTHER_JOINTS))
def test_the_other_joints_of_an_email(typed: str) -> None:
    assert_masked("send it to {} please", typed)


@pytest.mark.parametrize("mark", ["-", "--", ".", "..", "%", ".-"])
def test_a_mark_before_an_email_does_not_show_it(mark: str) -> None:
    for typed in (
        "analopez@acme.com", "88analopez@acme.com", "analopez at acme dot com",
        "analopez at acme dot net", "analopez at acme dot org", "analopez at acme dot edu",
        "analopez at acme dot gov", "analopez at gmail.com", "analopez en gmail com",
        "analopez en gmail, com", "analopez arroba acme punto es", "analopez#gmail.com",
        "ana_lopez on gmail", "yahoo.com: ana_lopez",
    ):  # fmt: skip
        assert_masked(f"send it to {mark}{{}} please", typed)
        assert_masked(f"{mark}{{}}", typed)


NEAR: Final = [
    "{name} de {provider}", "{name} del {provider}", "{name} on {provider}",
    "{name} from the {provider}", "{name}, it is on {provider}", "{name} y es de {provider}",
    "{name} and it is my {provider}", "{name} is my {provider}", "{name} is a {provider}",
    "{name} es mi correo de {provider}", "{name} es una cuenta de {provider}",
    "{name} at my {provider}", '{name} "de" {provider}', "{name},  de {provider}",
    "{provider}: {name}", "{provider} - {name}", "{provider}={name}", "{provider} > {name}",
    "{provider} user {name}", "{provider} is {name}", "{provider} es {name}",
    "{provider}, usuario {name}", "{provider} como {name}", "{provider} address is {name}",
    "{provider} one is {name}",
]  # fmt: skip
NAMES: Final = [
    "analopez88", "ana.lopez", "Ana.Lopez", "ana_lopez", "luis.gil", "rosa.de.la.cruz",
    "peña.pro.305", "jdoe1", "v.lopez", "v_lopez", "v.perez88", "victor.lopez", "mac.rodriguez",
    "macarena88", "winston_88", "es.perez88", "one.perez88", f"ana{TITLO}_lopez",
]  # fmt: skip


@pytest.mark.parametrize("form", NEAR, ids=[f"form_{n}" for n in range(len(NEAR))])
def test_a_mailbox_and_its_provider_are_masked_whole(form: str) -> None:
    for name in NAMES:
        for provider in ("gmail", "Hotmail", "yahoo.com", "outlook dot com"):
            assert_masked("send it to {} please", form.format(name=name, provider=provider))


CURLY: Final = chr(0x2019)
WORDS_AFTER_A_MAILBOX: Final = [
    "de mi", "del", "from my", "on my", "at my", "en mi", "is my", "es mi", "its my", "it's my",
    f"it{CURLY}s my", "servidor", "y es de", "and it is my", "it is on", "is on", "is an",
    "es un", "is the", "es el", "es cuenta", "is account", "es correo", "is email", "is mail",
    "is user", "es usuario", "is from", "is at", "es del", "es en", "is a my mail from",
]  # fmt: skip


@pytest.mark.parametrize("words", WORDS_AFTER_A_MAILBOX, ids=lines(WORDS_AFTER_A_MAILBOX))
def test_each_word_between_a_mailbox_and_its_provider(words: str) -> None:
    assert_masked("send it to {} please", f"ana_lopez {words} gmail")
    assert_masked("send it to {} please", f"ana_lopez, {words}: gmail")
    assert_masked("send it to {} please", f"ana_lopez - {words}  gmail")


WORDS_AFTER_A_PROVIDER: Final = [
    "one", "account", "cuenta", "address", "user", "usuario", "is", "es", "estoy", "como", "as",
]  # fmt: skip


@pytest.mark.parametrize("word", WORDS_AFTER_A_PROVIDER, ids=lines(WORDS_AFTER_A_PROVIDER))
def test_each_word_between_a_provider_and_its_mailbox(word: str) -> None:
    for provider in ("gmail", "yahoo.com", "yahoo.net", "yahoo.es", "yahoo.mx", "yahoo.me"):
        assert_masked("send it to {} please", f"{provider} {word} ana_lopez")
        assert_masked("send it to {} please", f"{provider} {word} {word}.lopez")
        assert_masked("send it to {} please", f"{provider} {word} {word}-ana_lopez")


def test_the_mail_of_an_internet_company() -> None:
    for company in ("comcast", "bellsouth", "earthlink", "Verizon", "ATT"):
        assert_masked("send it to {} please", f"analopez88 on {company}.net")
        assert_masked("send it to {} please", f"{company}.net: ana_lopez")
        assert_as_typed(f"the modem_2 is from {company}, not mine")


def test_a_mailbox_typed_in_capitals() -> None:
    assert_masked("{}", "ANALOPEZ88 DE GMAIL")
    assert_masked("send it to {}", "ANA_LOPEZ on gmail")
    assert_masked("send it to {}", "YAHOO.COM: ANALOPEZ88")
    assert_as_typed("the RTH9585WF is on my gmail")
    assert_as_typed("the BLD2026-024555 is on my gmail")


def test_a_mark_in_the_name_of_the_provider() -> None:
    for typed in (
        f"ana_lopez on gm{TITLO}ail", f"gm{TITLO}ail: ana_lopez", f"analopezatgm{TITLO}aildotcom",
        f"analopez-at-gm{TITLO}ail-dot-com", f"analopez-at-acme-dot-c{TITLO}om",
        f"analopez;gm{TITLO}ail com",
    ):  # fmt: skip
        assert_masked("send it to {} please", typed)


FILE_ENDINGS: Final = [
    "pdf", "jpg", "jpeg", "png", "heic", "heif", "webp", "gif", "tif", "tiff", "doc", "docx", "xls",
    "xlsx", "ppt", "pptx", "csv", "txt", "rtf", "odt", "pages", "numbers", "key", "zip", "rar",
    "mov", "mp3", "mp4", "avi", "m4a", "wav", "htm", "html", "eml", "msg", "dwg", "dxf", "skp",
    "exe",
]  # fmt: skip
THINGS: Final = [
    "img", "dsc", "scan", "file", "doc", "foto", "fotos", "photo", "photos", "pic", "pics",
    "video", "videos", "album", "folder", "carpeta", "plan", "plano", "invoice", "factura",
    "estimate", "presupuesto", "quote", "cotizacion", "cotización", "proposal", "propuesta", "bid",
    "scope", "receipt", "recibo", "contract", "contrato", "order", "permit", "permiso", "ticket",
    "job", "page", "room", "unit", "apt", "apto", "iphone", "ipad", "ios", "android", "win",
    "windows", "office", "galaxy", "samsung", "pixel", "mac", "chrome", "laptop", "tablet", "phone",
    "pc", "tv", "wifi", "step", "paso", "error", "version", "v", "no", "nro", "num",
]  # fmt: skip


def test_each_file_and_thing_that_is_no_mailbox() -> None:
    for ending in FILE_ENDINGS:
        assert_as_typed(f"the kitchen_2.{ending} is on my gmail")
        assert_as_typed(f"the KITCHEN_2.{ending.upper()} is on my gmail")
    for thing in THINGS:
        for number in ("_2024", "2024", "-2024", ".2024"):
            assert_as_typed(f"the {thing}{number} is on my gmail")
        assert_as_typed(f"the {thing.upper()}_2024 is on my gmail")
        assert_as_typed(f"the yahoo one is {thing}_2024")


STARTS: Final = [
    "the", "this", "that", "these", "those", "there", "here", "they", "you", "your", "its", "can",
    "could", "would", "please", "thank", "thanks", "sent", "send", "check", "look", "open", "call",
    "let", "need", "but", "and", "yes", "hello", "also", "what", "when", "where", "how", "who",
    "why", "not", "see", "then", "have", "has", "are", "was", "did", "does", "esta", "está", "este",
    "esto", "estas", "estos", "ese", "esa", "eso", "los", "las", "una", "que", "qué", "como",
    "cómo", "cuando", "por", "para", "pero", "hola", "gracias", "puede", "puedes", "necesito",
    "tengo", "tiene", "hay", "ahora", "aqui", "aquí", "tambien", "también", "enviado",
]  # fmt: skip


def test_two_sentences_without_the_space_between_them() -> None:
    for word in STARTS:
        assert_as_typed(f"it is ready.{word} is my gmail")
        assert_as_typed(f"it is ready.{word.capitalize()} is my gmail")
        assert_as_typed(f"the yahoo one is Done.{word} it")
    for text in (
        "te lo mando.Gracias, el gmail no me abre", "it was good.Thanks is my gmail ok?",
        "it was good.Nobody is my gmail", "Yes.That is my gmail", "Hola.Este es mi gmail",
        "Thanks.Sent from Yahoo Mail for iPhone", "Ok.Thanks.Sent from AOL on Android",
        "Gracias.Enviado de Yahoo Mail", "Hi.wifi is from Comcast",
        "Mr.Lopez is from Comcast, let him in please.",
        "my internet from Verizon is down.need someone today", "comcast is out.they come friday",
    ):  # fmt: skip
        assert_as_typed(text)


NO_MAILBOXES: Final[list[tuple[str, str | None]]] = [
    # Nothing is masked: files, things and people talking about their mail.
    ("the wifi is guest_2024 and gmail works", None),
    ("covid19 and outlook", None),
    ("invoice_0142 is on my gmail", None),
    ("Invoice No.0134 from outlook went to spam.", None),
    ("estimate.pdf is on my gmail", None),
    ("the quote is kitchen_2.pdf. It is on my gmail", None),
    ("la foto_2 es de outlook", None),
    ("IMG-20231205-WA0012 from icloud", None),
    ("sent from my iphone12 on gmail", None),
    (f"sent from my iphone{TITLO}12 on gmail", None),
    ("ab12 de gmail", None),
    ("ana_lopez from comcast.nets", None),
    ("ask analopezatgmaildotcommunity now", None),
    ("step_2 is the gmail password", None),
    ("photos on gmail, notes from yahoo", None),
    ("2024_plan on gmail", None),
    ("the price of R410 is on my gmail", None),
    ("it is ready.it is on my gmail", None),
    ("a point.of contact on outlook", None),
    ("the switch_2 is on/gmail is off", None),
    ("the switch_2 is on,gmail is off", None),
    ("the kitchen_2 is on yahoogroups", None),
    ("our tool sendgmail is test_only", None),
    ("the folder/gmail compras is empty", None),
    ("the wifi/comcast net is down today", None),
    ("the wifi/comcast net is down today, so gmail com too", None),
    ("my gmail is from 2009", None),
    ("my gmail address is wrong on the invoice", None),
    ("gmail is great", None),
    ("gmail is slow today", None),
    ("gmail is working again", None),
    ("gmail - not working", None),
    ("yahoo - nothing works", None),
    ("el outlook es lento hoy", None),
    ("hotmail como siempre no abre", None),
    ("I already have Cat5e from the Comcast modem to the living room.", None),
    ("HDMI1 is Comcast, HDMI2 is the Roku.", None),
    ("The network is Casa_245 on Comcast.", None),
    # Marks around small words, and brackets with a sign.
    ("a stay-at-home dad and a polka-dot-com-port", None),
    ("pick (.) or (@) in the list", None),
    ("whatgmaildotcom", None),
    ("Lo quiero en blanco. Punto. Es mi casa.", None),
    ("Pago en efectivo. Punto. Es mejor asi.", None),
    ("Quedamos en 245, punto. Es lo ultimo.", None),
    ("Lo dejamos en 300, punto, es mi ultima oferta", None),
    ("Nos vemos en Publix. Punto. De ahi seguimos.", None),
    ("Empezamos en enero, punto. Ve buscando la losa.", None),
    # Only the provider or the site is masked.
    ("room_12 and then gmail.com", f"room_12 and then {MASK}"),
    ("the catalog.com es de gmail.com", f"the {MASK} es de {MASK}"),
    ("-photos at gmail.com", f"-photos at {MASK}"),
    ("it is -88 at acme dot com", f"it is -88 at {MASK}"),
    ("meet-at acme dot com for tiles", f"meet-at {MASK} for tiles"),
    ("the %40acme.com link", f"the %{MASK} link"),
    ("the code is SAVE%40 acme.com has it", f"the code is SAVE%40 {MASK} has it"),
    ("-faucet at homedepot.com\n-tile at lowes.com", f"-faucet at {MASK}\n-tile at {MASK}"),
    ("-losa en homedepot.com\n-llave en lowes.com", f"-losa en {MASK}\n-llave en {MASK}"),
    ("-tile at lowes dot store", f"-tile at {MASK}"),
]


@pytest.mark.parametrize(("text", "expected"), NO_MAILBOXES, ids=lines(NO_MAILBOXES))
def test_words_about_mail_stay(text: str, expected: str | None) -> None:
    shown = _clean(text) if expected is None else expected
    assert redact_contacts(text) == RedactionResult(shown, MASK in shown)


# --- An address field ------------------------------------------------------------------------

BARE_NUMBERS: Final = [
    "Bldg 914, #873, #6897",
    "Units 564, 326, 1956",
    "Callbox 245, 873, 6897",
    "245, 873, 6897",
    "245, 873, 0197",
    "Apt 245, 873, 0197",
    "Bldg 245 - Apt 873 - gate 6897",
    "Apt 245;873;6897",
    "gate 245;8736897",
    "# 245;873;0197",
    "Edificio 0414, 120, 3300",
    "lockbox 53, 5120, 3300",
    "Building 53: 5301, 5302",
    "Edificio 53, 5120-3300",
    "Torre 53, 5120.3300",
    "Callbox 0053, 1204, 4455",
    "Callbox 0052, 1204, 4455",
    "Gate codes: 0051, 1187, 4455",
    "Units 0051, 0052, 0053, 0054",
    "#0053, #1204, *4455",
    "8240 NW 36th St, 245, 873, 6897",
    "8240 NW 36th St; 245; 873; 6897",
    "#204, #245, 873, 6897",
    "Piso 3, apto 245, 6897",
    "Apt 1, 2453, 6897",
    "Apt 12, callbox 245, 873, 6897",
    "Apt 412, 555 0142",
    "Bldg B2 / 1204 / 318 / 7642",
    "Tower T2 / 12 / 1204 / 7642",
    "Bldg C1 204 (4455) 318",
    "Suite-210 at the Verizon store",
    "Local12 en el Verizon",
    "US-27 on the Verizon corner",
    "1200, 245, 318, 7642",
    "12B 245, 318, 7642",
    "Apt 53;5123-4567",
    "Gate 245 318 7642 yard",
    "8240 NW 36th St 245 318 7642 yard",
]


@pytest.mark.parametrize("address", BARE_NUMBERS, ids=lines(BARE_NUMBERS))
def test_the_bare_numbers_of_an_address_stay(address: str) -> None:
    """The pro of a paid job needs each of them to get in."""
    assert in_an_address(address) == RedactionResult(address, False)


PLACES: Final = [
    "apartamento", "apartment", "apto", "apt", "departamento", "depto", "unidad", "unit", "suite",
    "ste", "bldg", "building", "edificio", "edif", "townhouse", "th", "penthouse", "ph", "torre",
    "tower", "piso", "floor", "room", "lot", "lote", "casa", "house", "gate", "porton", "portón",
    "puerta", "door", "callbox", "call box", "lockbox", "lock box", "code", "codigo", "código",
]  # fmt: skip


@pytest.mark.parametrize("place", [*PLACES, *(f"{place}s" for place in PLACES), "unidades"])
def test_each_place_and_its_number(place: str) -> None:
    for word in (place, place.upper()):
        for before in (f"{word} ", f"{word}: ", f"{word} # "):
            typed = f"{before}245;318;0142"
            assert in_an_address(typed).text == typed  # the first number is the place's
        for told in (f"{word} 12, ", f"{word}: 4B - ", f"{word} # A12: ", f"{word} B, "):
            assert in_an_address(f"{told}245, 318, 0142").text == f"{told}{MASK}"


IN_AN_ADDRESS: Final = [
    # With a plus, a bracket, a phone word or a telephone sign.
    ("Bldg 9, +1 245, 318, 7642", f"Bldg 9, {MASK}"),
    ("Bldg (245), 318, 7642", f"Bldg {MASK}"),
    ("Bldg 1(245), 318, 7642", f"Bldg {MASK}"),
    ("Bldg [245]; 318; 7642", f"Bldg {MASK}"),
    ("Bldg {245}, 318, 7642", f"Bldg {MASK}"),
    ("Bldg <245>; 318; 7642", f"Bldg {MASK}"),
    ("Bldg +58, 414, 123, 4567", f"Bldg {MASK}"),
    ("ring, then text 245, 318, 7642", f"ring, then text {MASK}"),
    ("ring, mi cel es 0414, 123, 4567", f"ring, mi cel es {MASK}"),
    ("\U0001f4de 245 • 318 • 7642", f"\U0001f4de {MASK}"),
    # After the number of the place, or its letter.
    ("Apt 12, 245, 318, 0142", f"Apt 12, {MASK}"),
    ("Unit 4B: 245, 318, 0142", f"Unit 4B: {MASK}"),
    ("Torre 2, 0414, 123, 4567", f"Torre 2, {MASK}"),
    ("#204, 245, 555, 0142", f"#204, {MASK}"),
    ("Apt no. 204, 245, 555, 0142", f"Apt no. 204, {MASK}"),
    ("Gate code is 4455, 245, 555, 0142", f"Gate code is 4455, {MASK}"),
    ("8240 NW 36th St Apt B, 245, 318, 0142", f"8240 NW 36th St Apt B, {MASK}"),
    ("Unit B2 245-318-7642", f"Unit B2 {MASK}"),
    ("Unit A1-204 245-555-0142", f"Unit A1-204 {MASK}"),
    ("Apto B3/305 245 555 0142", f"Apto B3/305 {MASK}"),
    ("Unit C201 2455550142", f"Unit C201 {MASK}"),
    ("8240 NW 36th St, call +52 55 1234 5678, #4", f"8240 NW 36th St, call {MASK}, #4"),
    # After any other word.
    ("Gate code 4455, call Ana 245, 555, 0142", f"Gate code 4455, call Ana {MASK}"),
    ("Apto 204, llamar antes al 245, 555, 0142", f"Apto 204, llamar antes al {MASK}"),
    ("ring twice 0414, 123, 4567", f"ring twice {MASK}"),
    ("barcode 245, 318, 7642", f"barcode {MASK}"),
    # Glued by its marks, or with the way out of a country.
    ("8240 NW 36th St 245|318|0142", f"8240 NW 36th St {MASK}"),
    ("8240 NW 36th 245;318;0142", f"8240 NW 36th {MASK}"),
    ("245;318;0142", MASK),
    ("0414;123;4567", MASK),
    ("8240 NW 36th St, 0058, 414, 123, 4567", f"8240 NW 36th St, {MASK}"),
    ("01158, 414, 123, 4567", MASK),
    # Seven digits written as a phone, without the number before them.
    ("Apt 412, 555-0142", f"Apt 412, {MASK}"),
    ("Apt 412; 555.0142", f"Apt 412; {MASK}"),
    ("Calle 8 #1234, 555-0142", f"Calle 8 #1234, {MASK}"),
    # The other rules are the same there.
    ("Apt 12, analopez-at-acme-dot-com", f"Apt 12, {MASK}"),
    ("Apt 12, ana_lopez on gmail", f"Apt 12, {MASK}"),
    ("Apt 12, two;four;five;three;one;eight;seven;six;four;two", f"Apt 12, {MASK}"),
    ("Apt two;four;five;three;one;eight;seven;six;four;two", f"Apt {MASK}"),
    ("Apt 3; two four five three one eight seven six four two", f"Apt 3; {MASK}"),
    ("Unit 1: 245 three one eight 7642", f"Unit 1: {MASK}"),
]


@pytest.mark.parametrize(("address", "expected"), IN_AN_ADDRESS, ids=lines(IN_AN_ADDRESS))
def test_the_contacts_of_an_address_are_masked(address: str, expected: str) -> None:
    assert in_an_address(address) == RedactionResult(expected, True)


def test_the_numbers_of_generated_addresses_stay() -> None:
    rng = random.Random(978)  # noqa: S311 - reproducible test data, not secrets
    shapes = [
        "{b}, {u}, {g}", "Bldg {b}, #{u}, #{g}", "Units {b}, {u}, {g}", "Callbox {u}, {b}, {g}",
        "Bldg {b}, Apt {u}, gate {g}", "Tower {b}; unit {u}; code *{g}", "#{u}, bldg {b}",
        "Apto {u} (portón {g})", "Suite {u}-{b}", "lockbox {g}; unit {u}",
    ]  # fmt: skip
    for _ in range(50):
        for shape in shapes:
            address = shape.format(
                b=rng.randint(100, 999), u=rng.randint(101, 999), g=f"{rng.randint(0, 9999):04}"
            )
            assert in_an_address(address).text == address
            assert (
                in_an_address(f"8240 NW 36th St, {address}").text == f"8240 NW 36th St, {address}"
            )


# --- Everything together ---------------------------------------------------------------------

EACH_RULE: Final = [
    "+58, 414, 123, 4567", "(245);3187642", "two;four;five;three;one;eight;seven;six;four;two",
    "two four five;three one eight;7642", "analopez-at-acme-dot-com", "analopez(@)acme(.)com",
    "analopezatgmaildotcom", "ana_lopez on gmail", "yahoo.com: ana_lopez",
]  # fmt: skip


@pytest.mark.parametrize("contact", EACH_RULE, ids=lines(EACH_RULE))
def test_every_entry_point_reads_them(contact: str) -> None:
    text = f"gate 4 on the left, {contact}, thanks"

    for result in (
        redact_contacts(text),
        redact_text(text, KNOWN),
        redact_address_contacts(text, KNOWN),
    ):
        assert result == RedactionResult(f"gate 4 on the left, {MASK}, thanks", True)


def test_contacts_in_a_row_are_all_masked() -> None:
    text = "it is +58;414;123;4567, 245;3187642 or ana_lopez on gmail; B2 245-318-7642 10% off"

    assert redact_contacts(text).text == f"it is {MASK}, {MASK} or {MASK}; B2 {MASK} 10% off"


EMOJI: Final = chr(0x1F525)
HOSTILE: Final = {
    "abroad": "+58;" * 1250,
    "abroad_digits": "+58 4;1;4;1;2;3;4;5;6;x " * 209,
    "abroad_joints": ("+58" + ";" * 40) * 117,
    "abroad_spaces": "+58" + " " * 4997,
    "abroad_emoji": (EMOJI + "53") * 1667,
    "venezuela": "0414;" * 1000,
    "cuba": "53;5;" * 1000,
    "ones": "53;5" + ";1" * 2498,
    "together": "245;318764 " * 455,
    "codes": "B2 " * 1667,
    "codes_and_phones": "B2 245-318-7642 " * 313,
    "percentages": "245-318-7642% " * 358,
    "measures": "245-318-7642 yard " * 278,
    "plates": "2457245013\nVolts 208\n" * 239,
    "one_run": "245-" * 1250,
    "slashes": "1/" * 2500,
    "digit_words": "one;" * 1250,
    "digit_words_near": "one two three;four five six;seven eight nine;x " * 107,
    "digits_and_low_lines": "1_-" * 1667,
    "digits_and_ordinals": f"1{chr(0xBA)} " * 1667,
    "fractions": "one 1/2, " * 556,
    "in_words_and_numerals": "245;three one eight;" * 250,
    "at_joints": "-at-" * 1250,
    "at_and_dot_joints": "a-at-b-dot-" * 455,
    "long_joints": "---at---" * 625,
    "bracketed": "(@)(.)" * 834,
    "percent_signs": "a%40" * 1250,
    "dashes": "-a " * 1667,
    "dashes_in_one_word": "-1a.b-" * 834,
    "one_long_dash": "jdoe@gmail " + "-" * 4988 + "x",
    "glued_words": "at" * 2500,
    "glued_providers": "aatgmaildot" * 455,
    "small_words": "jdoe88 y es de " * 334,
    "small_words_apart": "jdoe88, it is on my " * 250,
    "small_words_after_dashes": "-jdoe88 y es de " * 313,
    "one_long_mailbox": "a_" * 2500 + " de gmail and more",
    "provider_words": "gmail one is " * 385,
    "provider_marks": "gmail: jdoe8" * 417,
    "near_providers": "jdoe88 de gmail " * 313,
    "places": "Apt 12, 245, 318, 0142 " * 218,
    "place_words": "Apt " * 1250,
    "place_words_together": "gatecodeapt" * 455,
    "phone_words": "call me at " * 455,
    "phone_signs": f"{chr(0x260E)} 245;318;7642 " * 334,
    "loose_names": "ana;gmail com " * 358,
    "loose_spaces": "ana" + " " * 2500 + "gmail" + " " * 2500 + "com",
}
# The rules for a name read only a text with a provider in it (_needless): these, after one.
_NAMES: Final = (
    "at_joints", "at_and_dot_joints", "long_joints", "bracketed", "percent_signs", "dashes",
    "dashes_in_one_word", "glued_words", "small_words_apart",
)  # fmt: skip
_PLAIN: Final = {
    "spaces": "a" + " " * 5000,
    "words": "the sink leaks and we need a plumber soon " * 120,
    "letters": "a" * 5000,
    "low_lines": "a_" * 2500,
    "dots": "a." * 2500,
}
HOSTILE.update(
    {
        f"provider_and_{name}": f"gmail com, atgmaildotx att.x {text}"
        for name, text in ({name: HOSTILE[name] for name in _NAMES} | _PLAIN).items()
    }
)


@pytest.mark.parametrize("text", HOSTILE.values(), ids=HOSTILE.keys())
def test_worst_cases_finish_quickly(text: str) -> None:
    """The budget of test_redaction.py with these rules on, and an address field in the same time
    at the same 2,000 characters (one has 255 at most)."""
    assert_within_the_floor_budget(text)
    assert len(text) >= 5000
    assert_fast(lambda: redact_address_contacts(f"Apt 12, {text}"[:2000], KNOWN))
