import uuid
from typing import Final

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, IdTimestampsMixin
from app.modules.audit.types import SYSTEM_ACTIONS, AuditValue

WRITTEN_ORDER_SEQUENCE: Final = "audit_log_written_order_seq"
# A row's place in the order the log was written in, higher the later: its number, or 0 for a row
# from before the numbers (#981). What the indexes hold and AuditRepository.entries sorts by.
WRITTEN_PLACE: Final = "coalesce(written_order, 0)"


class AuditLog(IdTimestampsMixin, Base):
    """One staff action on money (#58, Vault round 1 B2; AuditService.record), one staff read
    of what only staff may see (#72, AuditService.record_read), or one staff action the BDC
    takes too (#274: a support ticket's status; AuditService.record_staff_action), one staff
    management action (#721: an admin's invite of an agent; AuditService.record), or one
    money action a job's own customer or pro took (#69: a cancel;
    AuditService.record_party_action), or one thing the system did on an event from outside,
    with no actor (#878: a person's email answer stored on a support ticket;
    AuditService.record_system_event, SYSTEM_ACTIONS only).
    Append-only: a trigger refuses UPDATE, DELETE and TRUNCATE. before/after hold ids,
    statuses, Stripe object ids and timestamps: never PII or secrets."""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_entity", "entity_type", "entity_id"),
        # One person's rows by time: an admin's read of their activity (#727), and the counts of
        # what they did today (#777, #795, #829).
        Index("ix_audit_log_actor_user_id_created_at", "actor_user_id", "created_at"),
        # Everyone's rows by time: the audit search (#727), and the day's emails (#818).
        Index("ix_audit_log_created_at", "created_at"),
        # The admins' two lists, last written first (#981): everyone's rows, and one person's.
        Index("ix_audit_log_written_order", text(WRITTEN_PLACE)),
        Index("ix_audit_log_actor_user_id_written_order", "actor_user_id", text(WRITTEN_PLACE)),
        # No action a person took is anonymous: only a system action's row may have no actor.
        CheckConstraint(
            "actor_user_id IS NOT NULL OR action IN ("
            + ", ".join(f"'{action.value}'" for action in sorted(SYSTEM_ACTIONS))
            + ")",
            name="actor_or_system_action",
        ),
    )

    # The account that acted (an admin, an agent where the action allows one, or a job's own
    # party): set for every action a person took. NULL only for a system action (the CHECK
    # above), which nobody took.
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    # What was done, as <entity>.<verb> (app.modules.audit.types.AuditAction).
    action: Mapped[str] = mapped_column(String(64))
    entity_type: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[uuid.UUID]
    before: Mapped[dict[str, AuditValue]] = mapped_column(JSONB)
    after: Mapped[dict[str, AuditValue]] = mapped_column(JSONB)
    # Why, in staff's own words (optional). It may hold a contact: AuditService.entries masks it
    # on a read ("Reasons" in apps/api/AGENTS.md).
    reason: Mapped[str | None] = mapped_column(Text)
    # The order the rows were written in (#981), which is the order of the changes they tell of:
    # one that waited for another's lock writes its row after the other's. The database gives it
    # to every row it inserts, whoever the writer: never set it. NULL for a row from before.
    written_order: Mapped[int | None] = mapped_column(
        BigInteger, server_default=text(f"nextval('{WRITTEN_ORDER_SEQUENCE}'::regclass)")
    )
