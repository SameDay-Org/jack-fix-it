"""What the customer and the pro see of a paid job (D12.2, #63).

Every schema forbids extra fields and lists what it shows. Never a phone or an email on either
side (contacts are never exchanged off the app). The customer never sees the pro's payout or
the platform's fee; the pro never sees the arrival code, the customer's last name or contacts.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from app.integrations.live_updates import AppVariant
from app.modules.cancellations.views import CustomerJobCancellation, ProJobCancellation
from app.modules.devices.schemas import ExpoPushToken
from app.modules.disputes.outcomes import DisputeResolution, DisputeStatus
from app.modules.jobs.models import LIVE_ACTIVITY_TOKEN_MAX_LENGTH, JobPhotoKind, JobStatus
from app.modules.payments.payout_status import PayoutStatus
from app.modules.quotes.schemas import QuotePro
from app.modules.tips.views import TipOut
from app.modules.users.schemas import deleted_party

# "On my way" asks how far the pro is: from 5 minutes to 4 hours (#63).
ETA_MIN_MINUTES: Final = 5
ETA_MAX_MINUTES: Final = 240
# A device's accuracy radius past this is not a position worth showing (#350).
ACCURACY_MAX_M: Final = 10_000


# A Live Activity push token (#596): hex, as ActivityKit gives it (32 characters and up).
LIVE_ACTIVITY_TOKEN_MIN_LENGTH: Final = 32
LIVE_ACTIVITY_TOKEN_PATTERN: Final = "^[0-9A-Fa-f]+$"  # noqa: S105 - a format, not a secret


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class JobTimelineEntry(_Out):
    """One event of the job's history: what happened and when. No actor, no location."""

    type: str = Field(
        examples=["status_changed"],
        description="created, status_changed, eta_updated or checked_in; more come with later "
        "steps.",
    )
    status: JobStatus | None = Field(
        description="The status the job moved to, for created and status_changed; null otherwise."
    )
    at: datetime


class JobPhotoOut(_Out):
    """One photo of the job, signed for a short while."""

    id: uuid.UUID
    content_type: str = Field(examples=["image/jpeg"])
    url: str = Field(description="A signed GET URL, valid until expires_at.")
    expires_at: datetime


class PhotoKindCounts(_Out):
    """A count of the job's photos per kind."""

    before: int
    after: int


class ProJobPhotos(_Out):
    """The pro's own photos of the job, oldest first: each as its privacy-safe copy once it is
    made, else the pro's original."""

    before: list[JobPhotoOut]
    after: list[JobPhotoOut]
    pending: PhotoKindCounts = Field(
        description="Listed photos whose privacy-safe copy is still being made: the customer "
        "does not see them yet."
    )
    failed: PhotoKindCounts = Field(
        description="Listed photos whose privacy-safe copy could not be made: the customer "
        "never sees them."
    )


class CustomerJobPhotos(_Out):
    """The pro's photos of the job, oldest first: only their privacy-safe copies (no location or
    camera details)."""

    before: list[JobPhotoOut]
    after: list[JobPhotoOut]
    pending: int = Field(
        description="Photos not listed yet: their privacy-safe copy is still being made."
    )


