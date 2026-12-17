"""Live updates of an ongoing job to the lock screen (#596, PR 2b; Cesar 2026-11-23).

Two surfaces: the iPhone Live Activity, updated through APNs (`apns-push-type: liveactivity`)
with the activity's own token, and the Android ongoing notification, refreshed by an Expo
data-only message (no alert) that the app turns into the notification.

- What goes out: the live view only (LiveUpdate): the job's id and the request's code, the
  stage, the ETA, the road left, the progress and the time. Never a name, an address, the
  arrival code, an amount or a position.
- The end (#597): once a job is no longer under way, its Live Activities get an `end` event,
  dismissed at once (LiveEnd).
- APNs (ApnsLiveActivitySender): HTTP/2 (httpx with its `http2` extra, the `h2` package), a
  provider token (an ES256 JWT signed with the .p8 key) cached and renewed every
  TOKEN_REFRESH_SECONDS. The credentials come from settings only (APNS_KEY_ID, APNS_TEAM_ID,
  APNS_BUNDLE_ID, APNS_PRIVATE_KEY, APNS_USE_SANDBOX). Without them nothing is sent, and the
  log says so on each send.
- The topic is per activity (#597): the bundle id of the build that started it (AppVariant,
  kept with its token), then `.push-type.liveactivity`. APNS_BUNDLE_ID is the production
  build's; the development and preview builds add their suffix (apps/mobile/app.config.ts
  VARIANTS). An activity kept without its build gets nothing.
- A 410 (the activity's token is gone) is answered back, so the caller drops the token; any
  other failure is logged and never raised.
- An update that does not go out is not tried again; the next one replaces it. An end answers
  back the tokens it is done with (accepted or gone), and the caller tries the others again
  (app/modules/jobs/live_updates.py), at most ACTIVITY_LIFETIME after the token was kept.
- Logs carry counts, the job's id and APNs's status and reason, never a token, the key, the
  provider token or the payload.
"""

import json
import logging
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Protocol

import httpx
import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.config import Settings
from app.integrations.expo_push import DataMessage, ExpoPushSender, PushUnavailableError

logger = logging.getLogger(__name__)

APNS_SETTINGS: Final = ("APNS_KEY_ID", "APNS_TEAM_ID", "APNS_BUNDLE_ID", "APNS_PRIVATE_KEY")
APNS_HOST: Final = "api.push.apple.com"
APNS_SANDBOX_HOST: Final = "api.sandbox.push.apple.com"
# Apple's rule: a provider token is good for an hour, and renewing it more often than every
# 20 minutes is refused (TooManyProviderTokenUpdates). Renewed after 50.
TOKEN_REFRESH_SECONDS: Final = 50 * 60
# APNs's 10: delivered at once (a stage change, the ETA, the end).
APNS_PRIORITY: Final = "10"
# APNs's answer for a token that is no longer valid for the topic (Unregistered, ExpiredToken).
TOKEN_GONE: Final = 410
# The ended activity's stage: none of the live stages, and never shown, since the activity is
# dismissed at once; it is there because ActivityKit decodes a content state with every end.
ENDED_STAGE: Final = "ended"
# What ActivityKit gives as a push token: hex. Anything else never reaches the URL's path.
_ACTIVITY_TOKEN: Final = re.compile(r"[0-9a-fA-F]+")
# APNs's reasons are single words (BadDeviceToken, TooManyRequests).
_REASON: Final = re.compile(r"[A-Za-z]{1,64}")
# ActivityKit's limits: an activity is ended by the system after 8 hours at most, and an ended
# one leaves the lock screen within 4 more. Past that, no end is worth sending to its token.
ACTIVITY_LIFETIME: Final = timedelta(hours=8 + 4)


class AppVariant(StrEnum):
    """The app build that started a Live Activity (apps/mobile/app.config.ts VARIANTS): each
    has its own bundle id, so its own APNs topic."""

    DEVELOPMENT = "development"
    PREVIEW = "preview"
    PRODUCTION = "production"


