"""The contact redactor with other separators (#962): a US phone grouped 3-3-4 (JOINED_PHONE) and
a name before a known mail provider (JOINED_NAME).

Each rule has a set it masks and a set of ordinary lines it leaves alone: prices, sums, times,
sizes, dates, versions, unit, order and part numbers, and people talking about their mail. Both
mask on top of the older rules (app.redaction._JOINED_STEPS): what was hidden stays hidden. Every
contact is made up: the lines 0100 to 0199 of exchange 555 are kept for fiction, and area codes 245
and 247 are nobody's.
"""

import random
import string
from collections.abc import Callable
from typing import Final

import pytest

from app import redaction
from app.redaction import (
    MASK,
    KnownValues,
    RedactionResult,
    _clean,
    _hidden,
    redact_address_contacts,
    redact_contacts,
    redact_text,
)
from tests.test_redaction import (
    KNOWN,
    KNOWN_FALSE_POSITIVES,
    NEGATIVE,
    POSITIVE,
    assert_within_the_floor_budget,
)

TITLO: Final = chr(0x0483)  # a combining mark: it stays glued to its letter
# Every ASCII mark, then symbols people decorate with: a bullet, a middle dot, an arrow, an emoji,
# the ordinal signs.
MARKS: Final = [
    *string.punctuation,
    *map(chr, (0x2022, 0x00B7, 0x2192, 0x1F525, 0x00BA, 0x00AA)),
]
MARK_IDS: Final = [f"mark_{number}" for number in range(len(MARKS))]
# Without the marks of a list or a sum: those join amounts too (ORDINARY_NUMBERS).
GLUED_MARKS: Final = [mark for mark in MARKS if mark not in ",&+"]
# Without the two that say how much.
OTHER_MARKS: Final = [mark for mark in MARKS if mark not in "$+"]
FICTION: Final = ("305", "555", "0142")  # no amount ends in "0142"
FAR_LINE: Final = ("245", "318", "7642")  # nor is "7642" in one list with "245" and "318"
NEAR_LINE: Final = ("245", "318", "1764")  # "245, 318, 1764" could be prices
SENTENCES: Final = ["{}", "it is {} if you need it", "la puerta, luego {} y ya"]


def _join(phone: tuple[str, str, str], *joints: str) -> str:
    first, second = joints if len(joints) == 2 else joints * 2
    return f"{phone[0]}{first}{phone[1]}{second}{phone[2]}"


# --- Phones ----------------------------------------------------------------------------------


@pytest.mark.parametrize("mark", MARKS, ids=MARK_IDS)
def test_a_phone_is_masked_whole(mark: str) -> None:
    """The number goes, the sentence stays."""
    joints = [mark, mark * 2, mark * 3, f"{mark} ", f" {mark}", f" {mark} ", f"    {mark}\n   "]
    for joint in joints:
        for sentence in SENTENCES:
            text = sentence.format(_join(FICTION, joint))
            assert redact_contacts(text) == RedactionResult(sentence.format(MASK), True), text


@pytest.mark.parametrize("mark", OTHER_MARKS, ids=[f"mark_{n}" for n in range(len(OTHER_MARKS))])
def test_a_phone_far_from_a_list_is_masked_whole(mark: str) -> None:
    for joint in (mark, mark * 2, f"{mark} ", f" {mark}", f" {mark} ", f"{mark}-", f"- {mark}"):
        text = f"it is {_join(FAR_LINE, joint)} if you need it"
        assert redact_contacts(text) == RedactionResult(f"it is {MASK} if you need it", True), text


@pytest.mark.parametrize("mark", GLUED_MARKS, ids=[f"mark_{n}" for n in range(len(GLUED_MARKS))])
def test_a_phone_that_ends_like_an_amount_is_masked_whole(mark: str) -> None:
    for joint in (mark, mark * 2, mark * 3):
        for sentence in ("it is {} if you need it", "{} in case you need it"):
            text = sentence.format(_join(NEAR_LINE, joint))
            assert redact_contacts(text) == RedactionResult(sentence.format(MASK), True), text


@pytest.mark.parametrize("mark", MARKS, ids=MARK_IDS)
def test_a_phone_with_two_separators_is_masked_whole(mark: str) -> None:
    for usual in ("-", ".", " ", "/"):
        for joints in ((mark, usual), (usual, mark)):
            text = f"it is {_join(FICTION, *joints)} if you need it"
            assert redact_contacts(text).text == f"it is {MASK} if you need it", text


@pytest.mark.parametrize("mark", MARKS, ids=MARK_IDS)
def test_a_phone_with_its_area_code_in_brackets_is_masked_whole(mark: str) -> None:
    joints = [mark, f" {mark} "] + ([] if mark == MASK[0] else [mark * 3])  # three bullets: MASK
    for joint in joints:
        for area in ("(245)", "[245]", "( 245 )"):
            text = f"it is {_join((area, *NEAR_LINE[1:]), joint)} if you need it"
            assert redact_contacts(text).text == f"it is {MASK} if you need it", text


SIGNS: Final = [
    "call me at {}", "call me at {} in the morning", "Text: {} after 5", "my number is {}, thanks",
    "mi cel es {}", "llámame al {}, gracias", "whatsapp {} porfa",
    "call me at {} yard work and cleanups", "text {}\nTons of experience",
]  # fmt: skip
JOINTS: Final = [", ", ",", "; ", " + ", " & ", " | ", "->"]


