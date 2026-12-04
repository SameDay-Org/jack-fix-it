"""A party's photo as the other side of their job sees it (Cesar, 2026-12-03): the customer of
a paid job sees their pro's profile photo, the pro their customer's ID photo (#250), on the job
and in its chat.

The feature service decides who may see it and reads the key (ProService.photo_keys,
UserService.photo_keys, which never return a deleted account's), then signs it here as
UserOut.photo and ProProfileOut.photo are: a presigned GET URL of the stored upload, valid
DOWNLOAD_URL_TTL_SECONDS. The storage is reached only when there is a photo to sign.
"""

from dataclasses import dataclass

from app.integrations.storage import StorageProvider


@dataclass(frozen=True)
class PartyPhotoSigner:
    storage: StorageProvider
    ttl_seconds: int

    def url(self, key: str | None) -> str | None:
        """The presigned GET URL of `key`; None without a key."""
        if key is None:
            return None
        return self.storage().presign_get(key, self.ttl_seconds)
