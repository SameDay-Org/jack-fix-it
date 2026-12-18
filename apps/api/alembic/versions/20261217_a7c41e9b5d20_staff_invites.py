"""staff_invites: an admin's invitation of a BDC agent to the panel (#721)

Revision ID: a7c41e9b5d20
Revises: ef346a743863
Create Date: 2026-12-17 18:02:11.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7c41e9b5d20"
down_revision: str | Sequence[str] | None = "ef346a743863"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "staff_invites"


def upgrade() -> None:
    # Expand only: a new table the running API never reads, so Railway can run this in the
    # pre-deploy step while the previous API keeps serving.
    op.create_table(
        TABLE,
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "NOT (accepted_at IS NOT NULL AND revoked_at IS NOT NULL)",
            name=op.f("ck_staff_invites_one_end"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name=op.f("ck_staff_invites_expires_after_creation")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_staff_invites_user_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_staff_invites_created_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_staff_invites")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_staff_invites_token_hash")),
    )
    op.create_index(op.f("ix_staff_invites_user_id"), TABLE, ["user_id"], unique=False)
    op.create_index(op.f("ix_staff_invites_created_by"), TABLE, ["created_by"], unique=False)
    op.create_index(
        "uq_staff_invites_open_user",
        TABLE,
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("accepted_at IS NULL AND revoked_at IS NULL"),
    )


def downgrade() -> None:
    # Drops the table: every pending invite dies (its link answers invalid_invite). The invited
    # accounts stay, with a password nobody knows; an admin can reset it from the CLI.
    op.drop_table(TABLE)