@pytest.mark.parametrize("sentence", SIGNS, ids=[f"sign_{n}" for n in range(len(SIGNS))])
@pytest.mark.parametrize("joint", JOINTS, ids=[f"joint_{n}" for n in range(len(JOINTS))])
def test_a_phone_after_a_phone_word_is_masked_whole(joint: str, sentence: str) -> None:
    text = sentence.format(_join(NEAR_LINE, joint))

    assert redact_contacts(text) == RedactionResult(sentence.format(MASK), True)


PHONE_WORDS: Final = [
    "call us", "call him at", "call me back at", "call me at 1,", "text me at", "text her on",
    "txt me at", "sms", "dial", "reach me at", "contact us now at number:", "phone (number):",
    "telephone:", "cellphone", "my cell's", "my mobile is", "My number's", "tel", "Telf.", "wa",
    "reach out at", "Reach out to me at", "reach out to us:", "my # is", "mi #:",
    "whatsapp:", "whats app", "wsp", "mi wpp es", "mi wasap es", "mi guasap", "mi cel es el",
    "celular número", "movil", "mi móvil es", "mi telefono es", "Teléfono:", "mi número es el",
    "mi numero", "my número is", "llama al", "llame al", "llamar al", "llámeme al", "llámanos al",
    "llámenme al", "marcame al", "Márcanos:", "márqueme al", "escríbeme al", "escribenos al",
    "escríbame al", "contáctame al", "contactanos al", "contácteme al", "hit me up", "manda msj al",
    "un mensaje al", "me localizas en el", "localízame en el", "localizanos al", "cel numero:",
]  # fmt: skip


def test_the_words_that_name_a_phone() -> None:
    for words in PHONE_WORDS:
        text = f"{words} {_join(NEAR_LINE, ', ')}"
        assert redact_contacts(text) == RedactionResult(f"{words} {MASK}", True), text


@pytest.mark.parametrize("joint", JOINTS, ids=[f"joint_{n}" for n in range(len(JOINTS))])
def test_a_country_code_before_it_goes_with_the_phone(joint: str) -> None:
    for code in ("+1 ", "+1", "+1-", "+1 (", "+1, "):
        phone = f"{code}{_join(NEAR_LINE, joint)}"
        if code.endswith("("):
            phone = phone.replace("245", "245)", 1)
        text = f"it is {phone} if you need it"
        assert redact_contacts(text) == RedactionResult(f"it is {MASK} if you need it", True), text


OTHER_SIGNS: Final = [
    "(245), 318, 1764", "[245] ; 318 ; 1764", "{245} 318 1764", "< 245 > 318 + 1764",
    "1(245), 318, 1764", "1245;318;1764", "245, 318-1764", "245: 318.1764", "245, 318 1764",
    "245, 318, 3000", "(245), 320, 1760", "245;320;7640", "245, 320-7640", "245, 320, 0999",
    "247, 320, 7640", "245, 321, 7640", "245, 320, 7642", "954;555;0142", "212;555;0142",
    "245;918;7642", "245;218;7642", "(245)###318-1764", "+1 (245) --> 318 --> 1764",
    "+1245+318+1764",
]  # fmt: skip


@pytest.mark.parametrize("typed", OTHER_SIGNS, ids=[f"form_{n}" for n in range(len(OTHER_SIGNS))])
def test_the_other_signs_of_a_phone(typed: str) -> None:
    assert redact_contacts(f"it is {typed} if you need it") == RedactionResult(
        f"it is {MASK} if you need it", True
    )


def test_a_phone_in_other_characters_is_masked_whole() -> None:
    script = {ord(digit): chr(0x0660 + int(digit)) for digit in string.digits}
    family = chr(0x200D).join(map(chr, (0x1F468, 0x1F469, 0x1F467, 0x1F466)))
    phones = [
        _join(FICTION, ";").translate(script), _join(FAR_LINE, "; ").translate(script),
        _join(FICTION, family), _join(FAR_LINE, family), _join(FAR_LINE, f" {family} "),
    ]  # fmt: skip
    for phone in phones:
        assert redact_contacts(f"it is {phone} ok").text == f"it is {MASK} ok", ascii(phone)


def test_a_phone_beside_the_price_of_a_job() -> None:
    """A "$" that belongs to another number says nothing about the three of a phone."""
    phone = _join(FAR_LINE, ", ")
    for sentence in (
        "te cobro 80$ {} y ya",
        "te cobro 80 $ {} y ya",
        "cash $$ {} and we are good",
        "it is $80, call after 5: {} ok",
        "{} $80 for all of it",
        "{} $ 80 for all of it",
        "{}. Me cobran 90",
        "{} dollartree parking lot",
    ):
        assert redact_contacts(sentence.format(phone)).text == sentence.format(MASK), sentence


def test_two_phones_in_a_row_and_what_stands_around_them() -> None:
    one, other, listed = _join(FICTION, ";"), _join(NEAR_LINE, ";"), _join(FAR_LINE, ", ")

    assert redact_contacts(f"gate 9;{one};{other};5 rooms").text == f"gate 9;{MASK};{MASK};5 rooms"
    assert redact_contacts(f"it is {listed},{one}").text == f"it is {MASK},{MASK}"  # not cents
    assert redact_contacts(f"it is +{listed} ok").text == f"it is +{MASK} ok"  # nor a sum
    assert redact_contacts(f"({one}) or [{other}]").text == f"({MASK}) or [{MASK}]"
    assert redact_contacts(f"cell{one}").text == f"cell{MASK}"  # a phone word glued to it


