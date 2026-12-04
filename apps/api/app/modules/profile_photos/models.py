import uuid

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, IdTimestampsMixin, str_enum
from app.modules.media.safe_status import MediaSafeStatus


class ProfilePhotoCopy(IdTimestampsMixin, Base):
    """The privacy-safe copy of a photo the other party of a job is shown (#655): a pro's
    profile photo, or a customer's ID photo (#250). The original's key names its owner
    (u/<user_id>/profile_photo/...); the copy, made by the request media's copier (#173), is
    under an opaque key derived from this row's id (m/<32 hex><ext>), metadata stripped.

    One row per photo key. The photo's owner is still shown the original (UserOut.photo,
    ProProfileOut.photo): expand only, the originals stay where they are."""

    __tablename__ = "profile_photo_copies"

    # Whose photo: the account deletion (#97) erases their copies.
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    # The original upload's key, as users.photo_key or pro_profiles.photo_key holds it.
    file_key: Mapped[str] = mapped_column(String(512), unique=True)
    safe_key: Mapped[str | None] = mapped_column(String(256), unique=True)
    safe_status: Mapped[MediaSafeStatus] = mapped_column(
        str_enum(MediaSafeStatus, "media_safe_status"),
        server_default=MediaSafeStatus.PENDING.value,
    )
    safe_content_type: Mapped[str | None] = mapped_column(String(64))