class CustomerJob(_Out):
    """The customer's job on their request, once paid."""

    id: uuid.UUID
    status: JobStatus
    customer_status: str = Field(
        examples=["customerStatus.professionalOnTheWay"],
        description="The i18n key of the status the customer sees (docs/glossary.md).",
    )
    scheduled_start_at: datetime = Field(description="The accepted quote's proposed start.")
    pro: QuotePro = Field(
        description="The pro's public card, as the quote list shows it, plus their profile "
        "photo (photo_url)."
    )
    eta_at: datetime | None = Field(
        description="When the pro expects to arrive: set by On my way; null before."
    )
    arrival_code: str | None = Field(
        examples=["0427"],
        description="The 4 digits the customer gives the pro on arrival: only while the job is "
        "on the way and the pro has not checked in; null before and after.",
    )
    confirm_by: datetime | None = Field(
        description="While the job is completed: when it is confirmed automatically if the "
        "customer neither confirms it nor reports a problem (the pro's Job's done plus "
        "JOB_AUTO_CONFIRM_AFTER_HOURS). Null in every other status."
    )
    timeline: list[JobTimelineEntry] = Field(description="The job's history, oldest first.")
    photos: CustomerJobPhotos
    amount_cents: int = Field(description="The price paid for the service.")
    tax_cents: int
    customer_total_cents: int = Field(description="What the customer paid: amount plus tax.")
    dispute_status: DisputeStatus | None = Field(
        default=None,
        description="The job's reported problem, if any (#472): open, or resolved. null when "
        "none was reported. Optional in the schema so older clients keep compiling.",
    )
    dispute_resolution: DisputeResolution | None = Field(
        default=None,
        description="How an admin resolved it (released, partial_release, refunded); null "
        "while open or without a report.",
    )
    cancellation: CustomerJobCancellation | None = Field(
        default=None,
        description="Set once the job was cancelled (#69): who, why, when, the fee, the refund "
        "and where the refund stands. Always sent (null before a cancel); optional in the "
        "schema so clients built before #69 keep compiling.",
    )
    unread_messages: int = Field(
        description="The pro's chat messages the customer has not marked read (#71)."
    )
    tip: TipOut | None = Field(
        default=None,
        description="The customer's tip for the pro (#273): set once the job was confirmed (by "
        "the customer or automatically), inside the tip window and after it; null for a job that "
        "takes no tip (not confirmed yet, disputed, refunded or cancelled). Always sent; optional "
        "in the schema so clients built before #273 keep compiling.",
    )


class JobCategory(_Out):
    id: uuid.UUID
    slug: str
    names: dict[str, str] = Field(description="Display name per locale, e.g. en and es.")


class JobAddress(_Out):
    """Where the job is: the pro of a paid job sees the whole address, to get there."""

    line1: str
    line2: str | None
    city: str
    state: str
    zip_code: str


class JobPayout(_Out):
    """The pro's payout for their job (#68), once the job is confirmed."""

    status: PayoutStatus = Field(
        description="pending: the job is confirmed and the transfer to the pro's account is "
        "on its way to being made; created: the transfer was made."
    )
    amount_cents: int = Field(
        description="What the pro receives for the job (its pro_payout_cents), in integer cents."
    )


