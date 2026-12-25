"""support_tickets: how far the writer has read the team's answers (#783)

Revision ID: b8d41f6a7c90
Revises: e4b7a92d6c15
Create Date: 2026-12-24 21:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8d41f6a7c90"
down_revision: str | Sequence[str] | None = "e4b7a92d6c15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The app shows a ticket's writer the team's answers, with a dot while one is unread (#783).
    # One nullable column: a ticket has one writer, so no table of markers. NULL: never marked, so
    # every answer there is counts as unread. Expand only: no default, no rewrite of the table, and
    # the previous API, which never names the column, keeps working.
    op.add_column(
        "support_tickets",
        sa.Column("user_last_read_reply_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("support_tickets", "user_last_read_reply_at")
