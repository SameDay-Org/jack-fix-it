"""support inbound email: a person's email answer on its ticket (#878)

Revision ID: e4b7a92d6c15
Revises: 9f48f8ee71d3
Create Date: 2026-12-23 22:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e4b7a92d6c15"
down_revision: str | Sequence[str] | None = "9f48f8ee71d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MESSAGES = "support_ticket_inbound_messages"
TICKETS = "support_tickets"
AUDIT = "audit_log"


def upgrade() -> None:
    # Expand only: Railway runs this in the pre-deploy step while the previous API keeps
    # serving (and keeps serving if the new one fails). That version neither reads nor writes
    # the new table or the new column, every audit row it writes has an actor (so it passes
    # the new CHECK), and no column it knows changes type. No foreign key cascades.
    #
    # The order is the locks': each table that API writes is taken by its strongest statement
    # first (support_tickets by ADD COLUMN, audit_log by DROP NOT NULL), the tickets before the
    # log, as its own requests take them. The other way round (the new table's foreign key
    # first, then the column) would raise a lock a request may be waiting behind: a deadlock.

    # What a person's email answer names its ticket by: NULL for every ticket until a staff
    # reply is sent with SUPPORT_INBOUND_ENABLED on.
    op.add_column(TICKETS, sa.Column("reply_token", sa.String(length=32), nullable=True))
    op.create_check_constraint(
        op.f("ck_support_tickets_reply_token_form"), TICKETS, "reply_token ~ '^[0-9a-f]{32}$'"
    )
    op.create_index(
        "uq_support_tickets_reply_token",
        TICKETS,
        ["reply_token"],
        unique=True,
        postgresql_where=sa.text("reply_token IS NOT NULL"),
    )
    op.create_table(
        MESSAGES,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        # The provider's id of the received email: one message per id.
        sa.Column("provider_email_id", sa.String(length=64), nullable=False),
        # The address the mail claims, unverified; and its text alone, cut to 10,000 characters:
        # NULL for a mail of files and no text (a photo sent alone).
        sa.Column("sender_email", sa.String(length=254), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("truncated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("attachment_count", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(body) BETWEEN 1 AND 10000",
            name=op.f("ck_support_ticket_inbound_messages_body_length"),
        ),
        sa.CheckConstraint(
            "body ~ '[^[:space:]]'",
            name=op.f("ck_support_ticket_inbound_messages_body_not_blank"),
        ),
        sa.CheckConstraint(
            "char_length(sender_email) >= 1",
            name=op.f("ck_support_ticket_inbound_messages_sender_email_not_empty"),
        ),
        sa.CheckConstraint(
            "char_length(provider_email_id) >= 1",
            name=op.f("ck_support_ticket_inbound_messages_provider_email_id_not_empty"),
        ),
        sa.CheckConstraint(
            "attachment_count >= 0",
            name=op.f("ck_support_ticket_inbound_messages_attachment_count_range"),
        ),
        sa.CheckConstraint(
            "body IS NOT NULL OR (attachment_count > 0 AND NOT truncated)",
            name=op.f("ck_support_ticket_inbound_messages_text_or_attachment"),
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["support_tickets.id"],
            name=op.f("fk_support_ticket_inbound_messages_ticket_id_support_tickets"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_support_ticket_inbound_messages")),
    )
    # A ticket's thread, oldest first; also serves the ticket_id foreign key.
    op.create_index(
        "ix_support_ticket_inbound_messages_ticket_id_created_at",
        MESSAGES,
        ["ticket_id", "created_at", "id"],
    )
    # One message per received email: two deliveries of one event store one.
    op.create_index(
        "uq_support_ticket_inbound_messages_provider_email_id",
        MESSAGES,
        ["provider_email_id"],
        unique=True,
    )
    # A system action's audit row has no actor; every other row keeps one. The CHECK reads the
    # table once under the lock the first statement took: a few rows per staff action, so short.
    op.alter_column(AUDIT, "actor_user_id", existing_type=sa.Uuid(), nullable=True)
    op.create_check_constraint(
        op.f("ck_audit_log_actor_or_system_action"),
        AUDIT,
        "actor_user_id IS NOT NULL OR action IN ('support_ticket.inbound_message')",
    )


def downgrade() -> None:
    # Destructive: every stored email answer goes with its table and every ticket's token with
    # its column (the code before #878 reads neither), and the audit rows of the stored answers,
    # which have no actor, are deleted so the column can refuse NULL again. audit_log is
    # append-only by a trigger: it is switched off for that one DELETE, inside this migration's
    # transaction, and on again before anything else.
    op.drop_index("uq_support_tickets_reply_token", table_name=TICKETS)
    op.drop_constraint(op.f("ck_support_tickets_reply_token_form"), TICKETS, type_="check")
    op.drop_column(TICKETS, "reply_token")
    op.drop_table(MESSAGES)
    op.drop_constraint(op.f("ck_audit_log_actor_or_system_action"), AUDIT, type_="check")
    op.execute("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only")
    op.execute("DELETE FROM audit_log WHERE actor_user_id IS NULL")
    op.execute("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only")
    op.alter_column(AUDIT, "actor_user_id", existing_type=sa.Uuid(), nullable=False)
