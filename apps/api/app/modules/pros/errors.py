from app.errors import AppError, ConflictError, ForbiddenError, NotFoundError


class InvalidProfileError(AppError):
    """A list with duplicates or more entries than the settings allow."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."


class InvalidMediaError(AppError):
    """The photo key is not the caller's own profile_photo upload; never says which check."""

    status_code = 422
    code = "invalid_media"
    message = "The attached media is invalid."


class InvalidCategoryError(AppError):
    status_code = 422
    code = "invalid_category"
    message = "The category is not available."


class InvalidServiceAreaError(AppError):
    status_code = 422
    code = "invalid_service_area"
    message = "The service area is not available."


class InvalidDocumentError(AppError):
    """A value the schema cannot check alone, such as an expiry date in the past."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."


class InvalidProListError(AppError):
    """What the schema cannot check alone in the staff list (#41): a bad cursor."""

    status_code = 422
    code = "validation_error"
    message = "The request is invalid."


class ProNotFoundError(NotFoundError):
    """No pro profile with this id (the staff routes, #41)."""

    code = "pro_not_found"
    message = "Pro not found."


class ProDocumentNotFoundError(NotFoundError):
    """No document with this id among this pro's (the staff routes, #41)."""

    code = "document_not_found"
    message = "Document not found."


class DocumentNotPendingError(ConflictError):
    """Only a pending document is reviewed: this one has another decision already, or was
    replaced by a newer submission (#41)."""

    code = "document_not_pending"
    message = "Only a pending document can be reviewed."


class ProDeletedError(ConflictError):
    """The pro deleted their account (#97): their profile is never decided again, whatever
    its status (#607)."""

    code = "pro_deleted"
    message = "This pro deleted their account: there is nothing to review."


class FeeOverrideNotAllowedError(ForbiddenError):
    """The caller's role may not make this change to the pro's fee override (#716): the value
    is outside what the role sets, or the stored one is outside what it may change or clear."""

    code = "fee_override_not_allowed"
    message = "Your role cannot make this change to the platform fee."


class OwnProProfileError(ForbiddenError):
    """The pro profile is the caller's own (#724). A pro who became staff keeps it, and someone
    else on the team decides on it, reviews its documents and sets its fee: an admin's too."""

    code = "own_pro_profile_not_allowed"
    message = "This is your own pro profile: someone else on the team has to do this."


class ProNotApprovableError(AppError):
    """The profile does not meet what an approval requires (#41). The message lists what is
    missing in fixed words (the blocker kinds and document types): nothing the pro wrote."""

    status_code = 422
    code = "pro_not_approvable"
    message = "The pro cannot be approved yet."
