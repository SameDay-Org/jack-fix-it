"""staff permissions: what a BDC agent may do in the panel (#723)

Revision ID: c5e8a1b94d27
Revises: a8d4f27c9e13
Create Date: 2026-12-23 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c5e8a1b94d27"
down_revision: str | Sequence[str] | None = "a8d4f27c9e13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "staff_permissions"
# The permissions a staff member can hold (app.modules.staff.types.Permission) and what an
# agent that existed before this migration gets: everything except the two that move money or
# decide a dispute. A copy, not an import: a migration is a snapshot of its day.
PERMISSIONS = (
    "approve_pros",
    "review_documents",
    "resolve_disputes",
    "financial_actions",
    "edit_pro_fee",
    "manage_requests",
    "support_chat",
)
DEFAULTS = (
    "approve_pros",
    "review_documents",
    "edit_pro_fee",
    "manage_requests",
    "support_chat",
)


def upgrade() -> None:
    # Expand-only: a new table the running API neither reads nor writes. A row is a grant.
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("permission", sa.String(length=32), nullable=False),
        sa.Column("granted_by", sa.Uuid(), nullable=True),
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
            "permission IN (" + ", ".join(f"'{name}'" for name in PERMISSIONS) + ")",
            name=op.f("ck_staff_permissions_permission"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_staff_permissions_user_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["granted_by"], ["users.id"], name=op.f("fk_staff_permissions_granted_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_staff_permissions")),
        sa.UniqueConstraint("user_id", "permission", name=op.f("uq_staff_permissions_user_id")),
    )
    op.create_index(op.f("ix_staff_permissions_user_id"), TABLE, ["user_id"])
    # Every agent that exists gets the defaults (any status: a suspended agent keeps theirs for
    # when an admin reactivates them). Admins need no row: they have every permission.
    values = ", ".join(f"('{name}')" for name in DEFAULTS)
    op.execute(
        f"INSERT INTO {TABLE} (user_id, permission) "  # noqa: S608 - constants, no input
        f"SELECT u.id, d.permission FROM users u CROSS JOIN (VALUES {values}) AS d(permission) "
        "WHERE u.role = 'agent'"
    )


def downgrade() -> None:
    # Destructive: every grant is lost, the toggles an admin made included. The table is not
    # read by the code before this migration, so nothing there changes. An upgrade after it gives
    # every agent the defaults again, also those that an admin had taken away: the
    # `staff.set_permission` rows of the audit log say which, and an admin takes them away again
    # before the panel is used (#871).
    op.drop_index(op.f("ix_staff_permissions_user_id"), table_name=TABLE)
    op.drop_table(TABLE)