def test_the_number_before_a_phone_stays() -> None:
    """The pro of a paid job needs the unit: a 1 that stands apart is not the country code."""
    phones = ["305-555-0142", "(305) 555-0142", _join(FICTION, ";"), _join(FICTION, ", ")]
    for place in ("Apt 1, ", "Unit 1: ", "Piso 1,", "Apt 2-1, ", "gate 10/1; ", "Apt 12, "):
        for phone in phones:
            shown = redact_address_contacts(f"{place}{phone}", KnownValues())
            assert shown == RedactionResult(f"{place}{MASK}", True), (place, phone)


def test_a_mask_joins_nothing() -> None:
    """What stands on both sides of a contact already masked is not one contact across it."""
    rooms = f"rooms 247 {MASK} 327 {MASK} 4109"

    assert redact_contacts(rooms) == RedactionResult(rooms, False)
    for before in (f"the router{MASK}", f"unit B1204 {MASK} "):
        assert redact_contacts(f"{before}gmail.com opens").text == f"{before}{MASK} opens", before


def test_an_email_that_takes_the_last_group_still_leaves_no_phone() -> None:
    """The phone is read again on the text without masks (#257), with these separators too."""
    text = f"it is {_join(FICTION, ';')}@gmail.com today"

    assert redact_contacts(text) == RedactionResult(f"it is {MASK} today", True)


NO_PHONE: Final = [
    ("911", "555", "0142"),  # a service code
    ("411", "555", "0142"),
    ("595", "555", "0142"),  # kept by the numbering plan for later
    ("145", "318", "7642"),  # no area code starts with 0 or 1
    ("045", "318", "7642"),
    ("245", "118", "7642"),  # nor does an exchange
    ("245", "018", "7642"),
    ("245", "31", "7642"),
    ("245", "318", "764"),
    ("245", "318", "76421"),
    ("2245", "318", "7642"),
    ("332", "520", "1050%"),
]


@pytest.mark.parametrize("groups", NO_PHONE, ids=[f"groups_{n}" for n in range(len(NO_PHONE))])
def test_groups_that_are_no_us_phone_stay(groups: tuple[str, str, str]) -> None:
    text = f"the plate says {_join(groups, ';')} on it"

    assert redact_contacts(text) == RedactionResult(text, False)


def test_a_model_or_serial_code_stays() -> None:
    for text in ("plate RX245=318=7642 on it", "plate A1245=318=7642 on it"):
        assert redact_contacts(text) == RedactionResult(text, False), text


