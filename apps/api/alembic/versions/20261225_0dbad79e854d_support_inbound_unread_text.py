"""support_ticket_inbound_messages: a mail that was cut before any text that shows (#916)

Revision ID: 0dbad79e854d
Revises: 175a34e684e9
Create Date: 2026-12-25 23:50:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0dbad79e854d"
down_revision: str | Sequence[str] | None = "175a34e684e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "support_ticket_inbound_messages"
NAME = "ck_support_ticket_inbound_messages_text_or_attachment"
# No text is a photo sent alone, read to its end.
BEFORE = "body IS NOT NULL OR (attachment_count > 0 AND NOT truncated)"
# Or a mail that a limit cut before anything in it showed, with files or without: `truncated`.
AFTER = "body IS NOT NULL OR attachment_count > 0 OR truncated"


def upgrade() -> None:
    # Only a part of a mail is read (the api's event loop waits for it). When nothing shows in that
    # part, the answer may be in the rest: the row says that the text was cut, and has no text,
    # which the CHECK refused. Expand only: every row there is passes the new CHECK, and so does
    # all that the previous API writes. (Both statements lock the table for an instant, and the
    # second reads its rows once: there is none before SUPPORT_INBOUND_ENABLED is on.)
    op.drop_constraint(op.f(NAME), TABLE, type_="check")
    op.create_check_constraint(op.f(NAME), TABLE, AFTER)


def downgrade() -> None:
    # NOT VALID: the rows without text that were cut stay as they are, and are still served. The
    # previous API writes none.
    op.drop_constraint(op.f(NAME), TABLE, type_="check")
    op.create_check_constraint(op.f(NAME), TABLE, BEFORE, postgresql_not_valid=True)