# Each build's bundle id after APNS_BUNDLE_ID, the production one (VARIANTS' idSuffix).
BUNDLE_ID_SUFFIX: Final = MappingProxyType(
    {AppVariant.DEVELOPMENT: ".dev", AppVariant.PREVIEW: ".preview", AppVariant.PRODUCTION: ""}
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class LiveUpdate:
    """The live view of one job, as both lock screens show it."""

    job_id: uuid.UUID
    job_public_code: str
    stage: str
    eta_seconds: int | None
    distance_meters: int | None
    progress: float
    updated_at: datetime

    def as_data(self) -> dict[str, str]:
        """The Expo data message's fields: strings only, an unknown value as an empty one."""
        return {
            "type": "job_live",
            "job_id": str(self.job_id),
            "job_public_code": self.job_public_code,
            "stage": self.stage,
            "eta_seconds": "" if self.eta_seconds is None else str(self.eta_seconds),
            "distance_meters": "" if self.distance_meters is None else str(self.distance_meters),
            "progress": str(self.progress),
            "updated_at": self.updated_at.isoformat(),
        }

    def as_content_state(self) -> dict[str, object]:
        """The Live Activity's content state (ActivityKit's ContentState, as JSON)."""
        return {
            "jobPublicCode": self.job_public_code,
            "stage": self.stage,
            "etaSeconds": self.eta_seconds,
            "distanceMeters": self.distance_meters,
            "progress": self.progress,
            "updatedAt": self.updated_at.isoformat(),
        }


@dataclass(frozen=True)
class LiveEnd:
    """The end of one job's Live Activities, once the job is no longer under way (#597)."""

    job_id: uuid.UUID
    job_public_code: str
    ended_at: datetime

    def as_content_state(self) -> dict[str, object]:
        """The final content state, in ContentState's shape (every field it requires)."""
        return {
            "jobPublicCode": self.job_public_code,
            "stage": ENDED_STAGE,
            "etaSeconds": None,
            "distanceMeters": None,
            "progress": 1.0,
            "updatedAt": self.ended_at.isoformat(),
        }


@dataclass(frozen=True)
class ActivityTarget:
    """One Live Activity: its push token, and the build that started it (None: kept before
    the build was, so its topic is unknown and nothing is sent to it)."""

    token: str
    variant: AppVariant | None


@dataclass(frozen=True)
class LiveTargets:
    """Where one job's update goes: its Live Activities and the customer's Android devices'
    Expo push tokens."""

    activities: tuple[ActivityTarget, ...]
    android_tokens: tuple[str, ...]

    @property
    def empty(self) -> bool:
        return not self.activities and not self.android_tokens


class LiveUpdateSender(Protocol):
    async def send(self, update: LiveUpdate, targets: LiveTargets) -> frozenset[str]:
        """Sends `update` to `targets`, best effort: never raises for a delivery that failed.
        The activity tokens APNs answered gone (410), for the caller to drop."""
        ...

    async def end(self, end: LiveEnd, activities: Sequence[ActivityTarget]) -> frozenset[str]:
        """Ends the job's Live Activities, dismissed at once: never raises. The tokens done
        with: APNs accepted their end, or answered them gone (410). Every other one (refused,
        not tried once the connection failed, without its build, nothing configured) is worth
        another try."""
        ...


@dataclass(frozen=True)
class _Pushed:
    """What APNs made of one call's activity tokens."""

    accepted: frozenset[str] = frozenset()
    gone: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ApnsCredentials:
    """What signs and addresses the APNs requests, all from settings."""

    key_id: str
    team_id: str
    bundle_id: str
    host: str
    key: ec.EllipticCurvePrivateKey = field(repr=False)

    def topic(self, variant: AppVariant) -> str:
        """The liveactivity topic of the build that started the activity."""
        return f"{self.bundle_id}{BUNDLE_ID_SUFFIX[variant]}.push-type.liveactivity"

    @classmethod
    def from_settings(cls, settings: Settings) -> "ApnsCredentials | None":
        """None until all four are set: with none set, quietly (the sender logs on each send);
        with only some, with a warning naming the missing ones; with a key that is not a P-256
        private key in PEM, with an error naming its class only."""
        key_id, team_id = settings.apns_key_id, settings.apns_team_id
        bundle_id, private_key = settings.apns_bundle_id, settings.apns_private_key
        if key_id is None or team_id is None or bundle_id is None or private_key is None:
            values = (key_id, team_id, bundle_id, private_key)
            missing = [name for name, value in zip(APNS_SETTINGS, values, strict=True) if not value]
            if len(missing) < len(APNS_SETTINGS):
                logger.warning("apns_partially_configured", extra={"missing": missing})
            return None
        key = _private_key(private_key.get_secret_value())
        if key is None:
            return None
        return cls(
            key_id=key_id,
            team_id=team_id,
            bundle_id=bundle_id,
            host=APNS_SANDBOX_HOST if settings.apns_use_sandbox else APNS_HOST,
            key=key,
        )


def _private_key(pem: str) -> ec.EllipticCurvePrivateKey | None:
    # A key pasted on one line, its line breaks written as \n, reads as the .p8 file does.
    text = pem.strip().replace("\\n", "\n")
    try:
        key = serialization.load_pem_private_key(text.encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as error:
        logger.error("apns_key_invalid", extra={"error_class": type(error).__name__})
        return None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        logger.error("apns_key_invalid", extra={"error_class": type(key).__name__})
        return None
    return key


class ApnsProviderToken:
    """The provider token (ES256 JWT: `kid` the key's id, `iss` the team, `iat` when signed),
    signed once and reused until it is TOKEN_REFRESH_SECONDS old."""

    def __init__(
        self, credentials: ApnsCredentials, clock: Callable[[], datetime] = _utc_now
    ) -> None:
        self._credentials = credentials
        self._clock = clock
        self._token: str | None = None
        self._signed_at: datetime | None = None

    def current(self) -> str:
        """The token to send now. May raise jwt.PyJWTError, ValueError or TypeError."""
        now = self._clock()
        if self._token is not None and self._signed_at is not None:
            age = (now - self._signed_at).total_seconds()
            if 0 <= age < TOKEN_REFRESH_SECONDS:  # a clock that went back renews it too
                return self._token
        self._token = jwt.encode(
            {"iss": self._credentials.team_id, "iat": int(now.timestamp())},
            self._credentials.key,
            algorithm="ES256",
            headers={"kid": self._credentials.key_id},
        )
        self._signed_at = now
        return self._token


class ApnsLiveActivitySender:
    """APNs liveactivity pushes: an update or an end for each activity token, over one HTTP/2
    connection per call."""

    def __init__(
        self,
        credentials: ApnsCredentials | None,
        *,
        timeout_seconds: float,
        clock: Callable[[], datetime] = _utc_now,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._credentials = credentials
        self._tokens = None if credentials is None else ApnsProviderToken(credentials, clock)
        self._timeout = timeout_seconds
        self._transport = transport

    @classmethod
    def from_settings(cls, settings: Settings) -> "ApnsLiveActivitySender":
        return cls(
            ApnsCredentials.from_settings(settings),
            timeout_seconds=settings.push_send_timeout_seconds,
        )

    async def send(
        self, update: LiveUpdate, activities: Sequence[ActivityTarget]
    ) -> frozenset[str]:
        aps = {
            "timestamp": int(update.updated_at.timestamp()),
            "event": "update",
            "content-state": update.as_content_state(),
        }
        return (await self._push(update.job_id, "update", aps, activities)).gone

    async def end(self, end: LiveEnd, activities: Sequence[ActivityTarget]) -> frozenset[str]:
        at = int(end.ended_at.timestamp())
        aps = {
            "timestamp": at,
            "event": "end",
            "dismissal-date": at,
            "content-state": end.as_content_state(),
        }
        pushed = await self._push(end.job_id, "end", aps, activities)
        return pushed.accepted | pushed.gone

    async def _push(
        self,
        job_id: uuid.UUID,
        event: str,
        aps: dict[str, object],
        activities: Sequence[ActivityTarget],
    ) -> _Pushed:
        ids = {"job_id": str(job_id), "event": event}
        if not activities:
            return _Pushed()
        if self._credentials is None or self._tokens is None:
            logger.info(
                "live_update_apns_not_configured", extra={**ids, "activities": len(activities)}
            )
            return _Pushed()
        try:
            bearer = self._tokens.current()
        except (jwt.PyJWTError, ValueError, TypeError) as error:
            logger.error(
                "live_update_apns_unsigned", extra={**ids, "error_class": type(error).__name__}
            )
            return _Pushed()
        headers = {
            "authorization": f"bearer {bearer}",
            "apns-push-type": "liveactivity",
            "apns-priority": APNS_PRIORITY,
            "content-type": "application/json",
        }
        body = json.dumps({"aps": aps}, separators=(",", ":")).encode()
        accepted: set[str] = set()
        gone: set[str] = set()
        refused = skipped = 0
        async with httpx.AsyncClient(
            http2=True, timeout=self._timeout, transport=self._transport
        ) as client:
            for index, target in enumerate(activities):
                # A token not in hex never reaches the URL's path; one without its build has
                # no known topic.
                if target.variant is None or not _ACTIVITY_TOKEN.fullmatch(target.token):
                    skipped += 1
                    continue
                try:
                    response = await client.post(
                        f"https://{self._credentials.host}/3/device/{target.token}",
                        content=body,
                        headers={**headers, "apns-topic": self._credentials.topic(target.variant)},
                    )
                except httpx.HTTPError as error:
                    # The connection is likely gone for the rest too: stop, never wait on each.
                    logger.warning(
                        "live_update_apns_unavailable",
                        extra={
                            **ids,
                            "error_class": type(error).__name__,
                            "not_sent": len(activities) - index,
                        },
                    )
                    break
                if response.status_code == httpx.codes.OK:
                    accepted.add(target.token)
                elif response.status_code == TOKEN_GONE:
                    gone.add(target.token)
                else:
                    refused += 1
                    logger.warning(
                        "live_update_apns_refused",
                        extra={**ids, "status": response.status_code, "reason": _reason(response)},
                    )
        logger.info(
            "live_update_apns_sent",
            extra={
                **ids,
                "activities": len(activities),
                "accepted": len(accepted),
                "gone": len(gone),
                "refused": refused,
                "skipped": skipped,
            },
        )
        return _Pushed(accepted=frozenset(accepted), gone=frozenset(gone))


def _reason(response: httpx.Response) -> str:
    """APNs's reason for a refusal (its JSON body's `reason`), only when it is one word."""
    try:
        data = response.json()
    except ValueError:
        return "unreadable"
    reason = data.get("reason") if isinstance(data, dict) else None
    return reason if isinstance(reason, str) and _REASON.fullmatch(reason) else "unknown"


class ExpoAndroidLiveSender:
    """The Android update: one Expo data-only message per device, no alert."""

    def __init__(self, expo: ExpoPushSender) -> None:
        self._expo = expo

    async def send(self, update: LiveUpdate, tokens: Sequence[str]) -> None:
        if not tokens:
            return
        data = update.as_data()
        try:
            tickets = await self._expo.send_data(
                [DataMessage(to=token, data=data) for token in tokens]
            )
        except PushUnavailableError:
            logger.warning("live_update_android_unavailable", extra={"job_id": str(update.job_id)})
            return
        refused = sum(ticket.error is not None for ticket in tickets)
        logger.info(
            "live_update_android_sent",
            extra={"job_id": str(update.job_id), "devices": len(tokens), "refused": refused},
        )


class PushLiveUpdateSender:
    """Both surfaces: APNs for the activities, Expo for Android. An end goes to the activities
    only."""

    def __init__(self, apns: ApnsLiveActivitySender, android: ExpoAndroidLiveSender) -> None:
        self._apns = apns
        self._android = android

    async def send(self, update: LiveUpdate, targets: LiveTargets) -> frozenset[str]:
        gone = await self._apns.send(update, targets.activities)
        await self._android.send(update, targets.android_tokens)
        return gone

    async def end(self, end: LiveEnd, activities: Sequence[ActivityTarget]) -> frozenset[str]:
        return await self._apns.end(end, activities)