ORDINARY_NUMBERS: Final = {
    "prices": [
        "got 3 quotes for the garage door so far $438, $592, $1215. why is the last one so high??",
        "345$ 582$ 1264$ is what 3 guys told me for the same fence",
        "both bathrooms $418/$536/$1162, good better best",
        "Le tengo tres opciones: $378 / $615 / $1148, la más cara trae 5 años de garantía",
        "same deck went 845 > 975 > 1083 in like two months",
        "The invoice keeps changing: 652 -> 887 -> 1214. Can you explain what was added?",
        "the price went 652->887->1214 since monday",
        "mi bill de la luz los últimos 3 meses 268, 315, 1042?? algo está mal",
        "Depósitos recibidos: $252; $475; $1325. Solo falta el último pago",
        "The other bids were 655, 724 & 1340 so yours is the lowest",
        "¿352? ¿475? ¿1100? Es para ver si me alcanza este mes",
        "the 3 invoices were $289, $976, $4215 and the last one is still open",
        "the three bids were $845, 972, 3218 so we keep looking",
        "$449, 887, 3249, same house, 3 painters",
        "first they said 289, $976, $4215 the next day",
        "me piden $ 452, 687, 3240 por los tres cuartos",
        "me salieron en 289$ 976$ 4215$ con todo y permiso",
        "the three came to 845, 972, 3218$ in all",
        "it was 245$ - 318$ - 4215$ over three visits",
        "my last three bills: $252 $478 $1325",
        "facturas de 652, 987, 3214.50 y ya, eso es todo",
        "facturas de 652, 987, 3214,50 y ya, eso es todo",
        "the sink, the shower and the roof: 650, 980, 3200",
        "home depot has the vanity at 449, 899, 3499. the 899 one looks the same to me",
        "Mini splits at the supply house are 749, 889, 3299 depending on the zones",
        "they said $438, $592-1215 depending on the door",
        "they said 438, 592/1215 depending on the door",
        "I got quotes 450/600/3200 for the same AC job",
        "El que vino antes me cobró 482; 655; 1178 en tres visitas",
        "mini split prices installed\n* 758\n* 919\n* 1479\nsmall, big, living room",
        "my bills this month 472 , 783 , 1296 , can we do the job in january instead",
        "honestly my number is 825, 950, 1050 tops, depends on the tile",
        "tree trimming small, med, big 275=435=1060 same day service",
        "tree trimming small, med, big 279=439=1069 same day service",
        "call me crazy but 386, 649, 1289 for the same toilet install",
        "I got 389:649:1289 on the three stickers",
        "discount, new price, old price: 227; 983; 1210",
    ],
    "sums": [
        "437+689=1126 thats parts and labor, tax not included",
        "$289 + $764 = $1053 right? just want to make sure before i zelle you",
        "luz + agua + renta 246 + 312 + 4350 todos los meses, y sube",
        "change order: +1245 +342 +1804",
        "la casa 685\n+1245\n+385\n+1104\n= 3419",
        "extras this week: +1,245, +387, +1104",
        "mi balance: +1450, -287, -1124",
        "340+247=587, 3289 con todas las puertas",
        "340 + 247 = 587, 3289 total with all the doors",
    ],
    "times": [
        "can u do 830, 915, 1045? any of those is fine w me",
        "call me at 845, 915, 1045 or after dinner",
        "llámame al 845; 915; 1045, cualquiera me sirve",
        "call me at 845;915;1045 whichever",
        "saw 3 missed calls from u at 832, 847, 1006 sorry i was up on a ladder",
        "You texted me at 954, 957, 1038 last night",
        "what time works 4 u? 745? 915? 1130?",
        "had to move u 850 -> 940 -> 1120, first job is running long",
        "Trabajos de hoy: 745 ✅ 932 ❌ 1115 ✅",
        "Services are 800, 932, 1130 on Sunday so weekdays only please",
        "video at 2:45, 3:18 and 7:42 shows the leak",
        "in the video i sent check 215, 342, 1120 thats where u hear the noise",
    ],
    "sizes": [
        "3 runs of field fence 239' 318' 1145', posts every 10 ft",
        'baseboard adds up to 274" + 392" + 1104" lol sorry',
        "Laminate in 3 rooms (305, 342, 1125 sq ft). Furniture will be out by then",
        "254<380<1163 sqft smallest to biggest, start with the little one",
        "Power (W): 653 | 950 | 1500 | Mount: wall or ceiling",
        "Elongation: 332% | 520% | 1050%, copied that from 3 roof coatings",
        "pizza oven probe reads 325° 482° 1050° front middle back",
        "horno 325º 482º 1050º, adelante, en medio y atrás",
        "for the shed slab I was gonna mix 225:675:1350, strong enough?",
        "gutters 252” 336” 1092” and 4 downspouts, seamless white",
        "3 tanks to drain and haul away: 275 & 331 & 1050 gal",
        "the wall is 4' x 8', the hall 12' 6\" and the patio 20'",
        "the motor plate says 1/2 hp, 1 ph 208/230, 1075 rpm",
    ],
    "units": [
        "Need the AC filters changed, same size in all three units 214, 327, 1109",
        "anything with a star is urgent, 267* 384* 1015* the rest can wait til monday",
        "Room 412: 538, 2216. those are the 2 codes the washer keeps showing",
        "codes are 954#, 612#, 2290# front gate, pool and garage in that order",
        "which apt was it?? 245? 361? 1108? cant find ur msg",
        "apts 214&327&1109 need the filter",
        "text me when 319, 428, 1113 are done so i can send the cleaners",
        "the intercom phone is dead in 344 ,544 ,1244 same line different floors",
        "aptos 318, 426, 1203 sin agua caliente desde ayer",
        "Nº 245, 318, 1764 los tres del mismo piso",
        "Handyman for 3 rentals 522,648,1305 small stuff, doors caulk blinds",
        "hotel 318, 452, 1107, the toilets keep running",
        "reach out to 318, 452, 1107 first, the rest can wait",
        "la marca 318, 452, 1107 ya no la venden",
        "WATER COMING DOWN IN 317!! 417!! 1017!! its all the same riser",
        "part 527 @ $316, 4408 @ $45 thats my price at the supply house",
        "yes 285, 396, 1007. no pets in any of them",
    ],
    "orders_and_dates": [
        "orders 561, 711 & 2064 got dropped at the wrong building",
        "permisos 482, 697, 2106 ya cerrados, nomás falta la final del eléctrico",
        "permit number 482, 697, 2106 is closed",
        "the counters say 482, 697, 1000 so far",
        "the counters say 482, 697, 2999 so far",
        "Invoices still open on your account: 347 | 352 | 1018",
        "me reenvías las facturas 563; 578; 1149 porfa, se me borraron",
        "Order 112-1234567-1234567, box 2 of 3",
        "Im free 918, 926, 1008... thats sept 18, sept 26 n oct 8",
        "built in 2004, new roof 2016, permit closed 10/24/2023",
        "flights 317, 642, 1875 all got delayed",
        "Pages 318, 452, 1107 of the building code say it does",
        "hub is on version 2.4.5; 3.1.8 is out since 7/6/42",
    ],
}


@pytest.mark.parametrize("texts", ORDINARY_NUMBERS.values(), ids=ORDINARY_NUMBERS.keys())
def test_ordinary_numbers_stay_as_typed(texts: list[str]) -> None:
    for text in texts:
        assert redact_contacts(text) == RedactionResult(_clean(text), False), text
        assert _clean(text) == text, text


def test_a_word_of_money_or_size_after_them_says_that_they_are_amounts() -> None:
    for word in (
        "$", " $", " dollars", " dollar", " bucks", " USD", " dólares", " dolares", " pesos",
        " sf", " s.f.", " lf", " libras", " ft²", "ft2", " m²", " m2", " pies²",
    ):  # fmt: skip
        text = f"the three are 452, 687, 3240{word}, more or less"
        assert redact_contacts(text) == RedactionResult(text, False), text


