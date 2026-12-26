"""Settings, read only from environment variables (plus apps/api/.env for local development)."""

import ipaddress
import logging
import os
import re
from functools import lru_cache
from typing import Annotated, Final, Literal, Self
from urllib.parse import urlsplit

from email_validator import EmailNotValidError, validate_email
from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from starlette.requests import Request

from app.crypto import KeyringError, OriginalCipher, parse_keyring
from app.svix_signature import signing_key

logger = logging.getLogger(__name__)

AppEnv = Literal["development", "test", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
# What the orphan upload sweep does (#191): nothing, count only, or delete.
OrphanUploadMode = Literal["off", "dry_run", "delete"]
# The languages an email setting may name (the emails' copy is English and Spanish).
EmailLocale = Literal["en", "es"]

# The safe-copy sweep's optional settings (#473): an invalid value falls back to its documented
# default instead of stopping the worker (#491 round 1), with each one's highest accepted value.
_RESWEEP_SETTINGS: dict[str, int | None] = {
    "media_sanitize_resweep_minutes": 60,
    "media_sanitize_resweep_after_minutes": None,
    "media_sanitize_resweep_batch_size": None,
    "media_sanitize_resweep_timeout_seconds": None,
}

# Optional whole-number settings that a bad value must never stop the API or the worker for: a
# value that is not a whole number from 1 to its highest (None: no highest) is the field's
# default, with a warning naming the setting, never its value (_int_or_default, #478).
_FALLBACK_INT_SETTINGS: dict[str, int | None] = {
    "redispatch_sweep_minutes": 60,
    "redispatch_sweep_timeout_seconds": None,
    "redispatch_max_age_days": None,
    "redispatch_batch_size": None,
    "redispatch_retry_minutes": None,
    "profile_photo_copy_minutes": 60,
    "profile_photo_copy_batch_size": None,
    "profile_photo_copy_timeout_seconds": None,
}

# The email adapter's budget for one send: httpx applies its timeout to connect, write, read and
# pool separately, so one send can take this many timeouts (and the adapter caps the whole of it).
RESEND_HTTP_PHASES: Final = 4

# CLIENT_IP_HEADER (#762): X-Forwarded-For is uvicorn's own reading (leave the setting unset); an
# x-jfi-* header carries a caller's own value, never an edge's.
_UVICORN_CLIENT_HEADER = "x-forwarded-for"
_FORBIDDEN_CLIENT_HEADER_PREFIX = "x-jfi-"


# Variables Railway sets itself on every service of a deployment (docs.railway.com/reference/
# variables, "Railway-provided variables"). Any one of them, non-empty, means this process runs on
# Railway whatever APP_ENV says: an absent APP_ENV selects `development`, and a guard that only
# looked at APP_ENV would then fail open exactly where it matters. CI and a developer's machine
# set none of them.
RAILWAY_MARKERS: Final = (
    "RAILWAY_ENVIRONMENT_NAME",
    "RAILWAY_ENVIRONMENT_ID",
    "RAILWAY_PROJECT_ID",
    "RAILWAY_SERVICE_ID",
    "RAILWAY_DEPLOYMENT_ID",
)


# The environments that skip the deployed checks (the others are `staging` and `production`).
_NON_PRODUCTION_ENVS: Final = ("development", "test")


def running_on_railway() -> bool:
    """Whether the process environment says this is a Railway deployment (read at call time)."""
    return any(os.environ.get(name, "").strip() for name in RAILWAY_MARKERS)


# Address space no peer connects from, added to each family's list BEFORE the cover check (#822):
# a list that leaves out only this space trusts every peer that can exist, and would otherwise
# pass ("0.0.0.0/1,128.0.0.0/2,192.0.0.0/3" is everything but multicast and reserved space). Only
# the check reads them: no list gains a trusted peer.
_NO_PEER_V4: Final = (ipaddress.IPv4Network("224.0.0.0/3"),)  # multicast and reserved
_NO_PEER_V6: Final = (
    ipaddress.IPv6Network("::ffff:0:0/96"),  # IPv4-mapped: a peer on it is read as its IPv4
    ipaddress.IPv6Network("ff00::/8"),  # multicast
)


def _trusts_every_peer(forwarded_allow_ips: str) -> bool:
    """Whether FORWARDED_ALLOW_IPS trusts every address of a family: `*`, a network of prefix
    length 0, or networks that together cover one (0.0.0.0/1 with 128.0.0.0/1, ::/1 with 8000::/1,
    #817): the networks of each family are collapsed first, so a union is a /0 as well. The space
    no peer connects from (`_NO_PEER_V4`, `_NO_PEER_V6`) counts as covered, so a list that skips
    only that space is a /0 too (#822). A list that covers less than a whole family (a /1 alone,
    say) is the operator's to judge: the edge's own range may well be public, so nothing here
    refuses a routable network.

    An entry with an IPv6 zone id (`::%eth0/1`) is read as the network without its zone: it can
    complete a cover, so a list that only covers a family through zoned entries is refused. That
    over-refusal is the safe direction: a zone names a local interface, never an edge's range."""
    v4: list[ipaddress.IPv4Network] = list(_NO_PEER_V4)
    v6: list[ipaddress.IPv6Network] = list(_NO_PEER_V6)
    for entry in (part.strip() for part in forwarded_allow_ips.split(",")):
        if entry == "*":
            return True
        try:
            network = ipaddress.ip_network(entry)
        except ValueError:
            continue
        if isinstance(network, ipaddress.IPv4Network):
            v4.append(network)
        else:
            v6.append(network)
    return any(network.prefixlen == 0 for network in ipaddress.collapse_addresses(v4)) or any(
        network.prefixlen == 0 for network in ipaddress.collapse_addresses(v6)
    )


# The longest local part of an address (RFC 5321 §4.5.3.1.1).
SUPPORT_REPLY_TO_LOCAL_MAX: Final = 64
# A ticket's reply token (#878): 128 random bits in lower-case hex, added to SUPPORT_REPLY_TO's
# local part after a plus. The local part may be this long at most for the result to fit.
SUPPORT_REPLY_TOKEN_LENGTH: Final = 32
SUPPORT_REPLY_TO_TOKEN_LOCAL_MAX: Final = (
    SUPPORT_REPLY_TO_LOCAL_MAX - 1 - SUPPORT_REPLY_TOKEN_LENGTH
)
# The most addresses SUPPORT_OWN_ADDRESSES lists (#986): each is compared with the sender of every
# received mail and with the author of every mail it quotes.
SUPPORT_OWN_ADDRESSES_MAX: Final = 20

_ASYNC_SCHEME = "postgresql+asyncpg://"
_SYNC_SCHEMES = ("postgres://", "postgresql://")

# Environments where a missing or weak JWT_SECRET stops startup.
_JWT_SECRET_REQUIRED_IN: tuple[AppEnv, ...] = ("staging", "production")
JWT_SECRET_MIN_LENGTH = 32
# Object storage settings that deployed environments must set (D6.2, #35).
_STORAGE_REQUIRED_IN = _JWT_SECRET_REQUIRED_IN
_STORAGE_SETTINGS: tuple[str, ...] = (
    "s3_endpoint_url",
    "s3_bucket",
    "s3_access_key_id",
    "s3_secret_access_key",
)
MIB = 1024 * 1024
# The longest target of the panel's home board (#777): 30 days, in each setting's unit.
HOME_TARGET_MAX_MINUTES = 30 * 24 * 60
HOME_TARGET_MAX_HOURS = 30 * 24
# Twilio Verify settings that deployed environments must set (D4.3, #26).
_TWILIO_REQUIRED_IN = _JWT_SECRET_REQUIRED_IN
_TWILIO_SETTINGS: tuple[str, ...] = (
    "twilio_account_sid",
    "twilio_auth_token",
    "twilio_verify_service_sid",
)
# The HMAC key for PII in rate-limit keys (#137): required where a weak one stops startup.
RATE_LIMIT_KEY_SECRET_REQUIRED_IN = _JWT_SECRET_REQUIRED_IN
RATE_LIMIT_KEY_SECRET_MIN_LENGTH = 32
# The web service's key (#409, #86): required where deployed, as long as the HMAC keys.
WEB_SERVICE_KEY_REQUIRED_IN = _JWT_SECRET_REQUIRED_IN
WEB_SERVICE_KEY_MIN_LENGTH = 32
# The HMAC key that derives each rotated refresh token (#152): required when deployed.
REFRESH_ROTATION_SECRET_REQUIRED_IN = _JWT_SECRET_REQUIRED_IN
REFRESH_ROTATION_SECRET_MIN_LENGTH = 32
# Email through Resend (D4.3, #27): deployed environments must be able to send.
_EMAIL_REQUIRED_IN = _JWT_SECRET_REQUIRED_IN
_EMAIL_SETTINGS: tuple[str, ...] = ("resend_api_key", "email_from")
# Stripe Connect payouts (D7.1, #39): deployed environments must reach Stripe, and Stripe must
# reach the API's public onboarding pages over https.
_STRIPE_REQUIRED_IN = _JWT_SECRET_REQUIRED_IN
_STRIPE_SETTINGS: tuple[str, ...] = ("stripe_secret_key", "public_api_url")
# Stripe stays in test mode until launch (ADR 0005): a live key works in production only.
_STRIPE_LIVE_KEY_PREFIXES = ("sk_live_", "rk_live_")
_STRIPE_LIVE_PUBLISHABLE_KEY_PREFIXES = ("pk_live_",)
# A Stripe publishable key, test or live: it is returned to customers (the Payment Sheet), so a
# secret (sk_) or restricted (rk_) key, or anything else, must never pass as one (#58).
_STRIPE_PUBLISHABLE_KEY = re.compile(r"pk_(test|live)_[A-Za-z0-9]+")
# Where a missing chat original key is logged at startup (#72): the API still starts, and no
# original is stored until the key is set (fail closed).
CHAT_ORIGINAL_KEY_EXPECTED_IN = _JWT_SECRET_REQUIRED_IN
# Where the pros' live positions need a Redis of their own, LOCATION_REDIS_URL (#350): the
# API still starts without it, and the position routes answer 503. Elsewhere they use
# REDIS_URL's.
LOCATION_REDIS_REQUIRED_IN = _JWT_SECRET_REQUIRED_IN
_REDIS_URL_SCHEMES = ("redis://", "rediss://", "unix://")


def is_publishable_key(value: str) -> bool:
    """Whether `value` has the shape of a Stripe publishable key (pk_test_ or pk_live_)."""
    return _STRIPE_PUBLISHABLE_KEY.fullmatch(value) is not None


# Stripe keeps an idempotency key at least this long (its documented 24 hours): Stripe's fact,
# not a setting.
STRIPE_IDEMPOTENCY_KEY_RETENTION_SECONDS = 86_400
# The Stripe calls one attempt at a job's transfer makes at most (#68): the lookup of an
# earlier attempt's transfer, the payment's charge, the create.
TRANSFER_ATTEMPT_STRIPE_CALLS = 3
# The Stripe calls one attempt at a dispute's refund makes at most (#76): the lookup of an
# earlier attempt's refund, the create.
REFUND_ATTEMPT_STRIPE_CALLS = 2
# Upper bound on passwords (NIST 800-63B allows a cap); also bounds the Argon2 input.
PASSWORD_MAX_LENGTH = 128


def normalize_database_url(url: str) -> str:
    """Railway gives postgres:// or postgresql://; SQLAlchemy async needs postgresql+asyncpg://."""
    if url.startswith(_ASYNC_SCHEME):
        return url
    for scheme in _SYNC_SCHEMES:
        if url.startswith(scheme):
            return _ASYNC_SCHEME + url.removeprefix(scheme)
    raise ValueError(
        "DATABASE_URL must start with postgres://, postgresql:// or postgresql+asyncpg://"
    )


def parse_country_codes(value: str) -> list[str]:
    """Split a CSV of calling codes such as "+1,+52"; ignore blanks."""
    return [code.strip() for code in value.split(",") if code.strip()]


def parse_codecs(value: str) -> list[str]:
    """Split a CSV of ffmpeg codec names such as "h264,hevc"; ignore blanks and case."""
    return [codec.strip().lower() for codec in value.split(",") if codec.strip()]


def parse_percents(value: str) -> list[int]:
    """Split a CSV of whole percents such as "5,10,15"; ignore blanks. ASCII digits only:
    int() would take other scripts' digits too."""
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if not all(re.fullmatch(r"[0-9]{1,4}", part) for part in parts):
        raise ValueError("TIP_PRESET_PERCENTS must list whole percents such as 5,10,15")
    return [int(part) for part in parts]


def parse_cors_origins(value: str) -> list[str]:
    """Split a CSV of origins; ignore blanks and trailing slashes."""
    return [origin.strip().rstrip("/") for origin in value.split(",") if origin.strip()]


def parse_own_addresses(value: str) -> list[str]:
    """Split a CSV of addresses; the blanks around an entry and an empty entry are ignored."""
    return [entry.strip() for entry in value.split(",") if entry.strip()]


def is_one_plain_address(value: str) -> bool:
    """Whether `value` is exactly ONE plain ASCII address with a local part of at most 64
    characters (RFC 5321): no list, display name, quoted local part, whitespace or line break."""
    if not value.isascii() or len(value.rpartition("@")[0]) > SUPPORT_REPLY_TO_LOCAL_MAX:
        return False
    try:
        validate_email(value, check_deliverability=False)
    except EmailNotValidError:
        return False
    return True


def check_public_api_url(value: str) -> str:
    """An absolute http(s) URL with no query or fragment, without its trailing slash."""
    url = urlsplit(value)
    if url.scheme not in ("http", "https") or not url.netloc or url.query or url.fragment:
        raise ValueError("PUBLIC_API_URL must be an absolute http(s) URL with no query")
    return value.rstrip("/")


def check_panel_invite_url(value: str) -> str:
    """An absolute http(s) URL with no query or fragment, without its trailing slash: the
    panel's invite page, to which the emailed link adds `#token=...` (#721)."""
    url = urlsplit(value)
    if url.scheme not in ("http", "https") or not url.netloc or url.query or url.fragment:
        raise ValueError(
            "PANEL_INVITE_URL must be an absolute http(s) URL with no query or fragment"
        )
    return value.rstrip("/")


# A legal document's version id (#97): letters, digits, ".", "-" and "_", up to 64 characters.
TERMS_VERSION_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
# The legal documents in force (#97, #674): the ids of the versions the website publishes
# (apps/web/src/features/legal/documents.ts). A new version is a change to these constants in
# a PR, together with the web document, never a setting someone has to remember to set.
TERMS_VERSION_IN_FORCE: Final = "terms-v3"
PRIVACY_VERSION_IN_FORCE: Final = "privacy-v3"
PRO_AGREEMENT_VERSION_IN_FORCE: Final = "pro-agreement-v3"
# The most tool runs one file's safe copy makes (#182): an HEVC video's ffprobe of the original,
# its ffmpeg remux, then ffprobe of the copy, of its decoder configuration and of its hidden
# frames. With the download and the upload, each bounded by MEDIA_SANITIZE_TIMEOUT_SECONDS, they
# are one file's timed steps. tests/test_media_sanitize.py counts the runs, so these cannot drift.
MEDIA_SANITIZE_TOOL_RUNS: Final = 5
MEDIA_SANITIZE_TIMED_STEPS: Final = MEDIA_SANITIZE_TOOL_RUNS + 2


class Settings(BaseSettings):
    # hide_input_in_errors: a validation error must not print env values such as secrets.
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    app_env: AppEnv = "development"
    # On Railway APP_ENV must be staging or production (#812, #824): this lets a scratch
    # environment run as development or test on purpose. Unset everywhere that matters.
    allow_non_production_env_on_railway: bool = False
    log_level: LogLevel = "INFO"
    # "::" listens on IPv6 and IPv4; Railway's private network is reached over IPv6.
    host: str = "::"
    port: int = 8000
    database_url: str
    redis_url: str
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    sentry_dsn: str | None = None
    health_check_timeout_seconds: float = Field(default=2.0, gt=0)
    # Largest request body in bytes (#523), refused with 413 before it is read. The Stripe
    # webhooks read up to stripe_webhook_max_body_bytes instead.
    http_max_body_bytes: int = Field(default=262_144, gt=0)
    # Required in staging and production; without it, auth endpoints answer a generic 500.
    jwt_secret: SecretStr | None = None
    access_token_ttl_seconds: int = Field(default=900, gt=0)
    refresh_token_ttl_seconds: int = Field(default=2_592_000, gt=0)
    password_min_length: int = Field(default=10, gt=0, le=PASSWORD_MAX_LENGTH)
    # Unauthenticated auth routes (D4.4, #28): requests per client IP per route per window,
    # and logins per email over the same window.
    auth_rate_limit_requests: int = Field(default=10, gt=0)
    auth_rate_limit_window_seconds: int = Field(default=60, gt=0)
    login_rate_limit_per_email: int = Field(default=5, gt=0)
    # Longest wait on Redis for one limit check (past it the request goes through: fail open)
    # or one password-reset code operation (past it the reset fails).
    rate_limit_timeout_seconds: float = Field(default=0.5, gt=0)
    # Longest wait on Redis to queue background work: dispatch from a request (#48) and the event
    # pushes (#55); past it the action still succeeds and the failure is logged.
    job_enqueue_timeout_seconds: float = Field(default=2.0, gt=0)
    # Keys the HMAC that turns an email or phone into a rate-limit key (#137). Required in
    # staging and production; elsewhere a documented, non-secret development key is used.
    rate_limit_key_secret: SecretStr | None = None
    # Keys the HMAC that derives a rotated refresh token from the one it replaces (#152), so
    # a retry after a lost response gets the same successor without storing it. Required in
    # staging and production; elsewhere a documented, non-secret development key is used.
    refresh_rotation_secret: SecretStr | None = None
    # Seconds after a rotation during which the old refresh token, presented again, gets the
    # same successor instead of revoking the session (#152). 0 turns the grace window off.
    refresh_reuse_grace_seconds: int = Field(default=30, ge=0)
    # The key the web app's server sends as X-JFI-Web-Key (#409, #86): only behind it is the
    # visitor address it forwards (X-JFI-Client-IP) trusted. Required in staging and production;
    # unset elsewhere, the web service's routes refuse every call.
    web_service_key: SecretStr | None = None
    # Proxies whose X-Forwarded-For uvicorn trusts for the client IP (CSV, or "*").
    forwarded_allow_ips: str = "127.0.0.1"
    # The one header a trusted proxy (FORWARDED_ALLOW_IPS) overwrites with the client's address
    # (#762): x-real-ip on Railway, whose edge rebuilds X-Forwarded-For. Unset: uvicorn reads
    # X-Forwarded-For as before. See app/client_ip.py for the trust boundary.
    client_ip_header: str | None = None
    # Seconds between two WARNING lines of one kind about that header's use (#762): the header
    # missing from a trusted proxy, or sent by a peer that is not one.
    client_ip_warn_interval_seconds: int = Field(default=60, gt=0)
    # Object storage, S3-compatible (R2 or Railway Buckets), reached only through presigned URLs.
    # Required in staging and production; without it, upload endpoints answer a generic 500.
    s3_endpoint_url: str | None = None
    s3_bucket: str | None = None
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_region: str = "auto"  # what R2 expects
    # The worker's own transfers (#173): seconds to connect, and to wait for each read.
    s3_connect_timeout_seconds: float = Field(default=10.0, gt=0)
    s3_read_timeout_seconds: float = Field(default=60.0, gt=0)
    # The API's own calls (#529: the pending uploads' listing, inside a request): short, with
    # few attempts, so a stalled storage answers 503 fast and frees its thread. And the most
    # one listing may take in all, whatever its pages.
    s3_request_connect_timeout_seconds: float = Field(default=2.0, gt=0)
    s3_request_read_timeout_seconds: float = Field(default=5.0, gt=0)
    s3_request_max_attempts: int = Field(default=2, ge=1)
    upload_pending_list_timeout_seconds: float = Field(default=10.0, gt=0)
    upload_url_ttl_seconds: int = Field(default=300, gt=0)
    # How long after its URL ends an issued upload still counts against the pending uploads'
    # ceiling (#529; the Foreman 2026-11-24, the Vault's N1): storage checks a URL when the
    # upload starts, so one begun in time can still be landing. The longest the app waits for
    # one PUT: 120 s plus the file at 128 KiB/s (apps/mobile/src/api/config.ts), about 920 s
    # for a 100 MiB video.
    upload_grant_grace_seconds: int = Field(default=1_200, ge=0)
    download_url_ttl_seconds: int = Field(default=300, gt=0)
    upload_max_image_bytes: int = Field(default=10 * MIB, gt=0)
    upload_max_video_bytes: int = Field(default=100 * MIB, gt=0)
    upload_max_document_bytes: int = Field(default=15 * MIB, gt=0)
    # Upload URLs one user may get per window (#529; Cesar 2026-11-23: 30 an hour): each lets
    # them store up to the purpose's largest size. And the most bytes of one user's uploads that
    # nothing holds yet (stored and not attached, or issued and not landed): past it, 413.
    upload_url_limit: int = Field(default=30, gt=0)
    upload_url_window_seconds: int = Field(default=3_600, gt=0)
    upload_pending_max_bytes: int = Field(default=200 * MIB, gt=0)
    # The worker's sweep of uploads no row references (#191): what it does (dry_run only counts
    # and logs; delete removes them), the age an upload must reach before it may count as
    # orphaned, how often it runs (a cron, in minutes of the hour), and the longest one run may
    # take (ARQ stops it there; the next run starts over). Delete by default (#529; Cesar
    # 2026-11-23): an upload nothing holds after 24 hours goes.
    orphan_upload_mode: OrphanUploadMode = "delete"
    orphan_upload_min_age_hours: int = Field(default=24, ge=1)
    orphan_upload_sweep_minutes: int = Field(default=60, ge=1, le=60)
    orphan_upload_sweep_timeout_seconds: int = Field(default=1_800, gt=0)
    # Phone verification by SMS code through Twilio Verify (D4.3, #26). Required in staging and
    # production; without them, the phone endpoints answer a generic 500.
    twilio_account_sid: str | None = None
    twilio_auth_token: SecretStr | None = None
    twilio_verify_service_sid: str | None = None
    twilio_timeout_seconds: float = Field(default=5.0, gt=0)
    # Calling codes a phone may start with (CSV): the service region, never hardcoded.
    phone_allowed_country_codes: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["+1"]
    )
    # Number prefixes refused even inside an allowed calling code (CSV, #526). By default the
    # NANP area codes of the countries other than the US and Canada that share +1: Bahamas,
    # Barbados, Anguilla, Antigua and Barbuda, British Virgin Islands, Cayman Islands, Bermuda,
    # Grenada, Turks and Caicos, Jamaica, Montserrat, Sint Maarten, Saint Lucia, Dominica,
    # Saint Vincent, Dominican Republic, Trinidad and Tobago, Saint Kitts and Nevis. Empty
    # refuses none.
    phone_excluded_prefixes: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "+1242", "+1246", "+1264", "+1268", "+1284", "+1345", "+1441", "+1473", "+1649",
            "+1658", "+1664", "+1721", "+1758", "+1767", "+1784", "+1809", "+1829", "+1849",
            "+1868", "+1869", "+1876",
        ]
    )  # fmt: skip
    # Codes sent and codes checked, per user and per phone, per AUTH_RATE_LIMIT_WINDOW_SECONDS.
    phone_otp_send_limit: int = Field(default=3, gt=0)
    phone_otp_check_limit: int = Field(default=5, gt=0)
    # Codes sent per PHONE_OTP_SEND_DAILY_WINDOW_SECONDS (#526), failing closed: per user and
    # per number, and per number range, the first PHONE_OTP_PREFIX_LENGTH characters of the
    # E.164 number (+1, the area code and the exchange by default).
    phone_otp_send_daily_limit: int = Field(default=5, gt=0)
    phone_otp_send_daily_prefix_limit: int = Field(default=30, gt=0)
    phone_otp_prefix_length: int = Field(default=8, ge=3, le=16)
    phone_otp_send_daily_window_seconds: int = Field(default=86_400, gt=0)
    # Email through Resend (D4.3, #27). Required in staging and production; without them, the
    # reset code is never sent (logged as an error).
    resend_api_key: SecretStr | None = None
    # The sender, e.g. "John Got It <no-reply@johngotit.com>" on a domain verified in Resend.
    email_from: str | None = None
    resend_timeout_seconds: float = Field(default=5.0, gt=0)
    # Password reset by emailed code (#27): how long a code lives, how many tries it allows,
    # and forgot/reset requests per IP and per email per AUTH_RATE_LIMIT_WINDOW_SECONDS.
    password_reset_code_ttl_seconds: int = Field(default=900, gt=0)
    password_reset_max_attempts: int = Field(default=5, gt=0)
    password_reset_request_limit: int = Field(default=3, gt=0)
    # New codes per account per window (Cesar, 2026-10-21): with the tries per code, this bounds
    # the guesses against one account per day (5 codes x 5 tries = 25 by default).
    password_reset_daily_limit: int = Field(default=5, gt=0)
    password_reset_daily_window_seconds: int = Field(default=86_400, gt=0)
    # Service requests (D8.1, #42): limits on what one request may carry, how often a customer
    # may create one, and how many a list page holds.
    request_intake_max_bytes: int = Field(default=16_384, gt=0)
    request_media_max_items: int = Field(default=10, gt=0)
    request_create_limit: int = Field(default=10, gt=0)
    request_create_window_seconds: int = Field(default=3_600, gt=0)
    # How long a create's Idempotency-Key answers its retries with the request it made (#264).
    request_idempotency_window_seconds: int = Field(default=86_400, gt=0)
    request_list_default_limit: int = Field(default=20, gt=0)
    request_list_max_limit: int = Field(default=50, gt=0)
    # Reverse geocoding through Google (D8.2, #215): the device position becomes an address.
    # The key is optional in every environment until the Google Cloud account exists (#14);
    # without it POST /v1/geo/reverse answers 503. Seconds one call may take, and lookups per
    # customer per window.
    google_maps_api_key: SecretStr | None = None
    geocoding_timeout_seconds: float = Field(default=5.0, gt=0)
    geo_reverse_limit: int = Field(default=30, gt=0)
    geo_reverse_window_seconds: int = Field(default=600, gt=0)
    # Privacy-safe copies of request photos and videos (#173), made by the worker. Runs one
    # sanitize job gets, the delay before a retry, the longest one step of a file's copy may take
    # (its download, image transform, ffmpeg or ffprobe run, or upload), the most pixels an image
    # may decode to (more is a decompression bomb: the file fails), the re-encode quality of
    # JPEG and WebP copies, and the ffmpeg binary.
    media_sanitize_max_tries: int = Field(default=5, gt=0)
    media_sanitize_retry_seconds: int = Field(default=30, gt=0)
    media_sanitize_timeout_seconds: float = Field(default=120.0, gt=0)
    media_max_image_pixels: int = Field(default=50_000_000, gt=0)
    media_jpeg_quality: int = Field(default=85, ge=1, le=95)
    ffmpeg_path: str = Field(default="ffmpeg", min_length=1)
    ffprobe_path: str = Field(default="ffprobe", min_length=1)
    # The only video and audio codecs a safe copy may carry (CSV of ffmpeg codec names): a remux
    # copies the streams as they are, and an image codec (MJPEG, PNG) keeps its EXIF. A video
    # codec also needs a SEI filter in app/modules/media/sanitize.py (h264, hevc), #182.
    media_video_codecs: Annotated[list[str], NoDecode] = Field(default=["h264", "hevc"])
    media_audio_codecs: Annotated[list[str], NoDecode] = Field(default=["aac", "mp3", "opus"])
    # The longest one sanitize job may run (every media of one request), past which ARQ stops it
    # and never runs it again. So the job's work ends MEDIA_SANITIZE_SETTLE_SECONDS before, and a
    # file it has no time for goes on in its next try (see media_sanitize_min_job_seconds).
    media_sanitize_job_timeout_seconds: int = Field(default=1_800, gt=0)
    # The longest one database step of the job may take: its pending-row query, or one write.
    media_sanitize_overhead_seconds: float = Field(default=30.0, gt=0)
    # The end of each try, kept for after its work: asking ARQ for the next try or, on the last
    # one, failing what is left in one write. It also covers ARQ's own start of the job.
    media_sanitize_settle_seconds: float = Field(default=60.0, gt=0)
    # Safe copies left pending (#473): an outage of the storage or of ffmpeg that outlasted a
    # copy's tries leaves its row pending, as does a copy that was never queued. Every
    # MEDIA_SANITIZE_RESWEEP_MINUTES (a cron, minutes of the hour) the worker queues the copy
    # again for up to MEDIA_SANITIZE_RESWEEP_BATCH_SIZE rows of each kind (request media, job
    # photos, dispute photos) pending for longer than MEDIA_SANITIZE_RESWEEP_AFTER_MINUTES, in
    # at most MEDIA_SANITIZE_RESWEEP_TIMEOUT_SECONDS. A copy is idempotent per row, so one
    # queued while an earlier chain of tries still runs only repeats its work.
    media_sanitize_resweep_minutes: int = Field(default=30, ge=1, le=60)
    media_sanitize_resweep_after_minutes: int = Field(default=60, gt=0)
    media_sanitize_resweep_batch_size: int = Field(default=100, gt=0)
    media_sanitize_resweep_timeout_seconds: int = Field(default=120, gt=0)
    # Profile photos' safe copies (#655): the other party of a job is shown a profile photo only
    # as its safe copy. Every PROFILE_PHOTO_COPY_MINUTES (a cron, minutes of the hour) the
    # worker adds the copy of up to PROFILE_PHOTO_COPY_BATCH_SIZE photos that have none (the
    # backfill of existing photos, then each new one) and queues it, then deletes up to as many
    # copies of photos no longer shown, in at most PROFILE_PHOTO_COPY_TIMEOUT_SECONDS. An
    # invalid value is the default (_FALLBACK_INT_SETTINGS).
    profile_photo_copy_minutes: int = Field(default=5, ge=1, le=60)
    profile_photo_copy_batch_size: int = Field(default=100, gt=0)
    profile_photo_copy_timeout_seconds: int = Field(default=240, gt=0)
    # Characters of a request's description shown in a pro's opportunities list (#49).
    opportunity_excerpt_chars: int = Field(default=160, gt=0)
    # Pro profile (D6.1, #36): the most categories and service areas one pro may list.
    pro_max_categories: int = Field(default=5, gt=0)
    pro_max_service_areas: int = Field(default=50, gt=0)
    # Push notifications through Expo (D10.3, #54). The access token is optional everywhere:
    # Expo accepts unauthenticated sends unless the project turns on enhanced security.
    expo_access_token: SecretStr | None = None
    # Longest wait on Expo or Redis for one push operation.
    push_send_timeout_seconds: float = Field(default=5.0, gt=0)
    # How often the worker asks Expo for delivery receipts (a cron, in minutes of the hour).
    push_receipt_check_minutes: int = Field(default=15, ge=1, le=60)
    # How long a sent ticket waits for its receipt; Expo keeps receipts for about a day.
    push_ticket_ttl_seconds: int = Field(default=86_400, gt=0)
    # Delay before a failed send is retried, times the attempt number.
    push_retry_backoff_seconds: int = Field(default=30, gt=0)
    # Sends of one message to one device before a retryable error (a busy Expo, a rate limit)
    # counts as final; also the most runs ARQ gives one send_push job.
    push_max_attempts: int = Field(default=5, gt=0)
    push_max_devices_per_user: int = Field(default=10, gt=0)
    # Quote expiry (D9.4, #51): how often the worker expires quotes past their expires_at (a
    # cron, in minutes of the hour), and the longest one run may take. Two runs that overlap
    # are safe (each request is locked), so the timeout only bounds a stuck run.
    quote_expiry_sweep_minutes: int = Field(default=5, ge=1, le=60)
    quote_expiry_timeout_seconds: int = Field(default=240, gt=0)
    # Re-dispatch of stalled requests (#478): a request sent while no pro was eligible keeps
    # no dispatch row. Every REDISPATCH_SWEEP_MINUTES the worker queues the dispatch again for
    # up to REDISPATCH_BATCH_SIZE of the oldest such requests created within
    # REDISPATCH_MAX_AGE_DAYS (requests have no lifetime of their own yet); one run may take
    # REDISPATCH_SWEEP_TIMEOUT_SECONDS. An invalid value is the default (_FALLBACK_INT_SETTINGS).
    redispatch_sweep_minutes: int = Field(default=5, ge=1, le=60)
    redispatch_sweep_timeout_seconds: int = Field(default=240, gt=0)
    redispatch_max_age_days: int = Field(default=7, gt=0)
    redispatch_batch_size: int = Field(default=100, gt=0)
    # The sweep reads forward from where its last run stopped (#500 round 1); a request it
    # queued within this many minutes is passed over, so one no pro can take is retried about
    # once per window rather than every run.
    redispatch_retry_minutes: int = Field(default=60, gt=0)
    # Stripe webhooks (D7.3, #40): the endpoint's signing secret (whsec_...). Optional: without
    # it POST /v1/webhooks/stripe answers 503 and Stripe retries. How old a signature may be
    # (Stripe's default tolerance), the largest body read, and the worker's handling: the runs
    # of one event before it is failed, and the delay before a retry, times the attempt number.
    stripe_webhook_secret: SecretStr | None = None
    # The Connect endpoint's own signing secret (#280): Stripe signs its connected accounts'
    # events (account.updated) with it, at POST /v1/webhooks/stripe/connect. Optional like the
    # one above: without it that route answers 503 and Stripe retries.
    stripe_connect_webhook_secret: SecretStr | None = None
    stripe_webhook_tolerance_seconds: int = Field(default=300, gt=0)
    stripe_webhook_max_body_bytes: int = Field(default=524_288, gt=0)
    stripe_webhook_max_attempts: int = Field(default=5, gt=0)
    stripe_webhook_retry_backoff_seconds: int = Field(default=10, gt=0)
    # Waitlist (D8.4, #46): joins per client IP and per contact (email or phone, hashed), per
    # AUTH_RATE_LIMIT_WINDOW_SECONDS.
    waitlist_join_limit: int = Field(default=5, gt=0)
    # The app-launch interest list (#409): joins per visitor address and per email (hashed), per
    # INTEREST_WINDOW_SECONDS.
    interest_ip_limit: int = Field(default=10, gt=0)
    interest_email_limit: int = Field(default=3, gt=0)
    interest_window_seconds: int = Field(default=3_600, gt=0)
    # Web requests without an account (#86): creates per visitor address, per email and per
    # phone (both hashed), per WEB_REQUEST_WINDOW_SECONDS; then a daily cap per email and per
    # phone, per WEB_REQUEST_DAILY_WINDOW_SECONDS; and the body's size, refused unread past it.
    web_request_ip_limit: int = Field(default=10, gt=0)
    web_request_email_limit: int = Field(default=3, gt=0)
    web_request_phone_limit: int = Field(default=3, gt=0)
    web_request_window_seconds: int = Field(default=3_600, gt=0)
    web_request_daily_limit: int = Field(default=5, gt=0)
    web_request_daily_window_seconds: int = Field(default=86_400, gt=0)
    web_request_max_body_bytes: int = Field(default=65_536, gt=0)
    # Saved addresses (D8.2, #214): the most one customer may keep in their address book, and
    # how many writes (create, edit, delete together) one customer may make per window.
    saved_addresses_max_per_user: int = Field(default=4, gt=0)
    saved_address_write_limit: int = Field(default=30, gt=0)
    saved_address_write_window_seconds: int = Field(default=600, gt=0)
    # Pro payouts through Stripe Connect Express (D7.1, #39; ADR 0005). Required in staging and
    # production; without the key, the payout endpoints answer 503. Seconds one Stripe call may
    # take, and the SDK's retries of a call that failed on the network, a 409, 429 or 5xx (with
    # the same idempotency key); 0 fails at once, and the app's retry is safe.
    stripe_secret_key: SecretStr | None = None
    # The key the app's Payment Sheet initializes Stripe with (D11.1, #58): not a secret,
    # but one per environment, and pk_test_ until launch like the secret key. Only a pk_ key is
    # accepted: the value is returned to customers, so a secret or restricted key fails at load.
    # Optional, so a deploy never fails for it: without it, the payment endpoint answers 503
    # not_configured.
    stripe_publishable_key: str | None = None
    stripe_timeout_seconds: float = Field(default=10.0, gt=0)
    stripe_max_network_retries: int = Field(default=0, ge=0)
    # Saved cards (#253): how many setup intents, default changes and deletes together one
    # customer may make per window. Each one is a call to Stripe.
    payment_method_write_limit: int = Field(default=20, gt=0)
    payment_method_write_window_seconds: int = Field(default=600, gt=0)
    # Wallet lists one customer may read per window (#525): each one is two Stripe reads.
    payment_method_read_limit: int = Field(default=60, gt=0)
    payment_method_read_window_seconds: int = Field(default=600, gt=0)
    # The cards are read from Stripe 100 per page, at most this many pages: a customer with
    # more cards gets 503 payments_unavailable, never a partial list.
    payment_method_list_max_pages: int = Field(default=5, gt=0)
    # Default changes and deletes of one customer's wallet run one at a time (a lock per
    # customer, held across the change's Stripe calls). The longest one change may take once
    # the caller is authenticated: its wait for a database connection for the lock, its wait
    # for another one's lock and its own Stripe calls together. Past it, 503
    # payments_unavailable, and the lock is released. Keep it below the app's request timeout.
    payment_method_change_timeout_seconds: float = Field(default=10.0, gt=0)
    # A profile with no stored account whose first create was attempted at least this many
    # seconds ago looks its account up in Stripe instead of creating again: Stripe may forget an
    # idempotency key once it is 24 hours old, so the value stays below that. The lookup lists
    # the platform's accounts, 100 per page, at most this many pages.
    stripe_account_reconcile_after_seconds: int = Field(
        default=72_000, gt=0, lt=STRIPE_IDEMPOTENCY_KEY_RETENTION_SECONDS
    )
    stripe_account_list_max_pages: int = Field(default=10, gt=0)
    # The same bound for a payment (D11.1, #58): with no stored PaymentIntent and a create
    # attempted at least this many seconds ago, the retry searches Stripe for the intent instead
    # of creating again. Below Stripe's 24-hour key retention, like the account's.
    stripe_payment_intent_reconcile_after_seconds: int = Field(
        default=72_000, gt=0, lt=STRIPE_IDEMPOTENCY_KEY_RETENTION_SECONDS
    )
    # Payment sheets one customer may open per window (#525): each one reads the
    # PaymentIntent and creates a CustomerSession at Stripe.
    payment_sheet_limit: int = Field(default=20, gt=0)
    payment_sheet_window_seconds: int = Field(default=600, gt=0)
    # Unpaid payments (#297): a payment still unpaid (requires_payment or failed) this many
    # seconds after its creation is canceled, so its quote and request reopen and another quote
    # can be accepted. The default (2 h) is provisional, tied to the request expiry and dispatch
    # windows still open in #51 part 2. How often the worker sweeps (a cron, in minutes of the
    # hour) and the longest one run may take; two runs that overlap are safe (each payment is
    # locked and checked again), so the timeout only bounds a stuck run.
    payment_unpaid_cancel_after_seconds: int = Field(default=7_200, gt=0)
    payment_unpaid_sweep_minutes: int = Field(default=10, ge=1, le=60)
    payment_unpaid_sweep_timeout_seconds: int = Field(default=540, gt=0)
    # Tips at confirmation (#273; Foreman decisions 2026-11-19, Cesar may change them): the
    # percents offered, of the job's price before tax; a custom amount's bounds in integer
    # cents (at least TIP_MIN_CENTS, at most TIP_MAX_PERCENT of the price and never above
    # TIP_MAX_CENTS); and how many hours after the confirmation a tip may still be added. A
    # tip left unpaid is canceled by the unpaid sweep above, on its window and cadence.
    tip_preset_percents: Annotated[list[int], NoDecode] = Field(default=[5, 10, 15])
    tip_min_cents: int = Field(default=100, gt=0)
    tip_max_percent: int = Field(default=100, gt=0, le=1000)
    tip_max_cents: int = Field(default=50_000, gt=0)
    tip_window_hours: int = Field(default=168, gt=0)
    # Receipts (#62; Foreman decision Q-R1, the values are Cesar's): who issues the receipt.
    # The legal name and the support email go on the in-app receipt and the footer of every
    # email (app.email_layout, #92), the mailing address in that footer only. Unset, none is
    # shown: never a value made up here. How many times the worker tries one receipt email
    # (Resend unavailable, the card not read yet) and how many seconds it waits between two.
    receipt_legal_name: str | None = Field(default=None, min_length=1, max_length=200)
    receipt_support_email: str | None = Field(default=None, min_length=3, max_length=254)
    receipt_mailing_address: str | None = Field(default=None, min_length=1, max_length=300)
    receipt_email_max_attempts: int = Field(default=5, gt=0, le=20)
    receipt_email_retry_seconds: int = Field(default=60, gt=0)
    # Tip choices one customer may send per window, replays included (#510 round 1): each
    # may cancel, create or read a PaymentIntent and mints a CustomerSession.
    tip_choice_limit: int = Field(default=20, gt=0)
    tip_choice_window_seconds: int = Field(default=600, gt=0)
    # Transfers to the pros (D13.3, #68): once a job is confirmed its pro's payout is
    # transferred to their Stripe account, by a worker task queued at the confirmation and by a
    # sweep for whatever is left. How often the worker sweeps (a cron, in minutes of the hour),
    # the longest one run may take and the most jobs one run tries; two runs that overlap are
    # safe (each job is locked and checked again, and Stripe gets one key per job), so the
    # timeout only bounds a stuck run, and what a run leaves the next one takes.
    transfer_release_sweep_minutes: int = Field(default=5, ge=1, le=60)
    transfer_release_sweep_timeout_seconds: int = Field(default=270, gt=0)
    transfer_release_batch_size: int = Field(default=50, gt=0)
    # An attempt stamped on a transfer with no outcome recorded is taken to be under way for
    # this many minutes: nothing else calls Stripe for that job meanwhile. Past them it is
    # lost (a worker that died, an answer that never arrived): the next attempt looks the
    # transfer up in Stripe before it creates anything. The sweep also waits this long between
    # two tries of a job that failed. It must outlast the Stripe calls of one attempt (checked
    # below).
    transfer_stuck_pending_minutes: int = Field(default=15, gt=0)
    # A dispute's refund (#76): an attempt stamped with no outcome recorded is taken to be under
    # way for this many minutes, and another resolve of the dispute meanwhile is a 409. Past
    # them it is lost (a request cut off, an answer that never arrived): the next attempt looks
    # the refund up in Stripe before it creates anything. It must outlast the Stripe calls of
    # one attempt (checked below).
    refund_stuck_pending_minutes: int = Field(default=15, gt=0)
    # Staff may abandon a dispute's refund Stripe refused for good (#434,
    # scripts/resolve_dispute_refund.py). Off by default: turn it on only once the deploy that
    # reads abandoned refunds has finished on the api AND the worker, so no previous release,
    # which cannot read them, is still serving (#450 round 1).
    refund_abandon_enabled: bool = False
    # Cancellation (#69; Cesar, 2026-10-29): a customer who cancels once the pro is on the way
    # pays this share of the job price, in basis points (1500 = 15%), which the platform keeps;
    # the rest of their payment is refunded. Before "On my way" a cancel is free. Frozen on each
    # cancellation (job_cancellations.fee_bps).
    cancellation_fee_bps: int = Field(default=1500, ge=0, le=10_000)
    # A cancelled job's refund is made by the worker: a task queued at the cancel, and a sweep
    # for whatever is left (a lost answer, Stripe unavailable, a task never queued). How often
    # the sweep runs (a cron, in minutes of the hour), the longest one run may take and the most
    # refunds one run tries. Overlapping runs are safe: each refund row is locked and checked
    # again, and Stripe gets one key per job. A failed attempt waits
    # REFUND_STUCK_PENDING_MINUTES before the sweep tries it again.
    cancel_refund_sweep_minutes: int = Field(default=5, ge=1, le=60)
    cancel_refund_sweep_timeout_seconds: int = Field(default=270, gt=0)
    cancel_refund_batch_size: int = Field(default=50, gt=0)
    # The versions of the legal documents in force (#97): an id each (letters, digits, ".", "-"
    # and "_"), never the text, which the apps show. They are the constants above, changed in
    # code with the web document; an environment variable overrides one only in an emergency.
    # A new version makes every account it applies to accept it again: terms and privacy for
    # customers and pros, the pro agreement for pros. None (tests only) requires nothing.
    terms_version: str | None = Field(default=TERMS_VERSION_IN_FORCE, pattern=TERMS_VERSION_PATTERN)
    privacy_version: str | None = Field(
        default=PRIVACY_VERSION_IN_FORCE, pattern=TERMS_VERSION_PATTERN
    )
    pro_agreement_version: str | None = Field(
        default=PRO_AGREEMENT_VERSION_IN_FORCE, pattern=TERMS_VERSION_PATTERN
    )
    # Staff invites (#721): the panel's invite page the emailed link opens, such as
    # https://<web domain>/admin/invite (the link adds #token=...); unset, no invite can be made
    # (503 invites_unavailable). https in staging and production. How long a link works, and the
    # most invites made for one agent per 24 hours (the first counts).
    panel_invite_url: str | None = None
    staff_invite_ttl_seconds: int = Field(default=259_200, gt=0)
    staff_invite_daily_limit: int = Field(default=5, gt=0)
    # An account deletion (#97) commits at once; the worker then detaches the saved cards in
    # Stripe and deletes the account's files from storage: a task queued after the commit, and
    # a sweep for whatever is left (Stripe or the storage unavailable, a task never queued). How
    # often the sweep runs (a cron, in minutes of the hour), the longest one run may take, the
    # most deletions one run tries, and how long a tried one waits before the sweep tries it
    # again.
    account_deletion_sweep_minutes: int = Field(default=10, ge=1, le=60)
    account_deletion_sweep_timeout_seconds: int = Field(default=540, gt=0)
    account_deletion_batch_size: int = Field(default=50, gt=0)
    account_deletion_retry_after_minutes: int = Field(default=10, gt=0)
    # When the worker erases a deleted account once more: past the longest a request the
    # account sent before the deletion may still run (it may write after the deletion's commit).
    account_deletion_settle_seconds: int = Field(default=900, ge=0)
    # How many cancel previews, and how many cancels (a retry with the same Idempotency-Key
    # counts too), one customer may ask for per window (#489 round 1).
    cancel_preview_limit: int = Field(default=60, gt=0)
    cancel_preview_window_seconds: int = Field(default=60, gt=0)
    cancel_write_limit: int = Field(default=20, gt=0)
    cancel_write_window_seconds: int = Field(default=600, gt=0)
    # Job execution (D12.2, #63): wrong arrival codes a pro may enter at check-in before the
    # code locks and the BDC is alerted (Cesar, 2026-10-29: 5).
    arrival_code_max_attempts: int = Field(default=5, gt=0)
    # Job photos (#298): the most a job holds of each kind (before, after).
    job_photo_max_per_kind: int = Field(default=10, gt=0)
    # The oldest job_photo upload a job accepts, by the time its key was issued (#298). At most
    # half of ORPHAN_UPLOAD_MIN_AGE_HOURS (checked below; the api and the worker must share both
    # values): the sweep only deletes older uploads, so a key attach accepted was referenced
    # long before the sweep can pick it (orphans.py). A new request's media follow the same
    # rule (#529; the Foreman 2026-11-24, the Vault's N2), as dispute photos do.
    job_photo_attach_max_age_minutes: int = Field(default=720, gt=0)
    # Job confirmation (#66, #67; Cesar 2026-10-29, epic #272): once the pro marks the job done,
    # the customer has this many hours to confirm it (or report a problem); a job still completed
    # after them is confirmed by the system. How often the worker sweeps (a cron, in minutes of
    # the hour) and the longest one run may take; two runs that overlap are safe (each job is
    # locked and checked again), so the timeout only bounds a stuck run.
    job_auto_confirm_after_hours: int = Field(default=48, gt=0)
    job_auto_confirm_sweep_minutes: int = Field(default=15, ge=1, le=60)
    job_auto_confirm_sweep_timeout_seconds: int = Field(default=840, gt=0)
    # Disputes (#75; Foreman 2026-11-17, Cesar may change it): how many hours after the pro marks
    # the job done the customer may report a problem. Unset: the confirmation window above. At
    # most that window (checked below): past it the job is confirmed, and a confirmed job goes to
    # support (Talk to Jack), not to a dispute.
    dispute_window_hours: int | None = Field(default=None, gt=0)
    # The most photos one report holds. They are dispute_photo uploads attached by the same
    # rule as job photos: issued at most JOB_PHOTO_ATTACH_MAX_AGE_MINUTES before.
    dispute_photo_max_count: int = Field(default=10, gt=0)
    # The pro's live position while on the way (#350; Cesar 2026-11-10): only the latest one
    # of a job is kept, in Redis only, for this many seconds after its write (it is deleted
    # sooner, when the pro checks in or the job leaves on_the_way).
    pro_location_ttl_seconds: int = Field(default=120, gt=0)
    # A position arriving sooner than this after the job's stored one is answered and dropped
    # (0 keeps every one); past the per-pro limit per window, positions get a 429.
    pro_location_min_interval_seconds: float = Field(default=3.0, ge=0)
    pro_location_rate_limit: int = Field(default=60, gt=0)
    pro_location_rate_window_seconds: int = Field(default=60, gt=0)
    # How far the device's time of a position may be ahead of, or behind, the server's.
    pro_location_max_future_seconds: int = Field(default=300, ge=0)
    pro_location_max_age_seconds: int = Field(default=600, gt=0)
    # Longest wait on Redis for one position operation: past it the pro's position is refused
    # (503), the customer reads none, and a check-in or status change goes on without the
    # delete (the position expires on its own). A position is written under the job's row
    # lock, so this also bounds how long one can hold a check-in off.
    pro_location_timeout_seconds: float = Field(default=0.5, gt=0)
    # The Redis the positions live in (#350, Vault round 1): one of their own that keeps
    # nothing but its live keys (no RDB snapshot, no AOF, no slow log), so a position is gone
    # once it is deleted or expires. Required in staging and production: without it the API
    # starts and the position routes answer 503. Development and test use REDIS_URL's.
    location_redis_url: str | None = None
    # The API asks that Redis what it keeps (CONFIG GET) before a position goes in or out,
    # and again once the answer is this many seconds old. In staging and production a Redis
    # that keeps positions, or will not say, is refused (503); elsewhere it is only logged.
    location_redis_recheck_seconds: float = Field(default=60.0, gt=0)
    # For a managed Redis that refuses CONFIG GET: true takes the deployer's word that it
    # keeps nothing. It never overrides an answer: a Redis that says it keeps is refused.
    location_redis_assume_ephemeral: bool = False
    # The route from the pro to the job's address (#351, live map part 2; Cesar 2026-11-10),
    # asked of Mapbox. The token is a secret, and optional in every environment: without it
    # the API starts and GET /v1/jobs/{job_id}/route answers 503. Seconds one call to Mapbox
    # may take (a route is one call, or two when the address has no coordinates yet).
    mapbox_access_token: SecretStr | None = None
    mapbox_timeout_seconds: float = Field(default=5.0, gt=0)
    # A job's computed route is kept this long, in the positions' Redis only, and reused
    # until the pro is farther than ROUTE_REFRESH_DISTANCE_M from where it started (0: any
    # move asks Mapbox again). The answer carries at most ROUTE_MAX_POINTS points of the
    # line and the first ROUTE_MAX_STEPS streets. After Mapbox failed for a job it is not
    # asked again for that job for ROUTE_RETRY_SECONDS (the route answers 503 meanwhile).
    route_cache_seconds: int = Field(default=30, gt=0)
    route_retry_seconds: int = Field(default=10, gt=0)
    route_refresh_distance_m: float = Field(default=100.0, ge=0)
    route_max_points: int = Field(default=500, ge=2)
    route_max_steps: int = Field(default=30, gt=0)
    # The live job view (#596): an ETA from a pro's position older than this is not shown.
    live_position_max_age_seconds: int = Field(default=120, gt=0)
    # The live updates (#596 PR 2b): an ETA change in whole minutes goes out at most this often
    # (a stage change at once); what was last sent is kept this long per job.
    live_update_interval_seconds: int = Field(default=60, gt=0)
    live_update_state_ttl_seconds: int = Field(default=86_400, gt=0)
    # How long one run of the live updates' cron may take (it runs every minute).
    live_update_sweep_timeout_seconds: int = Field(default=50, gt=0)
    # Near the customer (#597, Cesar 2026-12-06): while the road left is at most this many
    # metres, each position the pro sends may bring an update, at most one per job every
    # LIVE_UPDATE_NEAR_INTERVAL_SECONDS, moved or not.
    live_update_near_meters: int = Field(default=2000, gt=0)
    live_update_near_interval_seconds: int = Field(default=15, gt=0)
    # APNs for the Live Activities (#597), on the worker: the key's id, the team's id, the
    # production build's bundle id (the other builds add their suffix,
    # integrations/live_updates.py) and the .p8 key's contents. Until all four are set no
    # Live Activity update is sent (logged). True sends to APNs's sandbox: only for builds
    # signed for development (installed from Xcode).
    apns_key_id: str | None = None
    apns_team_id: str | None = None
    apns_bundle_id: str | None = None
    apns_private_key: SecretStr | None = None
    apns_use_sandbox: bool = False
    # Geocode on save (#384): true gives a request's address its point once, when the request
    # is made, with Mapbox's PERMANENT geocoding (the only kind that may be stored), so its
    # route asks for no geocoding. Mapbox bills that kind apart and refuses it to an account
    # without a payment method: leave it false until billing is set up (docs/railway.md).
    # False, or a geocode that kept nothing: the route places the address by itself each
    # time, as before. The worker makes the call (one per address, MAPBOX_TIMEOUT_SECONDS at
    # the most), so it needs MAPBOX_ACCESS_TOKEN too; the save only waits for the queue.
    geocode_on_save: bool = False
    # scripts/backfill_address_geocodes.py: addresses read per step, and the most it asks
    # Mapbox about per minute.
    geocode_backfill_batch_size: int = Field(default=100, gt=0, le=1000)
    geocode_backfill_per_minute: int = Field(default=300, gt=0)
    # One billed call per address per window (addresses/geocode_claim.py): the worker and the
    # backfill mark an address in the queue's Redis before they ask Mapbox about it, and
    # nobody asks again until the mark ends with this window. Far longer than an address's
    # claim (MAPBOX_TIMEOUT_SECONDS and a few seconds), so a holder paused past its claim, or
    # a COMMIT that lands late, is never billed twice; a backfill run within it skips the
    # address. A window not longer than the claim stops each geocode before any call.
    geocode_attempt_window_seconds: int = Field(default=1800, ge=60)
    # Job chat (D14.1, #71): messages one user may send in one job's chat per window.
    chat_message_rate_limit: int = Field(default=20, gt=0)
    chat_message_rate_window_seconds: int = Field(default=60, gt=0)
    # The new-message push (#73 part 1): a participant who listed the thread or moved their read
    # marker within CHAT_PRESENCE_SECONDS has the chat open and gets no push (the app polls every
    # EXPO_PUBLIC_CHAT_POLL_SECONDS while the chat is on screen); one away gets at most one push
    # per job per CHAT_PUSH_COOLDOWN_SECONDS.
    chat_presence_seconds: int = Field(default=15, gt=0)
    chat_push_cooldown_seconds: int = Field(default=60, gt=0)
    # Support tickets ("Talk to Jack", #274): tickets one user may write per window.
    support_ticket_create_limit: int = Field(default=5, gt=0)
    support_ticket_create_window_seconds: int = Field(default=3_600, gt=0)
    # How long a ticket create's Idempotency-Key answers its retries with the ticket (#380).
    support_ticket_idempotency_window_seconds: int = Field(default=86_400, gt=0)
    # Live support chat (#733): chats one pro may start per window; a refused create (an
    # invalid subject, a 409 while one is active) counts.
    support_chat_create_limit: int = Field(default=5, gt=0)
    support_chat_create_window_seconds: int = Field(default=3_600, gt=0)
    # Live support chat (#734): messages one user may send in one chat per window.
    support_chat_message_rate_limit: int = Field(default=20, gt=0)
    support_chat_message_rate_window_seconds: int = Field(default=60, gt=0)
    # Live support chat (#736): messages one staff member may send in one chat per window.
    support_chat_staff_message_rate_limit: int = Field(default=30, gt=0)
    support_chat_staff_message_rate_window_seconds: int = Field(default=60, gt=0)
    # Live support chat (#737): the BDC's mailbox told of each new chat request, one email per
    # chat, in BDC_ALERT_LOCALE. Unset (or empty): no email goes, an info log names the chat.
    # Exactly one plain ASCII address, as SUPPORT_REPLY_TO: anything else stops startup.
    bdc_alert_email: str | None = Field(default=None, min_length=3, max_length=254)
    bdc_alert_locale: EmailLocale = "en"
    # The public support form (#643): tickets per visitor address, and per email, per window.
    # Both fail closed (#714): when Redis cannot count, the form answers 503 and stores nothing.
    support_public_ticket_limit: int = Field(default=5, gt=0)
    support_public_ticket_window_seconds: int = Field(default=3_600, gt=0)
    # Confirmation emails the public form sends per hour and per day across all visitors (#714,
    # #753), so a flood cannot spend the email account the password reset codes share (the free
    # Resend plan allows 100 a day and 3,000 a month for both). Past either the ticket is still
    # stored and no confirmation is sent. Raise both when the plan is upgraded. The daily budget
    # of the free plan: 20 replies + 15 confirmations, ~65 left for the password reset codes and
    # the BDC alert (#737).
    support_public_confirmation_hourly_cap: int = Field(default=5, gt=0)
    support_public_confirmation_daily_cap: int = Field(default=15, gt=0)
    # Staff replies to a ticket by email (#775): the support mailbox a person's answer reaches
    # (the email's Reply-To), the most replies one ticket takes, and the most one staff member
    # sends per rolling day. Each reply is a real email on the free Resend plan's account.
    support_reply_to: str = Field(default="support@johngotit.com", min_length=3, max_length=254)
    support_reply_max_per_ticket: int = Field(default=20, gt=0)
    # The most reply EMAILS one staff member sends per rolling day: a first send and every resend
    # each count one (#829), counted from the audit log. Startup refuses a limit above the cap on
    # all staff together (`support_reply_daily_cap`, 20). Under it, one member (or a stolen staff
    # session) can use at most their own limit of the day's cap, so the others keep the rest;
    # several members together can still reach the cap. Raise both with the paid Resend plan.
    support_reply_daily_limit_per_staff: int = Field(default=5, gt=0)
    # The most provider attempts ONE reply gets, the first send included (#829): a resend after a
    # certain refusal, or a confirmed one after an unknown outcome, is one more. Past it the answer
    # is a 409 `reply_attempt_limit`: write a new reply instead.
    support_reply_max_attempts: int = Field(default=3, gt=0)
    # The most reply EMAILS, ALL staff together, per rolling day (#818): a first send and every new
    # attempt (a resend, a confirmed resend) each count one; past it the answer is a 429
    # `support_reply_daily_cap` and no email goes. The free Resend plan sends 100 a day in all,
    # which the password reset codes and the public form's confirmations share; this cap is what
    # keeps replies below it. Keep it well under the plan's daily quota less the confirmations'
    # cap, and above one staff member's limit above; raise it with the plan.
    support_reply_daily_cap: int = Field(default=20, gt=0)
    # An email whose outcome is not known is NEVER sent again by the api: its reply stays
    # `sending`, and once it has been so for this many seconds it counts as `unconfirmed`: the
    # only way to send it again is a staff member's explicit confirmation (a new attempt, a new
    # provider key). The api's coarse clock: it never authorizes a dispatch, only ends the wait.
    support_reply_sending_timeout_seconds: int = Field(default=300, gt=0)
    # A dispatch must START within this many seconds of the request that claimed it, measured with
    # the process's monotonic clock from before the claim's first statement to the line before the
    # provider call; later, nothing is sent (the reply then becomes `unconfirmed` by itself). With
    # the send's own cap (4 x RESEND_TIMEOUT_SECONDS) it bounds the life of a dispatch, so a
    # `sending` older than the timeout above has none in flight: see the check below.
    support_reply_dispatch_start_limit_seconds: int = Field(default=30, gt=0)
    # Safety time kept between the longest life of a dispatch and the moment a `sending` reply may
    # count as `unconfirmed`.
    support_reply_dispatch_margin_seconds: int = Field(default=60, gt=0)
    # A person's email answer to a staff reply, shown in the ticket's thread (#878). OFF by
    # default: nothing below is read, the webhook answers 404 and a reply's Reply-To stays
    # SUPPORT_REPLY_TO. On, each reply's Reply-To carries the ticket's token
    # (`<local>+<token>@<domain>` of SUPPORT_REPLY_TO), the provider's `email.received` webhook
    # (POST /v1/webhooks/resend/inbound) is verified with the webhook's signing secret
    # (`whsec_...`, from the webhook's page in Resend) and the mail's text is read with an API
    # key that may read received email (Resend: a "Full access" key; a sending-only key is
    # refused). The secret, the key and SUPPORT_REPLY_TO's room for the token are checked at
    # startup only while this is on.
    support_inbound_enabled: bool = False
    support_inbound_webhook_secret: SecretStr | None = None
    support_inbound_api_key: SecretStr | None = None
    # Further addresses of ours (#986), a CSV: a mail that claims to come from one is never
    # stored as a person's answer, and a mail of one that an answer quotes is ours, as with the
    # addresses of SUPPORT_REPLY_TO and EMAIL_FROM, which need no entry. For the public support
    # mailbox once SUPPORT_REPLY_TO is an address of the domain that receives (the Resend
    # account's own at resend.app, or a subdomain of ours). Each entry exactly one plain ASCII
    # address, as SUPPORT_REPLY_TO, and SUPPORT_OWN_ADDRESSES_MAX of them at most: anything
    # else stops startup, the switch on or off. Empty (the default): none.
    support_own_addresses: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # How far the signed timestamp of a delivery may be from now, either way, in seconds.
    support_inbound_webhook_tolerance_seconds: int = Field(default=300, gt=0)
    # The webhook's body carries a mail's metadata only (no text, no attachment).
    support_inbound_webhook_max_body_bytes: int = Field(default=131_072, gt=0)
    # Deliveries per caller address per window, before the signature is looked at.
    support_inbound_webhook_rate_limit: int = Field(default=120, gt=0)
    support_inbound_webhook_rate_window_seconds: int = Field(default=60, gt=0)
    # Reading one mail's content from the provider: the whole exchange's deadline, and the most
    # bytes read (a larger mail is not stored: it is in the support mailbox, for 30 days).
    support_inbound_fetch_timeout_seconds: float = Field(default=8.0, gt=0)
    support_inbound_content_max_bytes: int = Field(default=2_097_152, gt=0)
    # The most answers STORED per ticket per rolling day, and for all tickets per rolling hour:
    # exact, counted from the audit log. Past either the mail is acknowledged and not stored.
    support_inbound_max_per_ticket_per_day: int = Field(default=20, gt=0)
    support_inbound_hourly_cap: int = Field(default=60, gt=0)
    # The most mails whose content is READ from the provider, per ticket per rolling day (one that
    # is delivered again counts once), and the most reads for all per hour (a fixed window): an
    # automatic reply or an empty mail is only known once read and is never stored, so the caps
    # above never see it, and every read spends the provider's rate limit, which sending shares.
    # Never below the caps above (checked at startup).
    support_inbound_fetch_max_per_ticket_per_day: int = Field(default=40, gt=0)
    support_inbound_fetch_hourly_cap: int = Field(default=120, gt=0)
    # Operations queue (#81). Minutes the BDC has to make the first contact with a new request:
    # past it, an uncontacted request counts as urgent.
    ops_first_contact_sla_minutes: int = Field(default=5, gt=0)
    # Minutes a pending quote may wait for its customer before the request counts as waiting
    # on the customer instead of quote ready.
    ops_quote_waiting_minutes: int = Field(default=1_440, gt=0)
    # The BDC's actions on a request (#82): how far ahead a follow-up may be due, and the
    # actions one staff member may take per window.
    ops_followup_max_days: int = Field(default=30, gt=0)
    ops_action_limit: int = Field(default=60, gt=0)
    ops_action_window_seconds: int = Field(default=60, gt=0)
    # The most pros a request's eligible list names for a manual assignment (#82).
    ops_eligible_pros_limit: int = Field(default=50, gt=0)
    # Hours a request whose pro cancelled its job stays under problems in the queue (#69).
    ops_pro_cancel_attention_hours: int = Field(default=72, gt=0)
    # The IANA time zone "scheduled today" is read in, as Postgres names it.
    business_time_zone: str = Field(
        default="America/New_York", pattern=r"^[A-Za-z_]+(/[A-Za-z0-9_+-]+)*$"
    )
    # The panel's home board (#777): how long an item may wait before its card marks it
    # urgent: a request nobody claimed (minutes), an open dispute, a support ticket not
    # closed and a pro waiting for the team's decision (hours). The response carries them.
    # At most 30 days each (43,200 minutes, 720 hours): the API does not start with more. A
    # value past what a time span holds would otherwise start and fail every read of the home.
    home_queue_target_minutes: int = Field(default=15, gt=0, le=HOME_TARGET_MAX_MINUTES)
    home_dispute_target_hours: int = Field(default=24, gt=0, le=HOME_TARGET_MAX_HOURS)
    home_ticket_target_hours: int = Field(default=24, gt=0, le=HOME_TARGET_MAX_HOURS)
    home_pro_pending_target_hours: int = Field(default=48, gt=0, le=HOME_TARGET_MAX_HOURS)
    # A pro's earnings (#70): reads one pro may make per window.
    earnings_read_limit: int = Field(default=60, gt=0)
    earnings_read_window_seconds: int = Field(default=60, gt=0)
    # Staff metrics (#84, D16.5): the range GET /v1/admin/metrics reads when none is given (the
    # days ending today in BUSINESS_TIME_ZONE), the longest it accepts, and reads one staff
    # member may make per window (the costliest staff read: aggregates over every request
    # and job of the range).
    metrics_default_range_days: int = Field(default=30, gt=0)
    metrics_max_range_days: int = Field(default=366, gt=0)
    metrics_read_limit: int = Field(default=30, gt=0)
    metrics_read_window_seconds: int = Field(default=60, gt=0)
    # Reviews (#77): reviews one user may write per window, over all their jobs.
    review_create_limit: int = Field(default=20, gt=0)
    review_create_window_seconds: int = Field(default=3_600, gt=0)
    # Days after a job's confirmation at which a review of it counts for its target even if
    # the target wrote none (the publication rule; Cesar may adjust the window).
    review_publish_after_days: int = Field(default=14, gt=0)
    # Reads of pros' public profiles and reviews per user per window (#78).
    pro_public_read_limit: int = Field(default=120, gt=0)
    pro_public_read_window_seconds: int = Field(default=60, gt=0)
    # The original of a redacted chat message (#72, Cesar 2026-11-07): kept encrypted for staff
    # only (app.crypto), deleted after CHAT_ORIGINAL_RETENTION_DAYS. CHAT_ORIGINAL_KEYS is a JSON
    # object {key_id: base64 32-byte key}; CHAT_ORIGINAL_ACTIVE_KEY_ID names the key new originals
    # use. Unset: no original is stored (never plaintext), and staging and production log
    # chat_original_key_missing at startup.
    chat_original_keys: SecretStr | None = None
    chat_original_active_key_id: str | None = None
    chat_original_retention_days: int = Field(default=90, gt=0)
    # The worker's purge of expired originals: how often, how many rows per transaction, and the
    # longest one run may take.
    chat_original_purge_minutes: int = Field(default=60, ge=1, le=60)
    chat_original_purge_batch: int = Field(default=500, gt=0)
    chat_original_purge_timeout_seconds: int = Field(default=600, gt=0)
    # Repeat offenders (#72, Cesar 2026-11-07): a sender with CHAT_OFFENDER_THRESHOLD redacted
    # messages, across all jobs, within CHAT_OFFENDER_WINDOW_DAYS is flagged for the BDC.
    chat_offender_threshold: int = Field(default=3, gt=0)
    chat_offender_window_days: int = Field(default=7, gt=0)
    # The API's public base URL, such as https://api.example.com: Stripe sends the pro's browser
    # back to its onboarding pages there. Required with Stripe in staging and production (https).
    public_api_url: str | None = None
    # Where those pages send the browser on: the app's link, plus ?result=return or refresh.
    payouts_onboarding_app_url: str = "jackfixit://payouts"
    # Onboarding links one pro may ask for per window.
    payouts_onboarding_link_limit: int = Field(default=10, gt=0)
    payouts_onboarding_link_window_seconds: int = Field(default=600, gt=0)
    # Status reads one pro may make per window (#524): each one is a Stripe read.
    payouts_status_limit: int = Field(default=30, gt=0)
    payouts_status_window_seconds: int = Field(default=600, gt=0)

    @model_validator(mode="after")
    def _app_env_is_set_on_railway(self) -> Self:
        """A Railway deployment must NAME a deployed environment (#812, #824). An absent APP_ENV
        is `development`, and an explicit `development` or `test` is the same: both skip every
        "required in staging and production" check (the JWT secret, storage, Twilio, email,
        Stripe, the rate-limit, web and refresh keys, the chat key, the location Redis...) and run
        the webhooks in non-live mode. So on Railway APP_ENV must be set, and must be `staging`
        or `production`, unless ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY is true (a scratch
        environment, on purpose). A misspelled value is already an error (the field is a
        Literal). Runs for every process that builds Settings: the api, the worker, alembic and
        the scripts. A machine with none of Railway's variables (a developer's, CI) keeps the
        `development` default. First of the validators, so this is the error shown."""
        if not running_on_railway():
            return self
        if "app_env" not in self.model_fields_set:
            raise ValueError(
                "APP_ENV must be set on a Railway deployment (staging or production): "
                "without it the process runs as development and skips the checks they require"
            )
        if self.app_env in _NON_PRODUCTION_ENVS and not self.allow_non_production_env_on_railway:
            raise ValueError(
                "APP_ENV must be staging or production on a Railway deployment: development "
                "and test skip the checks they require. Set ALLOW_NON_PRODUCTION_ENV_ON_RAILWAY="
                "true only for a scratch environment"
            )
        return self

    @model_validator(mode="after")
    def _a_sending_reply_outlives_its_dispatch(self) -> Self:
        """The invariant that makes a `sending` reply older than the timeout safe to resend: no
        dispatch of it can still be in flight. A dispatch starts within the start limit and the
        provider call is capped at the send budget, so
        timeout > start limit + send budget + margin is checked here, at startup (#797)."""
        longest_dispatch = (
            self.support_reply_dispatch_start_limit_seconds
            + RESEND_HTTP_PHASES * self.resend_timeout_seconds
            + self.support_reply_dispatch_margin_seconds
        )
        if self.support_reply_sending_timeout_seconds <= longest_dispatch:
            raise ValueError(
                "SUPPORT_REPLY_SENDING_TIMEOUT_SECONDS must be more than "
                "SUPPORT_REPLY_DISPATCH_START_LIMIT_SECONDS + 4 x RESEND_TIMEOUT_SECONDS + "
                f"SUPPORT_REPLY_DISPATCH_MARGIN_SECONDS ({longest_dispatch:g} seconds)"
            )
        return self

    @field_validator("client_ip_header", mode="before")
    @classmethod
    def _client_ip_header_name(cls, value: object) -> object:
        if not isinstance(value, str) or not value.strip():
            return None
        name = value.strip().lower()
        if name == _UVICORN_CLIENT_HEADER:
            raise ValueError("leave CLIENT_IP_HEADER unset to read X-Forwarded-For")
        if name.startswith(_FORBIDDEN_CLIENT_HEADER_PREFIX) or not re.fullmatch(
            r"[a-z0-9-]+", name
        ):
            raise ValueError("CLIENT_IP_HEADER must be one plain header name (not an x-jfi-* one)")
        return name

    @model_validator(mode="after")
    def _client_ip_header_needs_a_proxy_list(self) -> Self:
        """With CLIENT_IP_HEADER, FORWARDED_ALLOW_IPS names the one thing that may set it. A list
        that trusts everyone (`*`, a /0, or networks that together cover a whole family, #817,
        #822) lets any direct caller name its own address:
        never limited, and able to fill a victim's bucket. Refused where it is public (#762):
        in staging and production, AND on any Railway deployment whatever APP_ENV says (an absent
        APP_ENV is `development`; a value outside the known set is already a startup error, since
        the field is a Literal). Local use stays allowed: no Railway variables, development/test."""
        if self.client_ip_header is None:
            return self
        public = self.app_env in ("staging", "production") or running_on_railway()
        if public and _trusts_every_peer(self.forwarded_allow_ips):
            raise ValueError(
                "FORWARDED_ALLOW_IPS must list the proxy's addresses, not every address, "
                "when CLIENT_IP_HEADER is set and the deployment is staging, production or "
                f"on Railway (APP_ENV is {self.app_env})"
            )
        return self

    @model_validator(mode="after")
    def _inbound_email_is_complete_when_on(self) -> Self:
        """With SUPPORT_INBOUND_ENABLED (#878): the webhook's signing secret is a `whsec_` one,
        the key that reads the content is set, SUPPORT_REPLY_TO's local part leaves room for the
        token within an address's 64 characters, and a read budget is not below the cap it
        guards. Off, none of it is looked at. Names the settings, never a value."""
        if not self.support_inbound_enabled:
            return self
        secret = self.support_inbound_webhook_secret
        try:
            signing_key("" if secret is None else secret.get_secret_value())
        except ValueError:
            raise ValueError(
                "SUPPORT_INBOUND_WEBHOOK_SECRET must be the webhook's signing secret (whsec_...) "
                "when SUPPORT_INBOUND_ENABLED is true"
            ) from None
        if self.support_inbound_api_key is None:
            raise ValueError(
                "SUPPORT_INBOUND_API_KEY must be set when SUPPORT_INBOUND_ENABLED is true"
            )
        if len(self.support_reply_to.rpartition("@")[0]) > SUPPORT_REPLY_TO_TOKEN_LOCAL_MAX:
            raise ValueError(
                "SUPPORT_REPLY_TO's local part must be at most "
                f"{SUPPORT_REPLY_TO_TOKEN_LOCAL_MAX} characters when SUPPORT_INBOUND_ENABLED is "
                "true: the reply token is added to it"
            )
        if (
            self.support_inbound_fetch_max_per_ticket_per_day
            < self.support_inbound_max_per_ticket_per_day
            or self.support_inbound_fetch_hourly_cap < self.support_inbound_hourly_cap
        ):
            raise ValueError(
                "SUPPORT_INBOUND_FETCH_MAX_PER_TICKET_PER_DAY and SUPPORT_INBOUND_FETCH_HOURLY_CAP "
                "must not be below SUPPORT_INBOUND_MAX_PER_TICKET_PER_DAY and "
                "SUPPORT_INBOUND_HOURLY_CAP"
            )
        return self

    @model_validator(mode="after")
    def _a_staff_limit_is_within_the_daily_cap(self) -> Self:
        """One member's limit above the cap on all staff together would let them spend the whole
        day's cap alone (#829). Names the settings, never a value."""
        if self.support_reply_daily_limit_per_staff > self.support_reply_daily_cap:
            raise ValueError(
                "SUPPORT_REPLY_DAILY_LIMIT_PER_STAFF must not be above SUPPORT_REPLY_DAILY_CAP"
            )
        return self

    @field_validator("support_reply_to", "bdc_alert_email")
    @classmethod
    def _one_plain_address(cls, value: str | None, info: ValidationInfo) -> str | None:
        """Exactly ONE plain ASCII address (#818, #823; BDC_ALERT_EMAIL #737): it goes to the
        provider as the email's Reply-To or its recipient, so a list ("a@x.com, b@y.com"), a
        display name ("Support <a@x.com>"), a quoted local part, surrounding whitespace or a line
        break (a header injection) must stop startup; so must a non-ASCII address (a look-alike
        letter reads as another mailbox) and a local part over 64 characters (RFC 5321). Unset
        (None) is BDC_ALERT_EMAIL's "no email". The message names the setting, never the value."""
        if value is None:
            return None
        setting = (info.field_name or "").upper()
        if not is_one_plain_address(value):
            raise ValueError(f"{setting} must be exactly one plain ASCII email address")
        return value

    @field_validator("support_own_addresses", mode="before")
    @classmethod
    def _split_own_addresses(cls, value: object) -> object:
        return parse_own_addresses(value) if isinstance(value, str) else value

    @field_validator("support_own_addresses")
    @classmethod
    def _check_own_addresses(cls, value: list[str]) -> list[str]:
        """Each entry one plain ASCII address, as SUPPORT_REPLY_TO, and no more of them than
        SUPPORT_OWN_ADDRESSES_MAX (#986): an entry that is not an address would never match a
        mail, and the mailbox it was meant for would pass for a person's. The message names the
        setting, never an entry."""
        if len(value) > SUPPORT_OWN_ADDRESSES_MAX or not all(map(is_one_plain_address, value)):
            raise ValueError(
                "SUPPORT_OWN_ADDRESSES must be plain ASCII email addresses separated by commas, "
                f"{SUPPORT_OWN_ADDRESSES_MAX} at most"
            )
        return value

    @field_validator("database_url")
    @classmethod
    def _normalize_database_url(cls, value: str) -> str:
        return normalize_database_url(value)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_cors_origins(cls, value: object) -> object:
        return parse_cors_origins(value) if isinstance(value, str) else value

    @field_validator("cors_origins")
    @classmethod
    def _reject_wildcard_origin(cls, value: list[str]) -> list[str]:
        if "*" in value:
            raise ValueError("CORS_ORIGINS must list explicit origins, not '*'")
        return value

    @field_validator(*_RESWEEP_SETTINGS, mode="before")
    @classmethod
    def _resweep_or_default(cls, value: object, info: ValidationInfo) -> object:
        """An optional sweep setting that is not a whole number in range (empty, a word, 0, a
        negative, a fraction) is its default, with a warning naming the setting (never its
        value): the worker still starts (#491 round 1)."""
        name = info.field_name or ""
        highest = _RESWEEP_SETTINGS[name]
        number: int | None = None
        if type(value) is int:
            number = value
        elif isinstance(value, str) and value.strip().isdigit():
            number = int(value.strip())
        if number is None or number < 1 or (highest is not None and number > highest):
            logger.warning("setting_invalid_default_used", extra={"setting": name.upper()})
            return cls.model_fields[name].default
        return number

    @field_validator("media_video_codecs", "media_audio_codecs", mode="before")
    @classmethod
    def _split_codecs(cls, value: object) -> object:
        return parse_codecs(value) if isinstance(value, str) else value

    @field_validator("tip_preset_percents", mode="before")
    @classmethod
    def _split_tip_percents(cls, value: object) -> object:
        return parse_percents(value) if isinstance(value, str) else value

    @field_validator("phone_allowed_country_codes", mode="before")
    @classmethod
    def _split_country_codes(cls, value: object) -> object:
        return parse_country_codes(value) if isinstance(value, str) else value

    @field_validator("phone_allowed_country_codes")
    @classmethod
    def _check_country_codes(cls, value: list[str]) -> list[str]:
        if not value or not all(re.fullmatch(r"\+[1-9]\d{0,3}", code) for code in value):
            raise ValueError("PHONE_ALLOWED_COUNTRY_CODES must list calling codes such as +1")
        return value

    @field_validator("phone_excluded_prefixes", mode="before")
    @classmethod
    def _split_excluded_prefixes(cls, value: object) -> object:
        return parse_country_codes(value) if isinstance(value, str) else value

    @field_validator("phone_excluded_prefixes")
    @classmethod
    def _check_excluded_prefixes(cls, value: list[str]) -> list[str]:
        if not all(re.fullmatch(r"\+[1-9]\d{1,14}", prefix) for prefix in value):
            raise ValueError("PHONE_EXCLUDED_PREFIXES must list number prefixes such as +1876")
        return value

    @field_validator(
        "sentry_dsn",
        "jwt_secret",
        "s3_endpoint_url",
        "s3_bucket",
        "s3_access_key_id",
        "s3_secret_access_key",
        "twilio_account_sid",
        "twilio_auth_token",
        "twilio_verify_service_sid",
        "rate_limit_key_secret",
        "web_service_key",
        "refresh_rotation_secret",
        "resend_api_key",
        "email_from",
        "stripe_webhook_secret",
        "stripe_connect_webhook_secret",
        "expo_access_token",
        "google_maps_api_key",
        "stripe_secret_key",
        "stripe_publishable_key",
        "public_api_url",
        "location_redis_url",
        "mapbox_access_token",
        "apns_key_id",
        "apns_team_id",
        "apns_bundle_id",
        "apns_private_key",
        "panel_invite_url",
        "bdc_alert_email",
        "support_inbound_webhook_secret",
        "support_inbound_api_key",
        mode="before",
    )
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator(*_FALLBACK_INT_SETTINGS, mode="before")
    @classmethod
    def _int_or_default(cls, value: object, info: ValidationInfo) -> object:
        """An optional whole-number setting that is not a whole number in range (empty, a word,
        0, a negative, a fraction, above its highest) is its default, with a warning naming the
        setting (never its value): the API and the worker still start (#478)."""
        name = info.field_name or ""
        highest = _FALLBACK_INT_SETTINGS[name]
        number: int | None = None
        if type(value) is int:
            number = value
        elif isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
            number = int(value.strip())
        if number is None or number < 1 or (highest is not None and number > highest):
            logger.warning("setting_invalid_default_used", extra={"setting": name.upper()})
            return cls.model_fields[name].default
        return number

    @field_validator("stripe_publishable_key")
    @classmethod
    def _check_publishable_key(cls, value: str | None) -> str | None:
        # The message never repeats the value: it could be a secret key pasted here.
        if value is not None and not is_publishable_key(value):
            raise ValueError(
                "STRIPE_PUBLISHABLE_KEY must be a Stripe publishable key (pk_test_... or "
                "pk_live_...); a secret (sk_) or restricted (rk_) key is refused"
            )
        return value

    @field_validator("location_redis_url")
    @classmethod
    def _check_location_redis_url(cls, value: str | None) -> str | None:
        # The message never repeats the value: the URL holds the Redis password.
        if value is not None and not value.startswith(_REDIS_URL_SCHEMES):
            raise ValueError("LOCATION_REDIS_URL must start with redis://, rediss:// or unix://")
        return value

    @field_validator("public_api_url")
    @classmethod
    def _check_public_api_url(cls, value: str | None) -> str | None:
        return None if value is None else check_public_api_url(value)

    @field_validator("panel_invite_url")
    @classmethod
    def _check_panel_invite_url(cls, value: str | None) -> str | None:
        return None if value is None else check_panel_invite_url(value)

    @model_validator(mode="after")
    def _panel_invite_url_is_https_when_deployed(self) -> Self:
        if (
            self.app_env in ("staging", "production")
            and self.panel_invite_url is not None
            and not self.panel_invite_url.startswith("https://")
        ):
            raise ValueError(f"PANEL_INVITE_URL must use https when APP_ENV is {self.app_env}")
        return self

    @field_validator("payouts_onboarding_app_url")
    @classmethod
    def _check_app_url(cls, value: str) -> str:
        # The pages append ?result=...: a query or fragment here would break the link.
        if not re.fullmatch(r"[a-z][a-z0-9+.-]*://[^\s?#\"'<>]*", value):
            raise ValueError("PAYOUTS_ONBOARDING_APP_URL must be a URL with no query or fragment")
        return value

    @property
    def media_sanitize_row_budget_seconds(self) -> float:
        """The longest one file's copy may take: its download, MEDIA_SANITIZE_TOOL_RUNS tool
        runs (an HEVC video's, the most) and its upload, each within
        MEDIA_SANITIZE_TIMEOUT_SECONDS, then its write."""
        return (
            MEDIA_SANITIZE_TIMED_STEPS * self.media_sanitize_timeout_seconds
            + self.media_sanitize_overhead_seconds
        )

    @property
    def media_sanitize_min_job_seconds(self) -> float:
        """The shortest job timeout: the pending-row query, one whole file, and the settle
        reserve. The job starts a file on the same terms (app/modules/requests/media_copies.py),
        so with it the first file always has its whole budget."""
        return (
            self.media_sanitize_overhead_seconds
            + self.media_sanitize_row_budget_seconds
            + self.media_sanitize_settle_seconds
        )

    @model_validator(mode="after")
    def _media_job_fits_one_file(self) -> Self:
        # The reserve covers a database step the deadline cut (its connection's cleanup) and
        # the final try's write that fails what is left: up to one database step each.
        if self.media_sanitize_settle_seconds < 2 * self.media_sanitize_overhead_seconds:
            raise ValueError(
                "MEDIA_SANITIZE_SETTLE_SECONDS must be at least 2 x "
                "MEDIA_SANITIZE_OVERHEAD_SECONDS: a cut database step's cleanup and the last "
                "try's write that fails what is left run within it"
            )
        if self.media_sanitize_job_timeout_seconds < self.media_sanitize_min_job_seconds:
            raise ValueError(
                "MEDIA_SANITIZE_JOB_TIMEOUT_SECONDS must cover one file: at least "
                f"{MEDIA_SANITIZE_TIMED_STEPS} x MEDIA_SANITIZE_TIMEOUT_SECONDS + 2 x "
                "MEDIA_SANITIZE_OVERHEAD_SECONDS + MEDIA_SANITIZE_SETTLE_SECONDS"
            )
        return self

    @model_validator(mode="after")
    def _pending_uploads_hold_the_largest_one(self) -> Self:
        # A ceiling under one upload's own maximum would refuse that upload every time (#529).
        largest = max(
            self.upload_max_image_bytes,
            self.upload_max_video_bytes,
            self.upload_max_document_bytes,
        )
        if self.upload_pending_max_bytes < largest:
            raise ValueError(
                "UPLOAD_PENDING_MAX_BYTES must be at least the largest UPLOAD_MAX_*_BYTES"
            )
        return self

    @model_validator(mode="after")
    def _job_photo_attach_window_before_sweep(self) -> Self:
        # Disjoint windows (#298): an upload old enough to be swept is far too old to attach.
        if 2 * self.job_photo_attach_max_age_minutes > 60 * self.orphan_upload_min_age_hours:
            raise ValueError(
                "JOB_PHOTO_ATTACH_MAX_AGE_MINUTES must be at most half of "
                "ORPHAN_UPLOAD_MIN_AGE_HOURS: the sweep must never reach an upload a job "
                "may still attach"
            )
        return self

    @model_validator(mode="after")
    def _tip_bounds(self) -> Self:
        # The presets are offered in this order, each a distinct whole percent the maximum
        # allows; an empty list would leave the customer only a custom amount.
        presets = self.tip_preset_percents
        if not presets or presets != sorted(set(presets)):
            raise ValueError("TIP_PRESET_PERCENTS must list distinct percents, ascending")
        if presets[0] < 1 or presets[-1] > self.tip_max_percent:
            raise ValueError("TIP_PRESET_PERCENTS must be between 1 and TIP_MAX_PERCENT")
        if self.tip_min_cents > self.tip_max_cents:
            raise ValueError("TIP_MIN_CENTS must be at most TIP_MAX_CENTS")
        return self

    @model_validator(mode="after")
    def _dispute_window_inside_confirmation(self) -> Self:
        if (
            self.dispute_window_hours is not None
            and self.dispute_window_hours > self.job_auto_confirm_after_hours
        ):
            raise ValueError(
                "DISPUTE_WINDOW_HOURS must be at most JOB_AUTO_CONFIRM_AFTER_HOURS: a job "
                "confirmed at the end of that window can no longer be disputed"
            )
        return self

    @model_validator(mode="after")
    def _chat_original_keyring(self) -> Self:
        # Parsed here so a malformed keyring stops startup instead of failing each message. The
        # errors name the setting and at most a key id, never a key (app.crypto).
        if self.chat_original_keys is None:
            if self.chat_original_active_key_id is not None:
                raise ValueError("CHAT_ORIGINAL_ACTIVE_KEY_ID is set without CHAT_ORIGINAL_KEYS")
            return self
        if self.chat_original_active_key_id is None:
            raise ValueError("CHAT_ORIGINAL_KEYS is set without CHAT_ORIGINAL_ACTIVE_KEY_ID")
        try:
            self.chat_original_cipher()
        except KeyringError as error:
            raise ValueError(str(error)) from None
        return self

    def chat_original_cipher(self) -> OriginalCipher | None:
        """The cipher of the chat originals; None when no key is configured."""
        if self.chat_original_keys is None or self.chat_original_active_key_id is None:
            return None
        keys = parse_keyring(self.chat_original_keys.get_secret_value())
        return OriginalCipher(keys, self.chat_original_active_key_id)

    @model_validator(mode="after")
    def _list_default_within_max(self) -> Self:
        if self.request_list_default_limit > self.request_list_max_limit:
            raise ValueError("REQUEST_LIST_DEFAULT_LIMIT must not exceed REQUEST_LIST_MAX_LIMIT")
        return self

    @model_validator(mode="after")
    def _body_cap_holds_the_intake(self) -> Self:
        if self.http_max_body_bytes < self.request_intake_max_bytes:
            raise ValueError("HTTP_MAX_BODY_BYTES must be at least REQUEST_INTAKE_MAX_BYTES")
        return self

    @model_validator(mode="after")
    def _require_jwt_secret_when_deployed(self) -> Self:
        if self.app_env not in _JWT_SECRET_REQUIRED_IN:
            return self
        secret = self.jwt_secret.get_secret_value() if self.jwt_secret else ""
        if len(secret) < JWT_SECRET_MIN_LENGTH:
            raise ValueError(
                f"JWT_SECRET must be set to at least {JWT_SECRET_MIN_LENGTH} characters "
                f"when APP_ENV is {self.app_env}"
            )
        return self

    @model_validator(mode="after")
    def _require_storage_when_deployed(self) -> Self:
        if self.app_env not in _STORAGE_REQUIRED_IN:
            return self
        missing = [name.upper() for name in _STORAGE_SETTINGS if getattr(self, name) is None]
        if missing:
            raise ValueError(f"{', '.join(missing)} must be set when APP_ENV is {self.app_env}")
        return self

    @model_validator(mode="after")
    def _require_twilio_when_deployed(self) -> Self:
        if self.app_env not in _TWILIO_REQUIRED_IN:
            return self
        missing = [name.upper() for name in _TWILIO_SETTINGS if getattr(self, name) is None]
        if missing:
            raise ValueError(f"{', '.join(missing)} must be set when APP_ENV is {self.app_env}")
        return self

    @model_validator(mode="after")
    def _require_rate_limit_key_secret_when_deployed(self) -> Self:
        if self.app_env not in RATE_LIMIT_KEY_SECRET_REQUIRED_IN:
            return self
        secret = self.rate_limit_key_secret
        if secret is None or len(secret.get_secret_value()) < RATE_LIMIT_KEY_SECRET_MIN_LENGTH:
            raise ValueError(
                f"RATE_LIMIT_KEY_SECRET must be set to at least "
                f"{RATE_LIMIT_KEY_SECRET_MIN_LENGTH} characters when APP_ENV is {self.app_env}"
            )
        return self

    @model_validator(mode="after")
    def _require_web_service_key_when_deployed(self) -> Self:
        if self.app_env not in WEB_SERVICE_KEY_REQUIRED_IN:
            return self
        key = self.web_service_key
        if key is None or len(key.get_secret_value()) < WEB_SERVICE_KEY_MIN_LENGTH:
            raise ValueError(
                f"WEB_SERVICE_KEY must be set to at least {WEB_SERVICE_KEY_MIN_LENGTH} "
                f"characters when APP_ENV is {self.app_env}"
            )
        return self

    @model_validator(mode="after")
    def _require_refresh_rotation_secret_when_deployed(self) -> Self:
        if self.app_env not in REFRESH_ROTATION_SECRET_REQUIRED_IN:
            return self
        secret = self.refresh_rotation_secret
        if secret is None or len(secret.get_secret_value()) < REFRESH_ROTATION_SECRET_MIN_LENGTH:
            raise ValueError(
                f"REFRESH_ROTATION_SECRET must be set to at least "
                f"{REFRESH_ROTATION_SECRET_MIN_LENGTH} characters when APP_ENV is {self.app_env}"
            )
        return self

    @model_validator(mode="after")
    def _require_email_when_deployed(self) -> Self:
        if self.app_env not in _EMAIL_REQUIRED_IN:
            return self
        missing = [name.upper() for name in _EMAIL_SETTINGS if getattr(self, name) is None]
        if missing:
            raise ValueError(f"{', '.join(missing)} must be set when APP_ENV is {self.app_env}")
        return self

    @model_validator(mode="after")
    def _transfer_attempt_outlasts_its_stripe_calls(self) -> Self:
        # One attempt makes at most TRANSFER_ATTEMPT_STRIPE_CALLS calls, each tried
        # STRIPE_MAX_NETWORK_RETRIES + 1 times for STRIPE_TIMEOUT_SECONDS. An attempt still
        # running when it is taken for lost would have a second worker calling Stripe for the
        # same job, so the window is at least twice that.
        longest = (
            TRANSFER_ATTEMPT_STRIPE_CALLS
            * (self.stripe_max_network_retries + 1)
            * self.stripe_timeout_seconds
        )
        if self.transfer_stuck_pending_minutes * 60 < 2 * longest:
            raise ValueError(
                "TRANSFER_STUCK_PENDING_MINUTES must be at least twice the longest Stripe "
                f"attempt ({longest:.0f} s with STRIPE_TIMEOUT_SECONDS and "
                "STRIPE_MAX_NETWORK_RETRIES)"
            )
        return self

    @model_validator(mode="after")
    def _refund_attempt_outlasts_its_stripe_calls(self) -> Self:
        # As for transfers: an attempt still running when it is taken for lost would have a
        # second resolve calling Stripe for the same refund.
        longest = (
            REFUND_ATTEMPT_STRIPE_CALLS
            * (self.stripe_max_network_retries + 1)
            * self.stripe_timeout_seconds
        )
        if self.refund_stuck_pending_minutes * 60 < 2 * longest:
            raise ValueError(
                "REFUND_STUCK_PENDING_MINUTES must be at least twice the longest Stripe "
                f"attempt ({longest:.0f} s with STRIPE_TIMEOUT_SECONDS and "
                "STRIPE_MAX_NETWORK_RETRIES)"
            )
        return self

    @model_validator(mode="after")
    def _require_stripe_when_deployed(self) -> Self:
        if self.app_env not in _STRIPE_REQUIRED_IN:
            return self
        missing = [name.upper() for name in _STRIPE_SETTINGS if getattr(self, name) is None]
        if missing:
            raise ValueError(f"{', '.join(missing)} must be set when APP_ENV is {self.app_env}")
        if not (self.public_api_url or "").startswith("https://"):
            raise ValueError(f"PUBLIC_API_URL must use https when APP_ENV is {self.app_env}")
        return self

    @model_validator(mode="after")
    def _refuse_live_stripe_key_outside_production(self) -> Self:
        if self.app_env == "production":
            return self
        key = self.stripe_secret_key.get_secret_value() if self.stripe_secret_key else ""
        if key.startswith(_STRIPE_LIVE_KEY_PREFIXES):
            raise ValueError(
                f"STRIPE_SECRET_KEY is a live key; it is refused when APP_ENV is {self.app_env}"
            )
        publishable = self.stripe_publishable_key or ""
        if publishable.startswith(_STRIPE_LIVE_PUBLISHABLE_KEY_PREFIXES):
            raise ValueError(
                "STRIPE_PUBLISHABLE_KEY is a live key; it is refused when APP_ENV is "
                f"{self.app_env}"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


def get_app_settings(request: Request) -> Settings:
    """FastAPI dependency: the settings the running app was built with."""
    settings: Settings = request.app.state.settings
    return settings
