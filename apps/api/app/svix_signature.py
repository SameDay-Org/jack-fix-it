"""Svix webhook signatures, which Resend's webhooks carry (#878).

The scheme, as https://docs.svix.com/receiving/verifying-payloads/how-manual describes it (read
2026-12-23): the headers `svix-id`, `svix-timestamp` (seconds since the epoch) and
`svix-signature` (a space-separated list of `v1,<base64>`); a signature is the HMAC-SHA256 of
`<id>.<timestamp>.<body>` under the bytes the secret holds in base64 after its `whsec_` prefix;
the id is the same when a delivery is sent again. Written with `hmac` and `hashlib`, no SDK: the
test suite checks it against the vector on that page.

A pure module (no settings, no I/O): `app.config` checks a configured secret's shape with
`signing_key`, and `app.integrations.resend_inbound` verifies a delivery with `verify_signature`.
The errors carry nothing about the request.
"""

import base64
import binascii
import hashlib
import hmac
import re
from typing import Final

WHSEC_PREFIX: Final = "whsec_"
# The shortest signing key taken, in bytes: Svix's are 24, its documented test vector's is 18.
MIN_SIGNING_KEY_BYTES: Final = 16
_SIGNATURE_VERSION: Final = "v1"
# A svix-id is `msg_` and letters and digits. No dot, on purpose: the signed text joins id,
# timestamp and body with dots, so an id that may hold one would let a signed delivery be cut at
# another place (another "timestamp" taken from inside the body) and pass as fresh forever.
_MESSAGE_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,128}")
_TIMESTAMP: Final = re.compile(r"[0-9]{1,12}")
_SIGNATURE_HEADER_MAX: Final = 1024


class InvalidSignatureError(Exception):
    """A header is missing or malformed, the timestamp is too old or too far ahead, or no `v1`
    signature matches the body."""


def signing_key(secret: str) -> bytes:
    """The HMAC key a `whsec_` secret holds. ValueError (naming nothing) when it is not one."""
    if not secret.startswith(WHSEC_PREFIX):
        raise ValueError("not a whsec_ signing secret")
    try:
        key = base64.b64decode(secret[len(WHSEC_PREFIX) :], validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("not a whsec_ signing secret") from None
    if len(key) < MIN_SIGNING_KEY_BYTES:
        raise ValueError("not a whsec_ signing secret")
    return key


def sign(key: bytes, message_id: str, timestamp: str, body: bytes) -> bytes:
    """The HMAC-SHA256 of `<id>.<timestamp>.<body>`: what one `v1` entry holds in base64."""
    signed = b".".join((message_id.encode("ascii"), timestamp.encode("ascii"), body))
    return hmac.new(key, signed, hashlib.sha256).digest()


def verify_signature(
    body: bytes,
    *,
    message_id: str | None,
    timestamp: str | None,
    signature: str | None,
    key: bytes,
    tolerance_seconds: int,
    now: float,
) -> None:
    """Returns only when one `v1` signature of the header is the HMAC of this exact body under
    `key`, and the signed timestamp is within `tolerance_seconds` of `now`, before or after.
    Raises InvalidSignatureError otherwise, with nothing about the request in it.

    Every entry is compared, in constant time each (`hmac.compare_digest`), with no early exit:
    how long the check takes says nothing about which entry matched or how far one got."""
    if tolerance_seconds <= 0:
        raise ValueError("tolerance must be positive")  # a replay would never expire
    if message_id is None or timestamp is None or signature is None:
        raise InvalidSignatureError
    if not _MESSAGE_ID.fullmatch(message_id) or not _TIMESTAMP.fullmatch(timestamp):
        raise InvalidSignatureError
    if len(signature) > _SIGNATURE_HEADER_MAX or not signature.isascii():
        raise InvalidSignatureError
    if abs(now - int(timestamp)) > tolerance_seconds:
        raise InvalidSignatureError
    expected = sign(key, message_id, timestamp, body)
    matched = False
    for entry in signature.split(" "):
        version, _, encoded = entry.partition(",")
        if version != _SIGNATURE_VERSION:
            continue
        try:
            candidate = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            continue
        matched |= hmac.compare_digest(candidate, expected)
    if not matched:
        raise InvalidSignatureError