def _amounts(rng: random.Random) -> str:
    """Three amounts in a row, written the ways people write them. Those with a sign of money, or
    that end as prices do, go up to 9999."""
    shape = rng.choice(
        [
            "${}, ${}, ${}", "${}, {}, {}", "{}, {}, {}", "{}; {}; {}", "{}, {} & {}",
            "{} + {} + {}", "{}' {}' {}'", "{}# {}# {}#", "{}$ {}$ {}$", "{} | {} | {}",
            "{} > {} > {}", "{} -> {} -> {}", "{}? {}? {}?", "${}/${}/${}", "{}%, {}%, {}%",
            "room {}: {}, {}",
        ]
    )  # fmt: skip
    if rng.random() < 0.5:
        groups = [rng.randint(20, 99), rng.randint(20, 99), rng.randint(100, 999)]
        return shape.format(*(group * 10 + rng.choice((0, 5, 9)) for group in groups))
    big = rng.randint(1000, 9999 if "$" in shape or "+" in shape else 2999)
    return shape.format(rng.randint(200, 999), rng.randint(200, 999), big)


def test_generated_amounts_stay_as_typed() -> None:
    rng = random.Random(962)  # noqa: S311 - reproducible test data, not secrets
    for _ in range(600):
        for sentence in ("the three are {} so far", "{}", "van {} hasta hoy, falta uno"):
            text = sentence.format(_amounts(rng))
            assert redact_contacts(text) == RedactionResult(text, False), text


# --- Names before a mail provider ------------------------------------------------------------

PROVIDERS: Final = [
    "gmail.com", "Gmail.com", "hotmail.com", "yahoo.com", "yahoo.es", "outlook.com", "icloud.com",
    "aol.com", "msn.com", "proton.me", "protonmail.com", "comcast.net", "bellsouth.net",
    "earthlink.net", "verizon.net", "att.net", "gmail dot com", "gmail punto com", "gmail(dot)com",
    "att dot net", "att(dot)net", f"gm{TITLO}ail.com", f"gmail.c{TITLO}om",
]  # fmt: skip
PROVIDER_IDS: Final = [f"provider_{number}" for number in range(len(PROVIDERS))]


@pytest.mark.parametrize("provider", PROVIDERS, ids=PROVIDER_IDS)
def test_a_name_before_a_known_provider_is_masked_whole(provider: str) -> None:
    for sentence in ("{}", "send it to {} please", "mándalo a {}, gracias"):
        for joint in ("#", "=", " (a) "):
            text = sentence.format(f"ana.lopez{joint}{provider}")
            assert redact_contacts(text) == RedactionResult(sentence.format(MASK), True), text


@pytest.mark.parametrize("mark", MARKS, ids=MARK_IDS)
def test_a_name_is_masked_whole(mark: str) -> None:
    joints = [mark, mark * 2, *(f"{mark}{at}{mark}" for at in ("a", "at", "arroba", "A"))]
    joints += [f"{mark * 2}at{mark * 2}"]
    joints += [] if mark == MASK[0] else [mark * 3]  # three bullets are MASK
    for joint in joints:
        for name in ("analopez", "ana.lopez_88", "ana-lopez", "josé"):
            text = f"send it to {name}{joint}gmail.com please"
            assert redact_contacts(text) == RedactionResult(f"send it to {MASK} please", True), text


def test_any_name_is_masked_whole() -> None:
    """Whatever it starts with, short or with a piece that reads as a domain."""
    for name in (
        "ana", "_analopez", "+analopez", "88analopez", "ana+casa", "ana%casa", "rosa.de.la.cruz",
        "yahoo.guy", "Aol88", "best.plumbing_miami",
    ):  # fmt: skip
        text = f"send it to {name}#gmail.com please"
        assert redact_contacts(text).text == f"send it to {MASK} please", text
    assert redact_contacts("send it to jo_at_gmail.com").text == f"send it to {MASK}"


@pytest.mark.parametrize("mark", "@#$%*=\\^_`|~", ids=[f"mark_{n}" for n in range(12)])
def test_the_wider_joints_of_a_name(mark: str) -> None:
    for joint in (f" {mark} ", f"{mark} ", f" {mark}", f" {mark}{mark} ", f" {mark}at{mark} "):
        text = f"send it to analopez{joint}gmail.com please"
        assert redact_contacts(text) == RedactionResult(f"send it to {MASK} please", True), text


NAME_JOINTS: Final = [
    "(a)", " (a) ", " (a)", " ( a ) ", "[a]", " [A] ", "{a}", " {a} ", "<a>", " <a> ", "(@)",
    " [@] ", " ( @ ) ", " -at- ", ' "AT" ', "/arroba/ ",
]  # fmt: skip


@pytest.mark.parametrize("joint", NAME_JOINTS, ids=[f"joint_{n}" for n in range(len(NAME_JOINTS))])
def test_a_name_and_the_other_joints(joint: str) -> None:
    text = f"send it to analopez{joint}gmail.com please"

    assert redact_contacts(text) == RedactionResult(f"send it to {MASK} please", True)


MAILBOX_JOINTS: Final = [
    " ", "     ", ", ", " - ", ":\n", " # ", "; ", "(a) ", "[a] ", " -at- ", "... ", ".... ",
]  # fmt: skip


