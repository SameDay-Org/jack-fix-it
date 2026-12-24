"""Svix webhook signatures (#878): `app.svix_signature`, alone. The vector is the one on
https://docs.svix.com/receiving/verifying-payloads/how-manual."""

import base64

import pytest

from app.svix_signature import InvalidSignatureError, sign, signing_key, verify_signature

SECRET = "whsec_plJ3nmyCDGBKInavdOK15jsl"
BODY = b'{"event_type":"ping","data":{"success":true}}'
MESSAGE_ID = "msg_loFOjxBNrRLzqYUf"
TIMESTAMP = "1731705121"
SIGNATURE = "v1,rAvfW3dJ/X/qxhsaXPOyyCGmRKsaKWcsNccKXlIktD0="
NOW = 1731705121.0
KEY = signing_key(SECRET)


def verify(
    body: bytes = BODY,
    *,
    message_id: str | None = MESSAGE_ID,
    timestamp: str | None = TIMESTAMP,
    signature: str | None = SIGNATURE,
    key: bytes = KEY,
    tolerance: int = 300,
    now: float = NOW,
) -> None:
    verify_signature(
        body,
        message_id=message_id,
        timestamp=timestamp,
        signature=signature,
        key=key,
        tolerance_seconds=tolerance,
        now=now,
    )


def signed(body: bytes, message_id: str = MESSAGE_ID, timestamp: str = TIMESTAMP) -> str:
    return "v1," + base64.b64encode(sign(KEY, message_id, timestamp, body)).decode()


def test_svix_documented_vector_verifies() -> None:
    verify()


def test_a_signature_is_the_hmac_of_id_timestamp_and_body() -> None:
    assert signed(BODY) == SIGNATURE


@pytest.mark.parametrize(
    "changed",
    [
        {"body": BODY + b" "},
        {"body": b""},
        {"message_id": "msg_loFOjxBNrRLzqYUg"},
        {"timestamp": "1731705122"},
        {"key": signing_key("whsec_" + base64.b64encode(b"k" * 24).decode())},
        {"signature": "v1,rAvfW3dJ/X/qxhsaXPOyyCGmRKsaKWcsNccKXlJktD0="},
        {"signature": "v2,rAvfW3dJ/X/qxhsaXPOyyCGmRKsaKWcsNccKXlIktD0="},
        {"signature": "rAvfW3dJ/X/qxhsaXPOyyCGmRKsaKWcsNccKXlIktD0="},
        {"signature": "v1,"},
        {"signature": "v1,not base64!"},
        {"signature": ""},
        {"signature": "v1,rAvfW3dJ/X/qxhsaXPOyyCGmRKsaKWcsNccKXlIktD0=\u00e9"},
        {"signature": "v1," + "A" * 1100},
    ],
)
def test_anything_but_this_body_id_time_and_key_is_refused(changed: dict[str, object]) -> None:
    with pytest.raises(InvalidSignatureError):
        verify(**changed)  # type: ignore[arg-type]  # each case names one keyword of verify


@pytest.mark.parametrize("missing", ["message_id", "timestamp", "signature"])
def test_a_missing_header_is_refused(missing: str) -> None:
    with pytest.raises(InvalidSignatureError):
        verify(**{missing: None})  # type: ignore[arg-type]  # one keyword of verify, as None


@pytest.mark.parametrize("seconds", [-301, 301, 86_400, -86_400])
def test_a_timestamp_outside_the_tolerance_is_refused_either_way(seconds: int) -> None:
    with pytest.raises(InvalidSignatureError):
        verify(now=NOW + seconds)


@pytest.mark.parametrize("seconds", [-300, 0, 300])
def test_a_timestamp_within_the_tolerance_verifies(seconds: int) -> None:
    verify(now=NOW + seconds)


@pytest.mark.parametrize(
    "timestamp", ["", " 1731705121", "1731705121 ", "1731705121.0", "+1731705121", "१७३१७०५१२१"]
)
def test_a_timestamp_that_is_not_plain_digits_is_refused(timestamp: str) -> None:
    with pytest.raises(InvalidSignatureError):
        verify(timestamp=timestamp)


@pytest.mark.parametrize("message_id", ["", "msg a", "msg.1", "msg\n", "m" * 129, "msg_é"])
def test_a_message_id_with_anything_but_letters_digits_dash_and_underscore_is_refused(
    message_id: str,
) -> None:
    with pytest.raises(InvalidSignatureError):
        verify(message_id=message_id)


def test_a_signed_delivery_cannot_be_cut_at_another_dot() -> None:
    """`<id>.<timestamp>.<body>` is one text: a body that starts with digits and a dot would let
    the same signature pass for a longer id and a "timestamp" taken from the body, were a dot
    allowed in the id."""
    later = str(int(TIMESTAMP) + 86_400)
    body = later.encode() + b'.{"type":"x"}'
    signature = signed(body)
    verify(body, signature=signature)  # as it was signed
    with pytest.raises(InvalidSignatureError):
        verify(
            b'{"type":"x"}',
            message_id=f"{MESSAGE_ID}.{TIMESTAMP}",
            timestamp=later,
            signature=signature,
            now=float(later),
        )


def test_one_matching_signature_among_several_verifies() -> None:
    other = "v1," + base64.b64encode(b"x" * 32).decode()
    verify(signature=f"{other} v2,abc {SIGNATURE}")
    verify(signature=f"{SIGNATURE} {other}")
    with pytest.raises(InvalidSignatureError):
        verify(signature=f"{other} {other}")


def test_a_tolerance_that_never_expires_a_delivery_is_a_bug() -> None:
    with pytest.raises(ValueError, match="tolerance"):
        verify(tolerance=0)


@pytest.mark.parametrize(
    "secret",
    [
        "",
        "plJ3nmyCDGBKInavdOK15jsl",
        "whsec_",
        "whsec_not base64",
        "whsec_" + base64.b64encode(b"short").decode(),
        "WHSEC_plJ3nmyCDGBKInavdOK15jsl",
    ],
)
def test_a_secret_that_is_not_a_whsec_one_is_refused_without_its_value(secret: str) -> None:
    with pytest.raises(ValueError, match="not a whsec_ signing secret") as refused:
        signing_key(secret)
    if len(secret) > len("whsec_"):
        assert secret not in str(refused.value)


def test_the_error_carries_nothing_of_the_request() -> None:
    with pytest.raises(InvalidSignatureError) as refused:
        verify(signature="v1,AAAA")
    assert refused.value.args == ()
