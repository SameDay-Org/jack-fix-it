"""pro fee override: one pro's platform fee, set apart from everyone else's (#715)

Revision ID: a8d4f27c9e13
Revises: 7c3d91e5a2b6
Create Date: 2026-12-22 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a8d4f27c9e13"
down_revision: str | Sequence[str] | None = "7c3d91e5a2b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROFILES = "pro_profiles"
CONSTRAINT = "ck_pro_profiles_fee_override_bps_range"


def upgrade() -> None:
    # Expand-only, safe while the old API still serves: nullable, no default, and the CHECK
    # accepts NULL; the old API never writes it. NULL is "no override" for every profile.
    op.add_column(PROFILES, sa.Column("fee_override_bps", sa.Integer(), nullable=True))
    # The basis-point domain (as quotes.take_rate_bps and payments.take_rate_bps), not a
    # policy: who may set which value is the staff route's rule, in code.
    op.create_check_constraint(op.f(CONSTRAINT), PROFILES, "fee_override_bps BETWEEN 0 AND 10000")


def downgrade() -> None:
    # Destructive: every override is lost, and each pro goes back to the tier or base rate on
    # their NEXT quote. A quote that already froze an override keeps its own take_rate_bps.
    op.drop_constraint(op.f(CONSTRAINT), PROFILES, type_="check")
    op.drop_column(PROFILES, "fee_override_bps")