@pytest.mark.parametrize(
    "joint", MAILBOX_JOINTS, ids=[f"joint_{n}" for n in range(len(MAILBOX_JOINTS))]
)
def test_a_word_that_looks_like_a_mailbox_before_a_provider(joint: str) -> None:
    for name in (
        "jdoe88", "ana.lopez", "ana_lopez", "jd.oe", "rosa.de.la.cruz", "peña.pro.305",
        f"ana{TITLO}lopez",
    ):  # fmt: skip
        text = f"send it to {name}{joint}gmail.com please"
        assert redact_contacts(text) == RedactionResult(f"send it to {MASK} please", True), text


ORDINARY_MAIL: Final = [
    # Only the provider is masked, as before #962: the words around it are no name.
    ("I have two accounts, gmail.com and yahoo.com", f"I have two accounts, {MASK} and {MASK}"),
    ("My provider: gmail.com", f"My provider: {MASK}"),
    ("Settings > gmail.com > sign in", f"Settings > {MASK} > sign in"),
    ("is it hotmail? gmail.com? no idea", f"is it hotmail? {MASK}? no idea"),
    ("which provider? gmail.com or yahoo.com", f"which provider? {MASK} or {MASK}"),
    ("the invoice went to spam (gmail.com)", f"the invoice went to spam ({MASK})"),
    ('I typed "a" gmail.com', f'I typed "a" {MASK}'),
    ("my email:gmail.com wont open", f"my email:{MASK} wont open"),
    ("el correo:hotmail.com me pide la clave", f"el correo:{MASK} me pide la clave"),
    ("el mail/att.net ya no sincroniza", f"el mail/{MASK} ya no sincroniza"),
    ("Yahoo/Gmail.com both fail", f"Yahoo/{MASK} both fail"),
    ("abre la cuenta:hotmail.com y nada", f"abre la cuenta:{MASK} y nada"),
    ("the login/gmail.com page is blank", f"the login/{MASK} page is blank"),
    ("reset the password(gmail.com)", f"reset the password({MASK})"),
    ("locked out of my account(Gmail.com)", f"locked out of my account({MASK})"),
    ("the photos/icloud.com wont load", f"the photos/{MASK} wont load"),
    ("sign in w/gmail.com did nothing", f"sign in w/{MASK} did nothing"),
    ("the tv/gmail.com app is down", f"the tv/{MASK} app is down"),
    ("la página es:gmail.com y ya", f"la página es:{MASK} y ya"),
    ("per section 9(a) gmail.com is no notice", f"per section 9(a) {MASK} is no notice"),
    ("Busco técnico(a) gmail.com no sincroniza", f"Busco técnico(a) {MASK} no sincroniza"),
    ("Estimado(a) outlook.com cerrará su cuenta", f"Estimado(a) {MASK} cerrará su cuenta"),
    ("pick one(a)gmail.com", f"pick one(a){MASK}"),
    ("another mail, e.g. gmail.com or so", f"another mail, e.g. {MASK} or so"),
    ("after 5 p.m. gmail.com stops", f"after 5 p.m. {MASK} stops"),
    ("at 10am, gmail.com was down", f"at 10am, {MASK} was down"),
    ("since v2.1, gmail.com is down", f"since v2.1, {MASK} is down"),
    ("in unit 12b1x - gmail.com loads", f"in unit 12b1x - {MASK} loads"),
    ("I was waiting.... gmail.com is down", f"I was waiting.... {MASK} is down"),
    ("I use yahoo.com, gmail.com and aol.com", f"I use {MASK}, {MASK} and {MASK}"),
    ("I opened gmail.com and nothing", f"I opened {MASK} and nothing"),
    ("see the catalog/acme.com for tiles", f"see the catalog/{MASK} for tiles"),
    # Nothing is masked.
    ("so I tried to log in...gmail.com", "so I tried to log in...gmail.com"),
    ("ok...gmail.com works again", "ok...gmail.com works again"),
    ("a folder/gmail-com, a folder/gmail.common", "a folder/gmail-com, a folder/gmail.common"),
    ("a folder/att.netting, a folder/att-net", "a folder/att.netting, a folder/att-net"),
    ("I pay Xfinity/Comcast.Me and my wife", "I pay Xfinity/Comcast.Me and my wife"),
    ("on my iPhone15, iCloud.Be careful", "on my iPhone15, iCloud.Be careful"),
    ("my gmail opens, theirs does not", "my gmail opens, theirs does not"),
]


@pytest.mark.parametrize(
    ("text", "expected"), ORDINARY_MAIL, ids=[f"line_{n}" for n in range(len(ORDINARY_MAIL))]
)
def test_words_around_a_provider_that_are_no_name_stay(text: str, expected: str) -> None:
    assert redact_contacts(text) == RedactionResult(expected, MASK in expected)


def test_two_letters_are_no_name() -> None:
    for mark in "._%+":  # a name may hold them: at its end they join it to the provider
        joint = mark * 3
        assert redact_contacts(f"ok{joint}gmail.com works").text.startswith(f"ok{joint}"), mark
        assert redact_contacts(f"joe{joint}gmail.com works").text == f"{MASK} works", mark


