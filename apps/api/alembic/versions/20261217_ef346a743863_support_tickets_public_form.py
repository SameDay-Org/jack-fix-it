"""support_tickets: a visitor's ticket from the public support form (#643): no user, the role
visitor, and a contact name and email

Revision ID: ef346a743863
Revises: 43c2072b6e45
Create Date: 2026-12-17 11:08:51.521480

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "ef346a743863"
down_revision: str | Sequence[str] | None = "43c2072b6e45"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "support_tickets"
ROLE_CHECK = "ck_support_tickets_role"
# The new CHECKs, as the model names them (app/modules/support/models.py).
CHECKS = {
    "ck_support_tickets_visitor_has_no_user": "(user_id IS NULL) = (role = 'visitor')",
    "ck_support_tickets_visitor_has_contact": "(user_id IS NULL) = (contact_email IS NOT NULL)",
    "ck_support_tickets_contact_complete": "(contact_name IS NULL) = (contact_email IS NULL)",
    "ck_support_tickets_contact_name_length": (
        "char_length(contact_name) BETWEEN 1 AND 80 AND contact_name ~ '[^[:space:]]'"
    ),
    "ck_support_tickets_contact_email_form": (
        "char_length(contact_email) BETWEEN 3 AND 254 AND contact_email = lower(contact_email)"
    ),
}


def upgrade() -> None:
    # Expand only: Railway runs this in the pre-deploy step while the previous API keeps
    # serving. Its tickets have a user, the role customer or pro and no contact, which every
    # CHECK here accepts; the new columns are nullable and user_id only loses NOT NULL.
    op.add_column(TABLE, sa.Column("contact_name", sa.String(length=80), nullable=True))
    op.add_column(TABLE, sa.Column("contact_email", sa.String(length=254), nullable=True))
    op.alter_column(TABLE, "user_id", existing_type=sa.UUID(), nullable=True)
    op.drop_constraint(op.f(ROLE_CHECK), TABLE, type_="check")
    op.create_check_constraint(op.f(ROLE_CHECK), TABLE, "role IN ('customer', 'pro', 'visitor')")
    for name, condition in CHECKS.items():
        op.create_check_constraint(op.f(name), TABLE, condition)


def downgrade() -> None:
    # The previous schema cannot hold a visitor's ticket (no user), and dropping one would lose
    # a message the team still has to answer. Refused while any exists.
    bind = op.get_bind()
    held = bind.execute(
        sa.text("SELECT count(*) FROM support_tickets WHERE user_id IS NULL")
    ).scalar_one()
    if held:
        raise RuntimeError(
            f"{held} support tickets from the public form exist: the previous schema cannot "
            "hold them. Take a backup and settle them by hand before downgrading."
        )
    for name in reversed(CHECKS):
        op.drop_constraint(op.f(name), TABLE, type_="check")
    op.drop_constraint(op.f(ROLE_CHECK), TABLE, type_="check")
    op.create_check_constraint(op.f(ROLE_CHECK), TABLE, "role IN ('customer', 'pro')")
    op.alter_column(TABLE, "user_id", existing_type=sa.UUID(), nullable=False)
    op.drop_column(TABLE, "contact_email")
    op.drop_column(TABLE, "contact_name")
