"""audit_log: indexes by actor and time, and by time (#727, #795)

Revision ID: 175a34e684e9
Revises: e4b7a92d6c15
Create Date: 2026-12-23 23:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "175a34e684e9"
down_revision: str | Sequence[str] | None = "e4b7a92d6c15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "audit_log"
# Named by hand: the convention names an index by its first column alone, and
# ix_audit_log_actor_user_id exists.
BY_ACTOR = "ix_audit_log_actor_user_id_created_at"
BY_TIME = "ix_audit_log_created_at"


def upgrade() -> None:
    # The admins' reads of the log are newest first: one staff member's rows, or everyone's
    # (#727). The home board and the support replies' daily caps count a day's rows (#795,
    # #818, #829). Without these, each reads every row the person, or the team, ever wrote.
    # Expand only: two new indexes, nothing else changes, and the previous API keeps working.
    # ix_audit_log_actor_user_id stays: the new index covers it, but dropping it is no expansion.
    op.create_index(BY_ACTOR, TABLE, ["actor_user_id", "created_at"], unique=False)
    op.create_index(BY_TIME, TABLE, ["created_at"], unique=False)


def downgrade() -> None:
    op.drop_index(BY_TIME, table_name=TABLE)
    op.drop_index(BY_ACTOR, table_name=TABLE)