def test_the_name_of_a_mail_service_is_no_mailbox() -> None:
    for service in (
        "gmail", "hotmail", "yahoo", "outlook", "icloud", "aol", "msn", "proton", "protonmail",
        "comcast", "bellsouth", "earthlink", "Verizon", "ATT",
    ):  # fmt: skip
        text = f"is it {service}/gmail.com or what"
        assert redact_contacts(text).text == f"is it {service}/{MASK} or what", text


# --- Both ------------------------------------------------------------------------------------


def test_every_entry_point_reads_them() -> None:
    text = f"gate 4, {_join(FICTION, ';')} or analopez#gmail.com"

    for result in (
        redact_contacts(text),
        redact_text(text, KNOWN),
        redact_address_contacts(text, KNOWN),
    ):
        assert result == RedactionResult(f"gate 4, {MASK} or {MASK}", True)


def _hidden_positions(text: str) -> set[int]:
    return {place for start, end in _hidden(_clean(text)) for place in range(start, end)}


# The rules on top of the older ones: these two, and those of #978 on top of both.
_ON_TOP: Final = ("_JOINED_STEPS", "_MORE_STEPS", "_SPACED_STEPS")


@pytest.fixture
def hidden_without(monkeypatch: pytest.MonkeyPatch) -> Callable[..., set[int]]:
    """What the redactor hides of a text without some of the rules on top."""

    def read(text: str, *steps: str) -> set[int]:
        with monkeypatch.context() as patch:
            for name in steps:
                patch.setattr(redaction, name, ())
            return _hidden_positions(text)

    return read


def test_the_texts_of_the_older_rules_read_as_before(
    hidden_without: Callable[..., set[int]],
) -> None:
    older = [text for text, _ in POSITIVE] + NEGATIVE + KNOWN_FALSE_POSITIVES
    assert len(older) > 250
    for text in older:
        assert _hidden_positions(text) == hidden_without(text, *_ON_TOP), text


_PIECES: Final = (
    "305", "555", "0142", "245", "318", "7642", "1", "+1", "12", ";", ",", " ", " ", " ", "-", ".",
    "(", ")", "#", "=", "/", ": ", "@", "_", "•", "analopez", "jdoe1", "insta", "gmail", ".com",
    "gmail.com", "at", "(a)", "call me at", "Ocean Dr", "Apt 4B", "calle 8", "sq ft", "https://",
    "www.", "wa.me/", "$", "dot com", "two", "oh", "é", TITLO, "305;555;0142", "245, 318, 7642",
    "analopez#gmail.com", "ana_yahoo.com/", "1250 ", "-at-", "(@)", "%40", "-dot-", "dotcom",
    "ana_lopez", " de ", "+58", "0414", "123", "4567", "B2 ", "10%", "one", "five", "/-",
    "gmailcom",
)  # fmt: skip


def test_the_new_rules_never_show_what_was_hidden(
    hidden_without: Callable[..., set[int]],
) -> None:
    """On seeded sentences: every character the redactor hid without the rules on top is hidden with
    these two, and every one that it hid with these two is hidden with those of #978."""
    rng = random.Random(9620)  # noqa: S311 - reproducible test data, not secrets
    by_these = by_more = 0
    for _ in range(2000):
        text = "".join(rng.choice(_PIECES) for _ in range(rng.randint(3, 14)))
        older, with_these = hidden_without(text, *_ON_TOP), hidden_without(text, *_ON_TOP[1:])
        now = _hidden_positions(text)
        assert older <= with_these <= now, ascii(text)
        by_these += older < with_these
        by_more += with_these < now
    assert by_these > 200  # the sentences do reach the rules
    assert by_more > 50


def test_no_rule_is_passed_over_on_what_it_matches() -> None:
    """Every way the rules of _CORES write a provider, with the joints and ends each one takes."""
    ends = [f"{a}{mark}{b}" for a in ("", " ") for mark in ("", ".", ",") for b in ("", " ")]
    dots = (".", " dot ", " punto ", "(dot)", " [punto] ")
    mails, companies = ("gmail", "g mail", "Yahoo"), ("comcast", "Verizon")
    texts = {
        redaction.JOINED_NAME: [
            f"jdoe88#{provider}{dot}net" for provider in (*mails, *companies, "att") for dot in dots
        ],
        redaction.LOOSELY_JOINED_NAME: [
            f"jdoe88#{mail}{end}{tld}" for mail in mails for end in ends for tld in ("com", "net")
        ],
        redaction.GLUED_WORDS_EMAIL: [
            f"jdoe{at}{provider}{dot}com"
            for at in ("at", "arroba")
            for provider in (*mails, *companies)
            for dot in ("dot", "punto")
        ],
        redaction.NAME_NEAR_PROVIDER: [f"jdoe88 de {mail}" for mail in mails],
        redaction.PROVIDER_NEAR_NAME: [f"{mail}: jdoe88" for mail in mails],
    }
    assert texts.keys() == redaction._CORES.keys()
    for rule, matched in texts.items():
        for text in matched:
            assert rule.search(text) is not None, text
            for typed in (text, TITLO.join(text)):
                assert rule not in redaction._needless(typed), ascii(typed)
    for mark in (*MARKS, "_", "ª", "º", "•"):
        assert redaction._EMAIL_JOINT.search(f"jdoe88{mark}at{mark}gmail") is not None, mark
        assert redaction._ONE_JOINT_MARK.search(f"jdoe88{mark}at{mark}gmail") is not None, mark


