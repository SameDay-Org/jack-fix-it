"""The support chat's subject (#811, the Vault's N1 on #807). The team reads it in the panel's
list as the pro typed it. So a subject with nothing visible, or with an invisible format
character that can hide or reverse text, is refused (422) and nothing is stored. The two joiners
that real text needs stay allowed (SUBJECT_FORMAT_ALLOWED). The `Subject` type has one field,
SupportChatIn.subject (POST /v1/support/chats)."""

import sys
import unicodedata
from typing import Final

import httpx
import pytest
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.support_chat.schemas import SUBJECT_FORMAT_ALLOWED, Subject
from tests.job_world import JobWorld
from tests.test_support_chat_api import VALIDATION_ERROR, rows, start, world

__all__ = ["world"]  # a fixture, used by name

SUBJECT: Final = TypeAdapter(Subject)
ZWJ: Final = "\N{ZERO WIDTH JOINER}"
ZWNJ: Final = "\N{ZERO WIDTH NON-JOINER}"
# The bidi embeddings and overrides (U+202A-U+202E) and isolates (U+2066-U+2069).
BIDI_CONTROLS: Final = tuple(chr(code) for code in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))
# Every format character (category Cf) of this Python's Unicode.
FORMAT_CHARACTERS: Final = tuple(
    chr(code) for code in range(sys.maxunicode + 1) if unicodedata.category(chr(code)) == "Cf"
)
# A subdivision flag: the black flag, then "gbeng" in tag characters, then the cancel tag.
ENGLAND_FLAG: Final = (
    "\N{WAVING BLACK FLAG}"
    + "".join(chr(0xE0000 + ord(letter)) for letter in "gbeng")
    + "\N{CANCEL TAG}"
)
FAMILY: Final = ZWJ.join(("\N{MAN}", "\N{WOMAN}", "\N{GIRL}"))
TECHNOLOGIST: Final = "\N{WOMAN}" + ZWJ + "\N{PERSONAL COMPUTER}"
# Persian "mi-khaham" (I want): the non-joiner keeps the prefix apart without a space.
PERSIAN: Final = (
    "".join(map(chr, (0x0645, 0x06CC)))
    + ZWNJ
    + "".join(map(chr, (0x062E, 0x0648, 0x0627, 0x0647, 0x0645)))
)
KEYCAP_ONE: Final = "1\N{VARIATION SELECTOR-16}\N{COMBINING ENCLOSING KEYCAP}"
WAVE: Final = "\N{WAVING HAND SIGN}\N{EMOJI MODIFIER FITZPATRICK TYPE-4}"


def refused(subject: str) -> bool:
    try:
        SUBJECT.validate_python(subject)
    except ValidationError:
        return True
    return False


# --- The type -------------------------------------------------------------------------------


def test_the_allowed_format_characters_are_the_two_joiners() -> None:
    assert {ZWJ, ZWNJ} == SUBJECT_FORMAT_ALLOWED
    assert set(BIDI_CONTROLS) <= set(FORMAT_CHARACTERS)
    assert len(FORMAT_CHARACTERS) > 150  # the sweep below is not empty


def test_every_format_character_but_the_two_joiners_is_refused_inside_text() -> None:
    wrong = [
        f"U+{ord(char):04X}"
        for char in FORMAT_CHARACTERS
        if refused(f"Payout {char}question") == (char in SUBJECT_FORMAT_ALLOWED)
    ]

    assert wrong == []


@pytest.mark.parametrize(
    "subject",
    [
        "\N{ZERO WIDTH SPACE}" * 3,
        " \N{ZERO WIDTH SPACE}\N{IDEOGRAPHIC SPACE}\N{WORD JOINER} ",
        "\N{ZERO WIDTH NO-BREAK SPACE}",
        ZWJ + ZWNJ,
        f" {ZWJ}\N{EM SPACE}{ZWNJ} ",
        ZWJ + "\N{PARAGRAPH SEPARATOR}" + ZWJ,
        ZWNJ + "\N{LINE SEPARATOR}" + ZWNJ,
        "\x01\x02\x7f",
        chr(0x0378) + chr(0x0379),
        f"{ZWJ}\x01{chr(0x0378)}",
    ],
    ids=[
        "zero-width-only",
        "zero-width-and-spaces",
        "byte-order-mark-only",
        "joiners-only",
        "joiners-and-spaces",
        "joiners-and-a-paragraph-separator",
        "joiners-and-a-line-separator",
        "controls-only",
        "unassigned-only",
        "joiner-control-unassigned",
    ],
)
def test_a_subject_with_nothing_visible_is_refused(subject: str) -> None:
    assert refused(subject)


def test_the_length_counts_the_trimmed_text_joiners_included_and_a_nul_is_refused() -> None:
    longest = ("a" + ZWJ) * 40

    assert SUBJECT.validate_python(f"  {longest}\n ") == longest
    assert len(longest) == 80
    assert refused(longest + "a")
    assert refused("Payout \x00 question")


# --- The route ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "subject",
    [
        "\N{ZERO WIDTH SPACE}" * 3,
        ZWJ + ZWNJ,
        "Invoice \N{RIGHT-TO-LEFT OVERRIDE}fdp.exe",
        "Payout \N{RIGHT-TO-LEFT ISOLATE}late\N{POP DIRECTIONAL ISOLATE}",
        "Pay\N{ZERO WIDTH SPACE}out question",
        "Payout\N{SOFT HYPHEN} question",
        f"Help {ENGLAND_FLAG}",
        "\x01\x02",
        chr(0x0378),
    ],
    ids=[
        "zero-width-only",
        "joiners-only",
        "bidi-override-in-text",
        "bidi-isolate-in-text",
        "zero-width-space-in-text",
        "soft-hyphen-in-text",
        "tag-characters",
        "controls-only",
        "unassigned-only",
    ],
)
async def test_an_unreadable_subject_is_422_and_stores_nothing(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, subject: str
) -> None:
    response = await start(db_client, world.pro, subject)

    assert (response.status_code, response.json()) == (422, VALIDATION_ERROR)
    assert await rows(db_session) == []


@pytest.mark.parametrize(
    "subject",
    [
        "Pagamento atrasado: não recebi a transferência",
        "¿Por qué no llegó mi pago?",
        "Crème brûlée façade naïve",
        f"Family account {FAMILY}",
        f"{TECHNOLOGIST} app question",
        PERSIAN,
        f"{KEYCAP_ONE} step missing",
        f"{WAVE} hello",
    ],
    ids=[
        "portuguese",
        "spanish",
        "accented",
        "emoji-family-joiners",
        "emoji-profession-joiner",
        "persian-non-joiner",
        "keycap",
        "skin-tone",
    ],
)
async def test_a_readable_subject_is_stored_as_typed(
    db_client: httpx.AsyncClient, db_session: AsyncSession, world: JobWorld, subject: str
) -> None:
    response = await start(db_client, world.pro, f" {subject} ")

    assert response.status_code == 201, response.text
    assert response.json()["subject"] == subject
    assert [chat.subject for chat in await rows(db_session)] == [subject]
