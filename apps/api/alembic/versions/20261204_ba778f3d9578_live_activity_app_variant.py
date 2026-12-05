"""live_activity_tokens.app_variant: the app build that started each Live Activity, whose APNs
topic its updates use (#597)

Revision ID: ba778f3d9578
Revises: eeaacc8b5d4e
Create Date: 2026-12-04 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "ba778f3d9578"
down_revision: str | Sequence[str] | None = "eeaacc8b5d4e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "live_activity_tokens"


def upgrade() -> None:
    # Expand only: a nullable column. The previous API (serving during Railway's pre-deploy
    # step) keeps tokens without it, which the CHECK allows (NULL); the new worker sends
    # nothing to such a token until the app sends it again with its build.
    op.add_column(TABLE, sa.Column("app_variant", sa.String(length=32), nullable=True))
    op.create_check_constraint(
        op.f("ck_live_activity_tokens_app_variant"),
        TABLE,
        "app_variant IN ('development', 'preview', 'production')",
    )


def downgrade() -> None:
    # Drops each token's build: the tokens stay, and get no update until it is sent again.
    op.drop_constraint(op.f("ck_live_activity_tokens_app_variant"), TABLE, type_="check")
    op.drop_column(TABLE, "app_variant")
