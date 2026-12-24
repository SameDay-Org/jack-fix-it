"""JSON logging and Sentry, shared by the API and the worker."""

import json
import logging
import re
import string
import sys
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import urlsplit

import sentry_sdk
from sentry_sdk.types import Breadcrumb, BreadcrumbHint, Event, Hint

from app.config import Settings
from app.db_errors import record_summary, safe_message, summary_of

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# Attributes every LogRecord has; anything else on a record came from `extra=` and is logged.
# uvicorn's color_message is the same text with ANSI codes.
_STANDARD_RECORD_ATTRS: Final = frozenset(
    vars(logging.LogRecord("", logging.INFO, "", 0, "", None, None))
) | {"message", "asctime", "color_message"}

# Third-party loggers that install their own handlers; they are routed through the root handler.
_THIRD_PARTY_LOGGERS: Final = ("uvicorn", "uvicorn.error", "arq")


class JsonFormatter(logging.Formatter):
    """One JSON object per line: timestamp, level, logger, message, request_id and extras."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": safe_message(record),
        }
        request_id = getattr(record, "request_id", None) or request_id_var.get()
        if request_id:
            payload["request_id"] = request_id
        for key, value in vars(record).items():
            if key not in _STANDARD_RECORD_ATTRS and key not in payload:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)

    def formatException(self, ei: Any) -> str:  # noqa: N802 - logging.Formatter's name
        """A database error keeps its stack but not its text: the summary replaces it. So does
        an error caused by one, whose own text may repeat it."""
        _, error, tb = ei
        summary = summary_of(error)
        if summary is None:
            return super().formatException(ei)
        name = type(error).__name__
        if name != summary.error_class:
            name = f"{name} (from {summary.error_class})"
        lines = ["Traceback (most recent call last):\n", *traceback.format_tb(tb)]
        return "".join(lines) + f"{name}: {summary.describe()}"


def configure_logging(level: str) -> None:
    """Install the JSON stdout handler on the root logger. Safe to call more than once."""
    root = logging.getLogger()
    if not any(isinstance(handler.formatter, JsonFormatter) for handler in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
    root.setLevel(level)
    for name in _THIRD_PARTY_LOGGERS:
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
    # uvicorn's access line includes the query string, which can carry PII.
    # RequestIdMiddleware logs every request instead (app.access).
    logging.getLogger("uvicorn.access").disabled = True
    # httpx logs every outgoing request at INFO with the full URL, query string included.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # httpcore, under httpx, names the host of every connection at DEBUG.
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    # hpack encodes the headers of every HTTP/2 request (APNs, #597) and, at DEBUG, logs each
    # one (the :path holds a Live Activity's token) and the encoded block, which decodes back
    # to the provider token in `authorization` (Vault, #662).
    logging.getLogger("hpack").setLevel(logging.WARNING)
    # The Stripe SDK names every request URL (a connected account's id) at INFO, and request
    # bodies (a pro's email) at DEBUG (#39).
    logging.getLogger("stripe").setLevel(logging.WARNING)
    # At DEBUG, botocore logs the canonical request and the signature of every presigned URL:
    # enough to rebuild a working URL from the logs. s3transfer logs each transfer's bucket,
    # object key and local path, and Pillow every EXIF value it reads (an artist's name, GPS):
    # media copies must not log originals' keys, paths or metadata (#173).
    for name in ("boto3", "botocore", "s3transfer", "PIL"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # urllib3, under botocore, names each request's path, which holds the object key: at DEBUG
    # for every request, at WARNING for a response whose headers it cannot parse.
    logging.getLogger("urllib3").setLevel(logging.ERROR)


# Passed to `arq --custom-log-dict` so ARQ's own startup lines are JSON too.
# The worker's on_startup hook then applies LOG_LEVEL through configure_logging().
WORKER_LOG_CONFIG: Final[dict[str, Any]] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "app.observability.JsonFormatter"}},
    "handlers": {
        "stdout": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "formatter": "json",
        }
    },
    "root": {"handlers": ["stdout"], "level": "INFO"},
}


def init_sentry(settings: Settings) -> None:
    """Enable Sentry only when SENTRY_DSN is set. PII is never sent."""
    if not settings.sentry_dsn:
        return
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.app_env,
        send_default_pii=False,
        # Request bodies and frame locals can hold emails, passwords and tokens.
        max_request_body_size="never",
        include_local_variables=False,
        # send_default_pii=False still sends the query string, which can carry emails or tokens.
        before_send=before_send,
        before_breadcrumb=before_breadcrumb,
    )


_ASCII_LETTERS: Final = frozenset(string.ascii_letters)
_SCHEME_CHARS: Final = _ASCII_LETTERS | frozenset(string.digits + "+.-")
# Besides whitespace and the start of the text, a URL in free text may follow one of these.
_URL_START_AFTER: Final = frozenset("\"'([<{=:,;")
# Request headers holding credentials or personal data that send_default_pii=False does not
# filter: Stripe's signature, Resend's (three headers, #878), the web service's key and the
# visitor's address it forwards (#409). Lower case; matched whatever the header's casing.
_CREDENTIAL_HEADERS: Final = frozenset(
    {
        "stripe-signature",
        "svix-id",
        "svix-timestamp",
        "svix-signature",
        "x-jfi-web-key",
        "x-jfi-client-ip",
    }
)
# A Stripe object's id: a connected account's (a pro's, #39), a customer's or a PaymentIntent's
# (a customer's payment, #58; its client secret starts with the id), an ephemeral key's
# secret, a CustomerSession's client secret (cuss_, #253c), and a saved card's PaymentMethod
# or a SetupIntent (#253; its client secret starts with the id too). Sentry's httpx
# integration records every outgoing URL, and Stripe's are
# /v1/accounts/acct_..., /v1/customers/cus_..., /v1/payment_intents/pi_...,
# /v1/payment_methods/pm_..., as is the wallet's own /v1/me/payment-methods/pm_..., so the id
# gives way wherever a URL may be. The prefix stays, so a record still says which object it
# named.
_STRIPE_OBJECT_ID: Final = re.compile(r"\b(acct|cuss|cus|pi|ek|pm|seti)_\w+", re.ASCII)

# Mapbox (#351) is asked about a pro's position and a customer's address, and its GET APIs
# carry what they are asked about in the URL's path, the token in its query. A breadcrumb of
# a call to it names the vendor and never a URL, so no change of endpoint can put either into
# Sentry; the method and the status stay.
MAPBOX_HOST: Final = "api.mapbox.com"
MAPBOX_URL_LABEL: Final = "[mapbox]"


# APNs (#597): a push's URL names the Live Activity's token (/3/device/<token>), which
# identifies a customer's phone and never leaves the worker. A breadcrumb of a call to APNs
# names the vendor and never a URL, as Mapbox's does. A device path anywhere else in a
# breadcrumb or an event (httpx's own log line, an error's text) loses its token.
APNS_HOSTS: Final = frozenset({"api.push.apple.com", "api.sandbox.push.apple.com"})
APNS_URL_LABEL: Final = "[apns]"
_APNS_DEVICE_PATH: Final = re.compile(r"/3/device/[^/?#\s\"'<>]+")
APNS_DEVICE_PATH_FILTERED: Final = "/3/device/[Filtered]"


def _host(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:  # not a URL urlsplit can read: no vendor's
        return None


def _is_mapbox(url: str) -> bool:
    return _host(url) == MAPBOX_HOST


def _is_apns(url: str) -> bool:
    return _host(url) in APNS_HOSTS


def _without_apns_tokens(text: str) -> str:
    return _APNS_DEVICE_PATH.sub(APNS_DEVICE_PATH_FILTERED, text)


def _scrubbed(text: str) -> str:
    """Free text in a breadcrumb: URL queries, Stripe object ids and APNs tokens go."""
    return _without_apns_tokens(_without_stripe_ids(_without_url_queries(text)))


def _url_label(url: str) -> str:
    """What a breadcrumb keeps of an outgoing call's URL: the vendor's label for Mapbox and
    APNs, otherwise the URL less its query."""
    if _is_mapbox(url):
        return MAPBOX_URL_LABEL
    if _is_apns(url):
        return APNS_URL_LABEL
    return _without_query(url)


def _without_stripe_ids(text: str) -> str:
    return _STRIPE_OBJECT_ID.sub(lambda match: f"{match.group(1)}_[Filtered]", text)


def _without_query(url: str) -> str:
    return url.partition("?")[0]


def _is_url(value: str) -> bool:
    return value.startswith("/") or "://" in value


def _url_starts_at(text: str, i: int) -> bool:
    """A path (`/…`) or a `scheme://` URL starts at `i`, right after a start boundary."""
    if i > 0 and not (text[i - 1].isspace() or text[i - 1] in _URL_START_AFTER):
        return False
    if text[i] == "/":
        return True
    if text[i] not in _ASCII_LETTERS:
        return False
    # Stops at the first non-scheme character; boundaries are not scheme characters, so two
    # scans never overlap.
    k = i + 1
    while k < len(text) and text[k] in _SCHEME_CHARS:
        k += 1
    return text.startswith("://", k)


def _without_url_queries(text: str) -> str:
    """Cuts the query from every URL or path in free text, such as a log message.

    A query runs from the URL's first `?` to the next whitespace, quotes and brackets included,
    so `?a=1;token=x` or `?q=(x)&token=y` cannot keep a part. One left-to-right pass that never
    rescans a URL: linear by construction, as the hook runs on every log record.
    """
    parts: list[str] = []
    copied = i = 0
    while i < len(text):
        if not _url_starts_at(text, i):
            i += 1
            continue
        k = i
        while k < len(text) and text[k] != "?" and not text[k].isspace():
            k += 1
        if k < len(text) and text[k] == "?":
            parts.append(text[copied:k])
            while k < len(text) and not text[k].isspace():
                k += 1
            copied = k
        # A URL without a query ends at whitespace too: nothing inside it can start a new one.
        i = k
    parts.append(text[copied:])
    return "".join(parts)


def _without_database_text(event: Event, hint: Hint) -> None:
    """A database error's text can hold SQL literals (#174): each exception in the chain gets
    the error's summary as its value, and a log line naming the error gets its safe message.
    Frame locals are already off (include_local_variables=False)."""
    exc_info = hint.get("exc_info")
    error = exc_info[1] if isinstance(exc_info, tuple) and len(exc_info) == 3 else None
    summary = summary_of(error)
    exception = event.get("exception")
    values = exception.get("values") if isinstance(exception, dict) else None
    if summary is not None and isinstance(values, list):
        for value in values:
            if isinstance(value, dict):
                value["value"] = summary.describe()
    record = hint.get("log_record")
    logentry = event.get("logentry")
    if (
        isinstance(record, logging.LogRecord)
        and isinstance(logentry, dict)
        and record_summary(record) is not None
    ):
        message = safe_message(record)
        logentry.update(message=message, formatted=message, params=[])


def _without_apns_text(event: Event) -> None:
    """An event's own text (its message, log entry and exceptions' values) loses any APNs
    token: an error naming a push's URL must not carry it (#597)."""
    message = event.get("message")
    if isinstance(message, str):
        event["message"] = _without_apns_tokens(message)
    logentry = event.get("logentry")
    if isinstance(logentry, dict):
        for name in ("message", "formatted"):
            text = logentry.get(name)
            if isinstance(text, str):
                logentry[name] = _without_apns_tokens(text)
        params = logentry.get("params")
        if isinstance(params, list):
            logentry["params"] = [
                _without_apns_tokens(param) if isinstance(param, str) else param for param in params
            ]
    exception = event.get("exception")
    values = exception.get("values") if isinstance(exception, dict) else None
    if isinstance(values, list):
        for value in values:
            if isinstance(value, dict) and isinstance(value.get("value"), str):
                value["value"] = _without_apns_tokens(value["value"])


