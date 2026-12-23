import uuid
from datetime import datetime

from sqlalchemy import CHAR, CheckConstraint, DateTime, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, IdTimestampsMixin, str_enum
from app.modules.staff.types import Permission

# One open invite per agent (#721): the index decides between two sends racing for one agent.
OPEN_INVITE_INDEX = "uq_staff_invites_open_user"


class StaffInvite(IdTimestampsMixin, Base):
    """An admin's invitation of a BDC agent to the panel (#721): a one-time link that lets the
    agent choose their password. The raw token is never stored, only its SHA-256 hex digest, as
    a refresh token's. No personal data lives here: the invited account is `user_id`.

    An invite is open until it is accepted (`accepted_at`) or replaced by a re-send
    (`revoked_at`); it also stops working at `expires_at`. Writers lock the agent's users row
    first, then the invite rows.
    """

    __tablename__ = "staff_invites"
    __table_args__ = (
        CheckConstraint("NOT (accepted_at IS NOT NULL AND revoked_at IS NOT NULL)", name="one_end"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        Index(
            OPEN_INVITE_INDEX,
            "user_id",
            unique=True,
            postgresql_where=text("accepted_at IS NULL AND revoked_at IS NULL"),
        ),
    )

    # The invited agent, and the admin who sent the invite.
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(CHAR(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StaffPermission(IdTimestampsMixin, Base):
    """One permission an agent has (#723): the row IS the grant, and taking it away deletes it
    (the audit log keeps the history). An admin has every permission and needs no row. Read from
    the database on every use, never cached. No personal data lives here."""

    __tablename__ = "staff_permissions"
    __table_args__ = (UniqueConstraint("user_id", "permission"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    permission: Mapped[Permission] = mapped_column(str_enum(Permission, "permission"))
    # The admin who turned it on; NULL for a default (a new agent's, or the migration's).
    granted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
