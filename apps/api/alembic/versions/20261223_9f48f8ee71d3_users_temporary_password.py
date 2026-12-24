"""users: a temporary password an admin typed, changed at the first login (#856)

Revision ID: 9f48f8ee71d3
Revises: c5e8a1b94d27
Create Date: 2026-12-23 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9f48f8ee71d3"
down_revision: str | Sequence[str] | None = "c5e8a1b94d27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

USERS = "users"
CONSTRAINT = "ck_users_temp_password_together"


def upgrade() -> None:
    # Expand-only, safe while the old API still serves: it never writes either column, so each
    # of its rows gets false and NULL, which the CHECK accepts. A constant default on a new
    # column rewrites no row (Postgres 11+). Every existing account keeps its own password.
    op.add_column(
        USERS,
        sa.Column(
            "must_change_password", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.add_column(
        USERS, sa.Column("temp_password_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    # A temporary password always has its expiry, and only a temporary one has.
    op.create_check_constraint(
        op.f(CONSTRAINT), USERS, "must_change_password = (temp_password_expires_at IS NOT NULL)"
    )


def downgrade() -> None:
    # Destructive: the temporary state is lost. An account whose password was still the one an
    # admin typed keeps it as an ordinary password, with no forced change and no expiry.
    op.drop_constraint(op.f(CONSTRAINT), USERS, type_="check")
    op.drop_column(USERS, "temp_password_expires_at")
    op.drop_column(USERS, "must_change_password")
