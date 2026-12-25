import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse
from app.integrations.storage import Storage, get_storage
from app.middleware import NoStoreRoute
from app.modules.auth.permissions import ProUser
from app.modules.categories.service import CategoryService
from app.modules.dispatch.kicks import RedispatchKick
from app.modules.pros.documents import ProDocumentService
from app.modules.pros.fee_override import (
    FEE_OVERRIDE_MAX_BPS,
    FEE_OVERRIDE_MIN_BPS,
    FEE_OVERRIDE_REASON_MAX_LENGTH,
    FEE_OVERRIDE_REASON_MIN_LENGTH,
    FEE_OVERRIDE_STEP_BPS,
)
from app.modules.pros.fee_override_service import ProFeeOverrideService
from app.modules.pros.models import REVIEW_REASON_MAX_LENGTH, ProVerificationStatus
from app.modules.pros.review import ProReviewConfig, ProReviewService
from app.modules.pros.schemas import (
    DocumentOut,
    DocumentsOut,
    DocumentSubmission,
    ProFeeOverrideIn,
    ProFeeOverrideOut,
    ProProfileOut,
    ProProfileUpdate,
    ProReviewIn,
    StaffDocumentReviewOut,
    StaffProDecisionOut,
    StaffProOut,
    StaffProPage,
)
from app.modules.pros.service import ProProfileConfig, ProProfileService
from app.modules.service_areas.service import ServiceAreaService
from app.modules.staff.permissions import (
    ProDecisionStaff,
    ProDocumentStaff,
    ProFeeStaff,
    ProReviewStaff,
)
from app.queue import JobQueue, get_job_queue

router = APIRouter(prefix="/pros", tags=["pros"])
# The BDC and admins review the pros in the panel (#41). No HTTP cache may keep an answer:
# they carry document URLs and decisions.
staff_router = APIRouter(prefix="/admin/pros", tags=["pros"], route_class=NoStoreRoute)


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


def get_redispatch_kick(
    queue: Annotated[JobQueue, Depends(get_job_queue)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> RedispatchKick:
    """The re-dispatch kick after a change that may make a pro eligible (#478)."""
    return RedispatchKick(queue, settings.job_enqueue_timeout_seconds)


def get_pro_profile_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: Annotated[Storage, Depends(get_storage)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    kick: Annotated[RedispatchKick, Depends(get_redispatch_kick)],
) -> ProProfileService:
    return ProProfileService(
        session,
        CategoryService(session),
        ServiceAreaService(session),
        storage,
        ProProfileConfig.from_settings(settings),
        kick,
    )


_ACCESS: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
    status.HTTP_403_FORBIDDEN: _error("forbidden: only pros have a pro profile."),
}


@router.get("/me", response_model=ProProfileOut, summary="Get my pro profile", responses=_ACCESS)
async def get_my_profile(
    user: ProUser, profiles: Annotated[ProProfileService, Depends(get_pro_profile_service)]
) -> ProProfileOut:
    """The caller's own profile, with a presigned URL for the photo. The first call creates an
    empty profile, pending verification."""
    return await profiles.get_own(user)


@router.patch(
    "/me",
    response_model=ProProfileOut,
    summary="Edit my pro profile",
    responses={
        **_ACCESS,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "invalid_media: photo_key is not the caller's own profile_photo upload; "
            "invalid_category / invalid_service_area: an unknown or inactive id; "
            "validation_error: any other invalid field (duplicates or too many ids, bio length, "
            "years out of range, fields the platform sets such as verification_status)."
        ),
    },
)
async def update_my_profile(
    data: ProProfileUpdate,
    user: ProUser,
    profiles: Annotated[ProProfileService, Depends(get_pro_profile_service)],
) -> ProProfileOut:
    """Changes only the fields sent, in one transaction. category_ids and service_area_ids
    replace the whole set. Upload the photo first (POST /v1/uploads, purpose profile_photo)."""
    return await profiles.update_own(user, data)


def get_document_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: Annotated[Storage, Depends(get_storage)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ProDocumentService:
    return ProDocumentService(
        session, CategoryService(session), storage, settings.download_url_ttl_seconds
    )


@router.post(
    "/me/documents",
    status_code=status.HTTP_201_CREATED,
    response_model=DocumentOut,
    summary="Submit a verification document",
    responses={
        **_ACCESS,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "invalid_media: file_key is not the caller's own pro_document upload, or is "
            "already a document; validation_error: an unknown type, an expiry date in the "
            "past, or a field the review sets (status, rejection_reason, reviewed_by...)."
        ),
    },
)
async def submit_document(
    data: DocumentSubmission,
    user: ProUser,
    documents: Annotated[ProDocumentService, Depends(get_document_service)],
) -> DocumentOut:
    """Submits a photo ID, insurance, a license or an optional criminal background check for
    review. Upload the file first (POST /v1/uploads, purpose pro_document). A pending document
    of the same type is replaced (superseded); reviewed ones stay as history."""
    return await documents.submit(user, data)


