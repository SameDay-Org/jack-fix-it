"""profile_photo_copies: the privacy-safe copies of profile photos shown to the other party of a
job (#655)

Revision ID: eeaacc8b5d4e
Revises: 118f380c6946
Create Date: 2026-12-04 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "eeaacc8b5d4e"
down_revision: str | Sequence[str] | None = "118f380c6946"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "profile_photo_copies"


def upgrade() -> None:
    # Expand only: a new table. The previous API and worker (serving during Railway's
    # pre-deploy step) neither read nor write it; users.photo_key and pro_profiles.photo_key,
    # the originals, are untouched. The worker fills it (profile_photos.tasks).
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("file_key", sa.String(length=512), nullable=False),
        sa.Column("safe_key", sa.String(length=256), nullable=True),
        sa.Column("safe_status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("safe_content_type", sa.String(length=64), nullable=True),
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
            "safe_status IN ('pending', 'ready', 'failed')",
            name=op.f("ck_profile_photo_copies_media_safe_status"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f("fk_profile_photo_copies_owner_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_profile_photo_copies")),
        sa.UniqueConstraint("file_key", name=op.f("uq_profile_photo_copies_file_key")),
        sa.UniqueConstraint("safe_key", name=op.f("uq_profile_photo_copies_safe_key")),
    )
    op.create_index(op.f("ix_profile_photo_copies_owner_id"), TABLE, ["owner_id"])


def downgrade() -> None:
    # Drops the rows only: their files stay in storage under m/, unreferenced (delete them
    # first if wanted). A later upgrade starts with none, and the worker copies every photo
    # again.
    op.drop_index(op.f("ix_profile_photo_copies_owner_id"), table_name=TABLE)
    op.drop_table(TABLE)
