"""support chats: a pro's live conversations with the team (#732)

Revision ID: dfcae630c074
Revises: a7c41e9b5d20
Create Date: 2026-12-20 10:14:27.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "dfcae630c074"
down_revision: str | Sequence[str] | None = "a7c41e9b5d20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHATS = "support_chats"
MESSAGES = "support_chat_messages"
READS = "support_chat_reads"


def upgrade() -> None:
    # The live support chat (#732): the three tables of the whole feature, so its later pieces
    # need no migration. Expand only: Railway runs this in the pre-deploy step while the
    # previous API keeps serving (and keeps serving if the new one fails). That version neither
    # reads nor writes these tables, and no table it knows changes. The status is varchar(32)
    # plus one named CHECK (ADR 0007). No foreign key cascades.
    op.create_table(
        CHATS,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("pro_user_id", sa.Uuid(), nullable=False),
        sa.Column("subject", sa.String(length=80), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="requested", nullable=False),
        sa.Column("assigned_agent_id", sa.Uuid(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_by_id", sa.Uuid(), nullable=True),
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
            "status IN ('requested', 'open', 'closed')", name=op.f("ck_support_chats_status")
        ),
        sa.CheckConstraint(
            "char_length(subject) BETWEEN 1 AND 80", name=op.f("ck_support_chats_subject_length")
        ),
        sa.CheckConstraint(
            "subject ~ '[^[:space:]]'", name=op.f("ck_support_chats_subject_not_blank")
        ),
        sa.CheckConstraint(
            "(assigned_agent_id IS NULL) = (accepted_at IS NULL)",
            name=op.f("ck_support_chats_assignment_complete"),
        ),
        sa.CheckConstraint(
            "status <> 'requested' OR (accepted_at IS NULL AND last_message_at IS NULL)",
            name=op.f("ck_support_chats_requested_unaccepted"),
        ),
        sa.CheckConstraint(
            "status <> 'open' OR accepted_at IS NOT NULL",
            name=op.f("ck_support_chats_open_accepted"),
        ),
        sa.CheckConstraint(
            "accepted_at IS NULL OR last_message_at IS NOT NULL",
            name=op.f("ck_support_chats_accepted_has_message"),
        ),
        sa.CheckConstraint(
            "(status = 'closed') = (closed_at IS NOT NULL)",
            name=op.f("ck_support_chats_closed_at_matches_status"),
        ),
        sa.CheckConstraint(
            "closed_by_id IS NULL OR status = 'closed'",
            name=op.f("ck_support_chats_closed_by_only_closed"),
        ),
        sa.ForeignKeyConstraint(
            ["pro_user_id"], ["users.id"], name=op.f("fk_support_chats_pro_user_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["assigned_agent_id"],
            ["users.id"],
            name=op.f("fk_support_chats_assigned_agent_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["closed_by_id"], ["users.id"], name=op.f("fk_support_chats_closed_by_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_support_chats")),
    )
    # The pro's list, newest first; also serves the pro_user_id foreign key.
    op.create_index(
        "ix_support_chats_pro_user_id_created_at", CHATS, ["pro_user_id", "created_at", "id"]
    )
    # One active chat per pro: two creates racing give one chat.
    op.create_index(
        "uq_support_chats_pro_user_id_active",
        CHATS,
        ["pro_user_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('requested', 'open')"),
    )
    # The team's inbox, one group per status: requested by age, open by its latest message,
    # closed by when it closed.
    op.create_index("ix_support_chats_status_created_at", CHATS, ["status", "created_at", "id"])
    op.create_index(
        "ix_support_chats_status_last_message_at", CHATS, ["status", "last_message_at", "id"]
    )
    op.create_index("ix_support_chats_status_closed_at", CHATS, ["status", "closed_at", "id"])
    op.create_index(op.f("ix_support_chats_assigned_agent_id"), CHATS, ["assigned_agent_id"])
    op.create_index(op.f("ix_support_chats_closed_by_id"), CHATS, ["closed_by_id"])

    op.create_table(
        MESSAGES,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("chat_id", sa.Uuid(), nullable=False),
        sa.Column("sender_id", sa.Uuid(), nullable=False),
        sa.Column("from_staff", sa.Boolean(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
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
            name=op.f("ck_support_chat_messages_body_length"),
        ),
        sa.CheckConstraint(
            "body ~ '[^[:space:]]'", name=op.f("ck_support_chat_messages_body_not_blank")
        ),
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["support_chats.id"],
            name=op.f("fk_support_chat_messages_chat_id_support_chats"),
        ),
        sa.ForeignKeyConstraint(
            ["sender_id"], ["users.id"], name=op.f("fk_support_chat_messages_sender_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_support_chat_messages")),
    )
    # The thread, both cursors and the unread counts; also serves the chat_id foreign key.
    op.create_index(
        "ix_support_chat_messages_chat_id_created_at", MESSAGES, ["chat_id", "created_at", "id"]
    )
    op.create_index(op.f("ix_support_chat_messages_sender_id"), MESSAGES, ["sender_id"])

    op.create_table(
        READS,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("chat_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("last_read_message_id", sa.Uuid(), nullable=False),
        sa.Column("last_read_message_at", sa.DateTime(timezone=True), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["support_chats.id"],
            name=op.f("fk_support_chat_reads_chat_id_support_chats"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_support_chat_reads_user_id_users")
        ),
        # Named by hand: the convention's name, with the referred table in full, is 64
        # characters, one more than Postgres keeps.
        sa.ForeignKeyConstraint(
            ["last_read_message_id"],
            ["support_chat_messages.id"],
            name=op.f("fk_support_chat_reads_last_read_message_id_messages"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_support_chat_reads")),
        # Its index also serves the chat_id foreign key.
        sa.UniqueConstraint("chat_id", "user_id", name=op.f("uq_support_chat_reads_chat_id")),
    )
    op.create_index(op.f("ix_support_chat_reads_user_id"), READS, ["user_id"])
    op.create_index(
        op.f("ix_support_chat_reads_last_read_message_id"), READS, ["last_read_message_id"]
    )


def downgrade() -> None:
    # Destructive: every conversation goes with its tables (the code before #732 never reads
    # them). Children first: the read markers point at messages, and both at chats. Each
    # table's constraints and indexes go with it.
    op.drop_table(READS)
    op.drop_table(MESSAGES)
    op.drop_table(CHATS)