class ProJob(_Out):
    """The pro's own job. Never the arrival code, the customer's last name or contacts."""

    id: uuid.UUID
    status: JobStatus
    scheduled_start_at: datetime = Field(description="The accepted quote's proposed start.")
    category: JobCategory | None
    description: str = Field(
        description="The customer's description, contact details masked as in the opportunity."
    )
    address: JobAddress | None = Field(
        description="The request's whole address; null once the job is cancelled or refunded."
    )
    customer_first_name: str | None = Field(
        description="The customer's first name only; null when it is not set or shows a "
        "contact detail."
    )
    customer_deleted: bool = deleted_party("customer")
    customer_photo_url: str | None = Field(
        default=None,
        description="The customer's photo (the ID photo of their account) as a presigned GET "
        "URL, valid DOWNLOAD_URL_TTL_SECONDS, of its privacy-safe copy: an opaque key, metadata "
        "stripped. Null when they have none, until the copy is ready (minutes after the photo is "
        "set), when their account was deleted, and when the storage cannot sign it (logged). "
        "Always sent; optional in the schema so clients built before it keep compiling.",
    )
    eta_at: datetime | None = Field(description="The ETA the pro gave at On my way.")
    checked_in_at: datetime | None = Field(
        description="When the pro checked in with the customer's arrival code (Arrived)."
    )
    arrival_code_locked: bool = Field(
        description="True after too many wrong arrival codes: check-in is refused until "
        "support resolves it."
    )
    started_at: datetime | None = Field(description="When the work started (Working).")
    completed_at: datetime | None = Field(
        description="When the pro marked the job done: the customer's confirmation window opens."
    )
    confirm_by: datetime | None = Field(
        description="While the job is completed: when it is confirmed automatically if the "
        "customer neither confirms it nor reports a problem (the pro's Job's done plus "
        "JOB_AUTO_CONFIRM_AFTER_HOURS). Null in every other status."
    )
    photos: ProJobPhotos
    pro_payout_cents: int = Field(description="What the pro receives for the job.")
    pro_receives_cents: int | None = Field(
        default=None,
        description="What the pro will actually receive for this job (#488): the full payout "
        "normally and while a reported problem is open (under review); once an admin resolved "
        "it, the full payout for a release, the released part for a partial, 0 for a refund; "
        "0 for a cancelled or refunded job. pro_payout_cents stays the quote's frozen payout. "
        "Always sent; optional in the schema so older clients keep compiling.",
    )
    cancellation: ProJobCancellation | None = Field(
        default=None,
        description="Set once the job was cancelled (#69): who, why and when. Always sent "
        "(null before a cancel); optional in the schema so clients built before #69 keep "
        "compiling.",
    )
    payout: JobPayout | None = Field(
        description="The transfer of that amount to the pro's account: null until the job is "
        "confirmed (and for a job that was never confirmed, or whose transfer was reversed)."
    )
    unread_messages: int = Field(
        description="The customer's chat messages the pro has not marked read (#71)."
    )


class ProJobPage(_Out):
    items: list[ProJob]
    next_cursor: str | None = Field(description="Pass as `cursor` for the next page.")


class OnTheWayIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    eta_minutes: int = Field(
        ge=ETA_MIN_MINUTES,
        le=ETA_MAX_MINUTES,
        strict=True,
        description="Minutes until the pro expects to arrive.",
    )


class CheckInIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    arrival_code: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}$")] = Field(
        description="The 4 digits the customer gives the pro."
    )
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False, description="The pro's latitude.")
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False, description="The pro's longitude.")


class ProLocationIn(BaseModel):
    """One fix of the pro's device while on the way (#350). Numbers only: a string or a boolean
    is refused, not converted."""

    model_config = ConfigDict(extra="forbid")

    lat: float = Field(
        ge=-90, le=90, strict=True, allow_inf_nan=False, description="Latitude, in degrees."
    )
    lng: float = Field(
        ge=-180, le=180, strict=True, allow_inf_nan=False, description="Longitude, in degrees."
    )
    accuracy_m: float | None = Field(
        default=None,
        ge=0,
        le=ACCURACY_MAX_M,
        strict=True,
        allow_inf_nan=False,
        description="The fix's accuracy radius in meters; null or left out when unknown.",
    )
    heading_deg: float | None = Field(
        default=None,
        ge=0,
        le=360,
        strict=True,
        allow_inf_nan=False,
        description="Direction of travel, in degrees clockwise from north; null or left out "
        "when unknown.",
    )
    recorded_at: AwareDatetime = Field(
        description="When the device took the fix, with its UTC offset. Refused when too far "
        "from the server's time (ahead or behind)."
    )


class ProPosition(_Out):
    """Where the pro was at `updated_at` (#350)."""

    lat: float
    lng: float
    accuracy_m: float | None = Field(description="Accuracy radius in meters, when known.")
    heading_deg: float | None = Field(
        description="Direction of travel, in degrees clockwise from north, when known."
    )
    updated_at: datetime = Field(description="When the server received this position.")


class ProLocationOut(_Out):
    position: ProPosition | None = Field(
        description="The pro's latest position. null whenever there is none to show: the pro "
        "is not on the way (not yet, arrived, or the job moved on), has sent none yet, or "
        "the last one is too old."
    )


