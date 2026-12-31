"""audit_log: the order its rows were written in (#981)

Revision ID: c2f7a90d5e18
Revises: 0dbad79e854d
Create Date: 2026-12-31 12:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c2f7a90d5e18"
down_revision: str | Sequence[str] | None = "0dbad79e854d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "audit_log"
COLUMN = "written_order"
# app.modules.audit.models.WRITTEN_ORDER_SEQUENCE and WRITTEN_PLACE, spelled out: a migration
# never imports the app.
SEQUENCE = "audit_log_written_order_seq"
PLACE = "coalesce(written_order, 0)"
# Named by hand: the convention would name them by their first column.
BY_ORDER = "ix_audit_log_written_order"
BY_ACTOR = "ix_audit_log_actor_user_id_written_order"


def upgrade() -> None:
    # Expand only. The number is the database's own default, so every writer gives one without
    # knowing the column: the previous API and worker (serving during Railway's pre-deploy step)
    # and a row recorded by hand (docs/stripe-money.md).
    op.execute(sa.schema.CreateSequence(sa.Sequence(SEQUENCE)))
    # The column first and its default after, in two steps: in one, Postgres would number the
    # rows already there, in the order it finds them. They keep NULL: nobody noted their order.
    # No row is rewritten, and the append-only trigger is not touched.
    op.add_column(TABLE, sa.Column(COLUMN, sa.BigInteger(), nullable=True))
    op.alter_column(TABLE, COLUMN, server_default=sa.text(f"nextval('{SEQUENCE}'::regclass)"))
    # The admins' two lists: everyone's rows and one person's, last written first.
    op.create_index(BY_ORDER, TABLE, [sa.text(PLACE)], unique=False)
    op.create_index(BY_ACTOR, TABLE, ["actor_user_id", sa.text(PLACE)], unique=False)


def downgrade() -> None:
    # Loses the numbers given so far, and nothing else: the rows keep their times, which is how
    # the code before this migration orders them. After a later upgrade they are among the rows
    # with no number.
    op.drop_index(BY_ACTOR, table_name=TABLE)
    op.drop_index(BY_ORDER, table_name=TABLE)
    op.drop_column(TABLE, COLUMN)
    op.execute(sa.schema.DropSequence(sa.Sequence(SEQUENCE)))