def test_a_rule_that_is_passed_over_matches_nothing() -> None:
    """A text without what each match of a rule has in it is not read by the rule (_needless), nor
    once more when it has no mark for a joint: that saves time, and may change nothing."""
    rng = random.Random(9781)  # noqa: S311 - reproducible test data, not secrets
    pieces = (
        "ana_lopez7", "jdoe88", " ", " ", "at", "arroba", "gmail", "g", "mail", "yahoo", "proton",
        "att", "verizon", ".", ",", "com", "net", "dot", "punto", "es", "one", "is", TITLO, "@",
        "#", "(", ")", "_", "•", "%40", ":", "att.net", "305", "atgmail", "dotcom", "arrobaverizon",
    )  # fmt: skip
    read = dict.fromkeys(redaction._CORES, 0)
    without_joint = 0
    for _ in range(4000):
        text = _clean("".join(rng.choice(pieces) for _ in range(rng.randint(3, 12))))
        unmarked = "".join(char for char in text if char not in redaction._MARK_CHARS)
        needless = redaction._needless(text)
        for rule in redaction._CORES:
            if rule in needless:
                assert rule.search(text) is None, ascii(text)
                assert rule.search(unmarked) is None, ascii(text)
            read[rule] += rule not in needless
        if redaction._ONE_JOINT_MARK.search(text) is None:
            without_joint += 1
            assert redaction._EMAIL_JOINT.search(text) is None, ascii(text)
    # Both happen: no rule reads every text, and each reads some.
    assert all(20 < count < 3500 for count in read.values()), read.values()
    assert without_joint > 100


# The two rules are pinned by what they mask, too: a form added to one of them would move the
# baseline above with it.


@pytest.mark.parametrize("two", [a + b for a in "/:;," for b in "-/."], ids=ascii)
def test_two_marks_at_either_joint_of_a_phone(two: str) -> None:
    for mark in OTHER_MARKS:
        for phone in (f"245{two}318{mark}7642", f"245{mark}318{two}7642"):
            for sentence in ("{}", "it is {} ok"):
                text, expected = sentence.format(phone), _clean(sentence.format(MASK))
                assert redact_contacts(text) == RedactionResult(expected, True), text
                assert redact_text(text, KnownValues()) == RedactionResult(expected, True), text


@pytest.mark.parametrize("mark", MARKS, ids=MARK_IDS)
def test_a_name_beside_two_providers_is_masked_whole(mark: str) -> None:
    for before in ("gmailcom.", "gmail com+", "hotmail,net-", "yahoo,com+"):
        for start in ("User:", "ana/", "mi correo-"):
            text = f"{start}{before}ana_lopez7{mark}yahoo.com"
            for result in (redact_contacts(text), redact_text(text, KnownValues())):
                assert result.redacted, text
                assert "lopez" not in result.text, text
                assert "7" not in result.text, text


EMOJI: Final = chr(0x1F525)
HOSTILE: Final = {
    "groups": "305;" * 1250,
    "groups_spaced": "305 ; ; ; " * 500,
    "pairs": "305;555;" * 625,
    "near_phones": "305;555;014 " * 417,
    "phones": "305;555;0142;" * 385,
    "lists": "245, 318, 1764, " * 313,
    "prices": "$245, 318, 7642$, " * 278,
    "after_a_phone_word": "call me at 845, 915, 1045, " * 185,
    "phone_words": "call me at " * 453 + "845, 915, 1045",
    "sums": "+1245 +318 " * 455,
    "long_joints": ("305" + ";" * 40) * 117,
    "wide_joints": ("305" + " " * 40) * 117,
    "one_wide_joint": "305" + " " * 2400 + ";" + " " * 2400 + "555;014",
    "wide_marks": "305" + (" " * 30 + ";") * 160,
    "emoji_joints": ("305" + EMOJI * 40) * 117,
    "one_emoji_joint": "305" + EMOJI * 2400 + "555" + EMOJI * 2400 + "014",
    "ones": "1;" * 2500,
    "pluses": "+1 " * 1667,
    "brackets": "(305 " * 1000,
    "bullets": "305••555••" * 500,
    "masks": "305•••" * 834,
    "names": "analopez#" * 556,
    "one_long_name": "a" * 5000 + "#gmail",
    "name_of_marks": "a_" * 2500,
    "name_of_at_words": "a_at_" * 1000,
    "marks": "#" * 5000,
    "names_and_providers": "a_gmail." * 625,
    "providers": "abc#gmail" * 556,
    "name_then_spaces": "analopez" + " " * 4992,
    "names_and_spaces": "jdoe88 gmail " * 385,
    "name_wide_mark": "jdoe88" + " " * 2400 + "#" + " " * 2400 + "gmail",
    "dotted_name": "a." * 2490 + "b gmail.com",
    "open_brackets": "abc (" * 1000,
    "bracket_then_spaces": "abc (" + " " * 4995,
    "letters_then_spaces": "abc (a" + " " * 4994,
}


@pytest.mark.parametrize("text", HOSTILE.values(), ids=HOSTILE.keys())
def test_worst_cases_finish_quickly(text: str) -> None:
    """The budget of test_redaction.py: at the field cap, both passes, and on a longer text no more
    than that over the floor's own time."""
    assert_within_the_floor_budget(text)