@router.get(
    "/me/documents",
    response_model=DocumentsOut,
    summary="My verification documents",
    responses=_ACCESS,
)
async def list_my_documents(
    user: ProUser,
    documents: Annotated[ProDocumentService, Depends(get_document_service)],
) -> DocumentsOut:
    """The latest document of each type with presigned URLs, older reviewed ones, the types
    required (ID and insurance; a license when one of the pro's categories requires it; never
    the optional background check) and the ones still missing."""
    return await documents.list_own(user)


def get_pro_review_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: Annotated[Storage, Depends(get_storage)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    kick: Annotated[RedispatchKick, Depends(get_redispatch_kick)],
) -> ProReviewService:
    return ProReviewService(
        session,
        CategoryService(session),
        ServiceAreaService(session),
        storage,
        ProReviewConfig.from_settings(settings),
        kick,
    )


Reviews = Annotated[ProReviewService, Depends(get_pro_review_service)]
_INVALID_TOKEN = _error("invalid_token: missing, invalid or expired token.")


# No staff member changes their own pro profile (#724): every staff route that changes one
# says it.
_OWN_PROFILE = "own_pro_profile_not_allowed: the pro profile is the caller's own (an admin's too)."


def _staff_access(permissions: str, *also: str) -> dict[int | str, dict[str, Any]]:
    """The 401 and 403 of a staff route that asks for `permissions`; `also`: its other 403s."""
    return {
        status.HTTP_401_UNAUTHORIZED: _INVALID_TOKEN,
        status.HTTP_403_FORBIDDEN: _error(
            " ".join(
                (
                    "forbidden: only agents and admins.",
                    f"permission_required: an agent without {permissions}.",
                    *also,
                )
            )
        ),
    }


_PRO_NOT_FOUND = _error("pro_not_found: no pro profile with this id.")
_REVIEW_BODY = (
    "validation_error: an unknown decision, rejected without a reason, approved with one, a "
    f"reason empty, blank or longer than {REVIEW_REASON_MAX_LENGTH} characters, another "
    "field, or an id that is not a UUID."
)


@staff_router.get(
    "",
    response_model=StaffProPage,
    summary="List pros by verification status (staff)",
    responses={
        **_staff_access("approve_pros or review_documents"),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: an unknown status, a bad cursor or limit."
        ),
    },
)
async def staff_list_pros(
    user: ProReviewStaff,
    reviews: Reviews,
    status_filter: Annotated[
        ProVerificationStatus,
        Query(alias="status", description="Only pros in this verification status."),
    ] = ProVerificationStatus.PENDING,
    limit: Annotated[int | None, Query(gt=0, description="Page size; capped.")] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> StaffProPage:
    """The pros in one verification status (pending when left out), newest profile first, for
    admins and the agents with approve_pros or review_documents: first name and last initial,
    categories, how many ZIPs they serve and their documents by status, plus how many pros each
    status has. Pending, the work to do, leaves out pros who deleted their account, in its
    items and its count; approved and rejected keep them (`pro_deleted`). Never an email, a
    phone, a last name or an address."""
    return await reviews.staff_list(status=status_filter, limit=limit, cursor=cursor)


@staff_router.get(
    "/{pro_id}",
    response_model=StaffProOut,
    summary="Read a pro for review (staff)",
    responses={
        **_staff_access("approve_pros or review_documents"),
        status.HTTP_404_NOT_FOUND: _PRO_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: a pro_id that is not a UUID."
        ),
    },
)
async def staff_get_pro(pro_id: uuid.UUID, user: ProReviewStaff, reviews: Reviews) -> StaffProOut:
    """One pro: the profile with the legal name (to match the ID document), the documents with
    short-lived presigned URLs, the types required and missing, and what an approval still
    needs. Every read is recorded in the audit log with the staff member who made it."""
    return await reviews.staff_get(user, pro_id)