class JobRouteStep(_Out):
    """One stretch of the route on one street. No instruction text."""

    street_name: str | None = Field(description="The street's name; null on an unnamed road.")
    distance_m: float = Field(description="Meters driven on it.")
    duration_s: float = Field(description="Seconds it takes, as estimated.")


class JobRoute(_Out):
    """The pro's driving route to the job's address, as computed at `computed_at` (#351)."""

    geometry: list[tuple[float, float]] = Field(
        description="The line to draw, from the pro to the address: `[lng, lat]` pairs in "
        "order (GeoJSON's order), thinned to a few hundred points at most."
    )
    distance_m: float = Field(description="Meters left to drive.")
    duration_s: float = Field(description="Seconds left, as estimated when computed.")
    steps: list[JobRouteStep] = Field(
        description="The next streets of the route, in order: the first few dozen at most."
    )
    computed_at: datetime = Field(
        description="When the route was computed. The same route is answered for a short "
        "while, until the pro has moved away from where it starts."
    )


class JobRouteOut(_Out):
    route: JobRoute | None = Field(
        description="The pro's route to the job's address. null whenever there is none to "
        "show: the pro is not on the way (not yet, arrived, or the job moved on), has sent "
        "no position yet, the address cannot be placed on the map, no road leads there, or "
        "the route is being computed right now (ask again)."
    )


class LiveStage(StrEnum):
    """Where an ongoing job stands, for the lock screen (#596)."""

    ON_THE_WAY = "on_the_way"
    ARRIVED = "arrived"
    WORKING = "working"
    DONE_WAITING_CONFIRM = "done_waiting_confirm"


class JobLiveOut(_Out):
    """An ongoing job as the lock screen shows it (#596): no name, address, arrival code,
    amount or position, the same on both sides."""

    job_public_code: str = Field(description="The request's code, as lock screens show it.")
    stage: LiveStage = Field(
        description="on_the_way until the pro checks in, arrived until the work starts, "
        "working until the pro marks it done, done_waiting_confirm until the customer confirms."
    )
    eta_seconds: int | None = Field(
        ge=0,
        description="Seconds left to the job's address from the pro's latest position, never "
        "negative. null when unknown: not on the way, no route, or the position is too old.",
    )
    distance_meters: int | None = Field(
        ge=0, description="Meters of road left to the job's address; null when unknown, as above."
    )
    progress: float = Field(
        ge=0,
        le=1,
        description="0 to 1: on the way 0 to 0.5 by the road left of the trip, arrived 0.5, "
        "working 0.75, done 1.",
    )
    updated_at: datetime = Field(description="When this view was put together (server time).")


class LiveActivityTokenIn(BaseModel):
    """The push token of the Live Activity the customer's iPhone started for the job (#596),
    with the device's own Expo push token, so the API knows which device it is, and the build
    that started it, whose APNs topic its updates use (#597)."""

    model_config = ConfigDict(extra="forbid")

    expo_push_token: ExpoPushToken
    live_activity_token: str = Field(
        min_length=LIVE_ACTIVITY_TOKEN_MIN_LENGTH,
        max_length=LIVE_ACTIVITY_TOKEN_MAX_LENGTH,
        pattern=LIVE_ACTIVITY_TOKEN_PATTERN,
        description="ActivityKit's push token for this activity, as hex.",
    )
    app_variant: AppVariant = Field(
        description="The app build that started the activity (APP_VARIANT): the updates go "
        "to that build's bundle id."
    )


class JobPhotosIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: JobPhotoKind = Field(
        description="before: while on the way or working; after: while working."
    )
    upload_keys: list[Annotated[str, StringConstraints(min_length=1, max_length=256)]] = Field(
        min_length=1,
        description="Keys of the caller's own job_photo uploads (POST /v1/uploads), in the "
        "order to show them.",
    )
