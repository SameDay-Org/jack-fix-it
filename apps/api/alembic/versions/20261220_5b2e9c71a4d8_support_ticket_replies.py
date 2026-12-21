"""support ticket replies: staff answer a ticket by email (#775)

Revision ID: 5b2e9c71a4d8
Revises: dfcae630c074
Create Date: 2026-12-20 18:40:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5b2e9c71a4d8"
down_revision: str | Sequence[str] | None = "dfcae630c074"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REPLIES = "support_ticket_replies"
TICKETS = "support_tickets"


def upgrade() -> None:
    # Expand only: Railway runs this in the pre-deploy step while the previous API keeps
    # serving (and keeps serving if the new one fails). That version neither reads nor writes
    # the new table or the new column, and no column it knows changes. No foreign key cascades.
    op.create_table(
        REPLIES,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("staff_user_id", sa.Uuid(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("email_status", sa.String(length=32), nullable=False),
        sa.Column("send_attempts", sa.SmallInteger(), server_default="1", nullable=False),
        # The token of the current claim, moved by every claim (first send, retry, new attempt): an
        # outcome is recorded only while its own claim is still the current one.
        sa.Column("claim_seq", sa.Integer(), server_default="1", nullable=False),
        # When the current claim was made, by the clock at the claim's own statement: how long a
        # reply has been `sending` (a coarse clock: it never authorizes a dispatch).
        sa.Column(
            "claimed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.Uuid(), nullable=True),
        sa.Column("idempotency_fingerprint", sa.String(length=64), nullable=True),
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
            "char_length(body) BETWEEN 1 AND 2000",
            name=op.f("ck_support_ticket_replies_body_length"),
        ),
        sa.CheckConstraint(
            "body ~ '[^[:space:]]'", name=op.f("ck_support_ticket_replies_body_not_blank")
        ),
        sa.CheckConstraint(
            "email_status IN ('sending', 'sent', 'failed', 'unconfirmed')",
            name=op.f("ck_support_ticket_replies_email_status"),
        ),
        sa.CheckConstraint(
            "send_attempts >= 1", name=op.f("ck_support_ticket_replies_send_attempts_positive")
        ),
        sa.CheckConstraint(
            "claim_seq >= 1", name=op.f("ck_support_ticket_replies_claim_seq_positive")
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["support_tickets.id"],
            name=op.f("fk_support_ticket_replies_ticket_id_support_tickets"),
        ),
        sa.ForeignKeyConstraint(
            ["staff_user_id"],
            ["users.id"],
            name=op.f("fk_support_ticket_replies_staff_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_support_ticket_replies")),
    )
    # A ticket's thread, oldest first; also serves the ticket_id foreign key.
    op.create_index(
        "ix_support_ticket_replies_ticket_id_created_at", REPLIES, ["ticket_id", "created_at", "id"]
    )
    # A staff member's replies of the last day (the daily limit); also serves the
    # staff_user_id foreign key.
    op.create_index(
        "ix_support_ticket_replies_staff_user_id_created_at",
        REPLIES,
        ["staff_user_id", "created_at"],
    )
    # One reply per staff member and Idempotency-Key: two sends racing with one key write one.
    op.create_index(
        "uq_support_ticket_replies_staff_user_id_idempotency_key",
        REPLIES,
        ["staff_user_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    # The page language a visitor wrote the ticket in (the public form's locale), so a reply
    # goes out in it. NULL for every earlier ticket and for an app user's: their account has it.
    op.add_column(TICKETS, sa.Column("contact_locale", sa.String(length=8), nullable=True))


def downgrade() -> None:
    # Destructive: every reply goes with its table and the visitors' languages with the column
    # (the code before #775 never reads them). The table's constraints and indexes go with it.
    op.drop_column(TICKETS, "contact_locale")
    op.drop_table(REPLIES)