@staff_router.post(
    "/{pro_id}/documents/{document_id}/review",
    response_model=StaffDocumentReviewOut,
    summary="Approve or reject a pro's document (staff)",
    responses={
        **_staff_access("review_documents", _OWN_PROFILE),
        status.HTTP_404_NOT_FOUND: _error(
            "document_not_found: this pro has no document with this id."
        ),
        status.HTTP_409_CONFLICT: _error(
            "document_not_pending: the document has another decision already, or was replaced "
            "by a newer submission."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(_REVIEW_BODY),
    },
)
async def staff_review_document(
    pro_id: uuid.UUID,
    document_id: uuid.UUID,
    data: ProReviewIn,
    user: ProDocumentStaff,
    reviews: Reviews,
) -> StaffDocumentReviewOut:
    """Reviews a pending document. A rejection needs a reason, which the pro reads. The same
    decision again answers the document as first decided and changes nothing. Nobody reviews
    the documents of their own pro profile. Each review is recorded in the audit log with the
    staff member who made it."""
    return await reviews.review_document(user, pro_id, document_id, data)


@staff_router.post(
    "/{pro_id}/decision",
    response_model=StaffProDecisionOut,
    summary="Approve or reject a pro (staff)",
    responses={
        **_staff_access("approve_pros", _OWN_PROFILE),
        status.HTTP_404_NOT_FOUND: _PRO_NOT_FOUND,
        status.HTTP_409_CONFLICT: _error(
            "pro_deleted: the pro deleted their account; their profile is never decided "
            "again, whatever its status, the same decision again included."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "pro_not_approvable: an approval while a required document type has no approved, "
            "non-expired document, or the pro has no category or no service area; the message "
            f"lists what is missing. {_REVIEW_BODY}"
        ),
    },
)
async def staff_decide_pro(
    pro_id: uuid.UUID, data: ProReviewIn, user: ProDecisionStaff, reviews: Reviews
) -> StaffProDecisionOut:
    """Approves or rejects the profile. Only an approved pro (with payouts enabled) receives
    requests. A rejection needs a reason, which the pro reads in GET /v1/pros/me; a rejected
    pro can be approved later. The same decision again changes nothing. Nobody decides on
    their own pro profile. Each decision is recorded in the audit log with the staff member
    who made it."""
    return await reviews.decide(user, pro_id, data)


def get_fee_override_service(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ProFeeOverrideService:
    return ProFeeOverrideService(session)


@staff_router.post(
    "/{pro_id}/fee-override",
    response_model=ProFeeOverrideOut,
    summary="Set or clear a pro's platform fee override (staff)",
    responses={
        status.HTTP_401_UNAUTHORIZED: _INVALID_TOKEN,
        status.HTTP_403_FORBIDDEN: _error(
            "forbidden: only agents and admins, as their account is now. "
            "permission_required: an agent without edit_pro_fee. "
            f"{_OWN_PROFILE} "
            "fee_override_not_allowed: the caller's role may not make this change: the value "
            "is outside what the role sets, or the stored override is outside what the role "
            "may change or clear."
        ),
        status.HTTP_404_NOT_FOUND: _PRO_NOT_FOUND,
        status.HTTP_409_CONFLICT: _error(
            "pro_deleted: the pro deleted their account; their override is never changed "
            "again, the same value again included."
        ),
        status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
            "validation_error: fee_override_bps missing, not a whole number or null, outside "
            f"{FEE_OVERRIDE_MIN_BPS} to {FEE_OVERRIDE_MAX_BPS} or not a multiple of "
            f"{FEE_OVERRIDE_STEP_BPS}; a reason missing, or shorter than "
            f"{FEE_OVERRIDE_REASON_MIN_LENGTH} or longer than {FEE_OVERRIDE_REASON_MAX_LENGTH} "
            "characters once its contact details are masked; another field; an id that is "
            "not a UUID."
        ),
    },
)
async def staff_set_fee_override(
    pro_id: uuid.UUID,
    data: ProFeeOverrideIn,
    user: ProFeeStaff,
    overrides: Annotated[ProFeeOverrideService, Depends(get_fee_override_service)],
) -> ProFeeOverrideOut:
    """Sets, changes or clears (null) the platform fee of one pro, in basis points. It comes
    before the pro's tier and the default rate, and applies to quotes created after the
    change: a quote already made keeps the rate it was created with. Each role has its own
    range, and an agent changes or clears only an override inside theirs. Nobody changes
    the fee of their own pro profile. The same value again changes nothing. Each change is
    recorded in the audit log with the staff member, the old and the new rate and the
    reason. Nobody is notified, and no answer to the pro says that staff changed their fee: a
    quote sent with the rate they were shown before is refused with the new one (409
    `fee_rate_changed`)."""
    return await overrides.set(user, pro_id, data)
