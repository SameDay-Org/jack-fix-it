"""A party's photo as the other side of their job sees it (Cesar, 2026-12-03): the customer of
a paid job sees their pro's profile photo, the pro their customer's ID photo (#250), on the job
and in its chat.

The feature service decides who may see it and reads the key of the photo's privacy-safe copy
(profile_photos.ProfilePhotoCopies, which never returns a deleted account's), then signs it
here: a presigned GET URL valid DOWNLOAD_URL_TTL_SECONDS. Only a safe copy's key is signed, an
opaque one with no user id (#655, Cesar 2026-12-04): a key outside the safe copies' prefix is
refused and logged, so an original (u/<user_id>/...) never reaches the other party. The storage
is reached only when there is a photo to sign.

The photo is optional, so it never fails a response: a storage that cannot sign it (no S3_*
configuration, settings botocore cannot build a client from, botocore refusing to sign) leaves
it out, logged at ERROR. The job views are also the
answers of actions that have already committed (On my way, check-in, Start, Job's done, the
customer's confirmation): a 500 there would report a change that happened as failed (the
Gatekeeper's round 1 on #655). Logged with the error's type only, never a key.
"""

import logging
from dataclasses import dataclass

from app.integrations.storage import PRESIGN_GET_ERRORS, StorageProvider
from app.modules.requests.media_copies import SAFE_KEY_PREFIX

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PartyPhotoSigner:
    storage: StorageProvider
    ttl_seconds: int

    def url(self, key: str | None) -> str | None:
        """The presigned GET URL of the safe copy `key`; None without a key, for a key outside
        the safe copies' prefix, or when the storage cannot sign it (both logged)."""
        if key is None:
            return None
        if not key.startswith(SAFE_KEY_PREFIX):
            logger.error("party_photo_key_refused")
            return None
        try:
            return self.storage().presign_get(key, self.ttl_seconds)
        except PRESIGN_GET_ERRORS as error:
            logger.error("party_photo_unsigned", extra={"error": type(error).__name__})
            return None
