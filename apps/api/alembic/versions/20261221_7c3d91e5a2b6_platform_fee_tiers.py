"""platform fee tiers: per-pro fee tier table, the rate fixed on the quote (#611)

Revision ID: 7c3d91e5a2b6
Revises: 5b2e9c71a4d8
Create Date: 2026-12-21 12:00:00.000000

"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7c3d91e5a2b6"
down_revision: str | Sequence[str] | None = "5b2e9c71a4d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TIERS = "pro_fee_tiers"
QUOTES = "quotes"
SWITCH_KEY = "platform_fee_tiers_enabled"
TIERS_KEY = "platform_fee_tiers"
# Decision A (Foreman, delegated by Cesar, 2026-12-17). The base 15% is `platform_take_rate_bps`.
# Part 2 validates exactly these keys.
TIERS_VALUE = [
    {"min_jobs": 10, "min_rating_tenths": 45, "rate_bps": 1200},
    {"min_jobs": 25, "min_rating_tenths": 47, "rate_bps": 1000},
    {"min_jobs": 50, "min_rating_tenths": 48, "rate_bps": 800},
    {"min_jobs": 100, "min_rating_tenths": 49, "rate_bps": 500},
]


def upgrade() -> None:
    # Expand only: Railway runs this in the pre-deploy step while the previous API keeps
    # serving. That version never reads or writes the new table or column, and nothing it
    # writes can violate a new constraint: the column is nullable with no default and its CHECK
    # accepts NULL, so a quote it creates is stored with NULL (the payment then reads the
    # current take rate, as before).
    op.create_table(
        TIERS,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("pro_id", sa.Uuid(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("jobs_completed", sa.Integer(), nullable=False),
        sa.Column("rating_count", sa.Integer(), nullable=False),
        sa.Column("rating_tenths", sa.SmallInteger(), nullable=True),
        sa.Column("tier_rate_bps", sa.Integer(), nullable=True),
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
            "EXTRACT(DAY FROM period_start) = 1",
            name=op.f("ck_pro_fee_tiers_period_start_first_of_month"),
        ),
        sa.CheckConstraint(
            "jobs_completed >= 0", name=op.f("ck_pro_fee_tiers_jobs_completed_not_negative")
        ),
        sa.CheckConstraint(
            "rating_count >= 0", name=op.f("ck_pro_fee_tiers_rating_count_not_negative")
        ),
        sa.CheckConstraint(
            "rating_tenths BETWEEN 10 AND 50", name=op.f("ck_pro_fee_tiers_rating_tenths_range")
        ),
        sa.CheckConstraint(
            "(rating_tenths IS NULL) = (rating_count = 0)",
            name=op.f("ck_pro_fee_tiers_rating_matches_count"),
        ),
        sa.CheckConstraint(
            "tier_rate_bps BETWEEN 0 AND 10000", name=op.f("ck_pro_fee_tiers_tier_rate_bps_range")
        ),
        sa.ForeignKeyConstraint(
            ["pro_id"], ["pro_profiles.id"], name=op.f("fk_pro_fee_tiers_pro_id_pro_profiles")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pro_fee_tiers")),
        # One row per pro and month. Its index, led by pro_id, also serves the foreign key and
        # the "latest row of a pro" read.
        sa.UniqueConstraint("pro_id", "period_start", name=op.f("uq_pro_fee_tiers_pro_id")),
    )
    op.add_column(QUOTES, sa.Column("take_rate_bps", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_quotes_take_rate_bps_range"), QUOTES, "take_rate_bps BETWEEN 0 AND 10000"
    )
    # ON CONFLICT DO NOTHING: an admin's row is never overwritten. The switch is off: every pro
    # keeps paying the flat `platform_take_rate_bps` until Cesar turns it on.
    op.execute(
        sa.text(
            "INSERT INTO settings (key, value) VALUES (:switch, CAST(:off AS jsonb)), "
            "(:tiers, CAST(:table AS jsonb)) ON CONFLICT (key) DO NOTHING"
        ).bindparams(
            switch=SWITCH_KEY,
            off=json.dumps(False),
            tiers=TIERS_KEY,
            table=json.dumps(TIERS_VALUE),
        )
    )


def downgrade() -> None:
    # Destructive: the tier rows and every quote's frozen rate go with their table and column
    # (the code before #611 reads neither: a payment then reads the current take rate), and the
    # two seeded settings go with them, an admin's edit of them included.
    op.execute(
        sa.text("DELETE FROM settings WHERE key IN (:switch, :tiers)").bindparams(
            switch=SWITCH_KEY, tiers=TIERS_KEY
        )
    )
    op.drop_constraint(op.f("ck_quotes_take_rate_bps_range"), QUOTES, type_="check")
    op.drop_column(QUOTES, "take_rate_bps")
    op.drop_table(TIERS)