def before_send(event: Event, hint: Hint) -> Event:
    """Sentry hook: drops the query string from the request URL, its Referer and the transaction,
    credential and personal headers (Stripe-Signature, X-JFI-Web-Key, X-JFI-Client-IP), Stripe
    object ids (accounts, customers, PaymentIntents, ephemeral keys) from the request URL, a
    database error's text, and APNs tokens from the event's message and exceptions.

    Keeps the path and every other field. Fields of an unexpected shape are left as they are.
    """
    _without_database_text(event, hint)
    _without_apns_text(event)
    request = event.get("request")
    if isinstance(request, dict):
        request.pop("query_string", None)
        url = request.get("url")
        if isinstance(url, str):
            request["url"] = _without_stripe_ids(_without_query(url))
        headers = request.get("headers")
        if isinstance(headers, dict):
            for name, value in list(headers.items()):
                if isinstance(name, str) and name.lower() in _CREDENTIAL_HEADERS:
                    del headers[name]
                    continue
                if not isinstance(value, str):
                    continue
                # Referer is a URI reference by definition and may be relative ("login?…",
                # "?…", RFC 9110 §10.1.3), so its query goes whatever the value looks like.
                is_referer = isinstance(name, str) and name.lower() == "referer"
                if is_referer or _is_url(value):
                    headers[name] = _without_query(value)
    transaction = event.get("transaction")
    if isinstance(transaction, str) and _is_url(transaction):
        event["transaction"] = _without_query(transaction)
    return event


def before_breadcrumb(crumb: Breadcrumb, hint: BreadcrumbHint) -> Breadcrumb:
    """Sentry hook: drops the query string from HTTP and navigation breadcrumbs, and Stripe
    object ids (an outgoing Stripe call's URL; a client secret or an ephemeral key in a log
    line, which must never happen, would go too). The URL of a call to Mapbox or APNs goes
    whole, and an APNs device path elsewhere loses its token.

    Also from URLs in a breadcrumb's message and in the text values of its data, e.g. a
    library's log line, or its `extra`, naming a request URL. The SQL breadcrumbs the
    SQLAlchemy and asyncpg integrations record keep their timing but lose the statement and
    their data (parameters, the cursor's repr): a statement can hold literals (#174). A log
    line naming a database error gets its safe message.
    """
    if crumb.get("category") == "query":
        crumb.pop("message", None)
        crumb.pop("data", None)
        return crumb
    record = hint.get("log_record")
    if isinstance(record, logging.LogRecord) and (summary := record_summary(record)):
        # A log line carrying a database error: its message and its data (the record's
        # extras) give way to the summary; a later event would carry them as a breadcrumb.
        crumb["message"] = safe_message(record)
        crumb["data"] = dict(summary.as_extra())
        return crumb
    message = crumb.get("message")
    if isinstance(message, str):
        crumb["message"] = _scrubbed(message)
    data = crumb.get("data")
    if isinstance(data, dict):
        data.pop("http.query", None)
        for name, value in list(data.items()):
            if isinstance(value, str):
                data[name] = _scrubbed(value)
        url = data.get("url")
        if crumb.get("type") in ("http", "navigation") and isinstance(url, str):
            data["url"] = _url_label(url)
    return crumb
