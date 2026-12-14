"""pro_documents.doc_type: a criminal background check, the required document in place of
insurance (Cesar, 2026-12-14)

Revision ID: 43c2072b6e45
Revises: ba778f3d9578
Create Date: 2026-12-14 12:33:22.349989

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "43c2072b6e45"
down_revision: str | Sequence[str] | None = "ba778f3d9578"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "pro_documents"
TYPE_CHECK = "ck_pro_documents_pro_document_type"


def upgrade() -> None:
    # Expand only: Railway runs this in the pre-deploy step while the previous API keeps
    # serving. It writes id, license and insurance, which the new CHECK still accepts; existing
    # insurance rows stay as they are, readable, and are no longer required.
    op.drop_constraint(op.f(TYPE_CHECK), TABLE, type_="check")
    op.create_check_constraint(
        op.f(TYPE_CHECK), TABLE, "doc_type IN ('id', 'license', 'insurance', 'background_check')"
    )


def downgrade() -> None:
    # The previous schema cannot hold a background check, and dropping one would lose a pro's
    # verification document behind staff's back. Refused while any exists.
    bind = op.get_bind()
    held = bind.execute(
        sa.text("SELECT count(*) FROM pro_documents WHERE doc_type = 'background_check'")
    ).scalar_one()
    if held:
        raise RuntimeError(
            f"{held} background_check document rows exist: the previous schema cannot hold "
            "them. Take a backup and settle them by hand before downgrading."
        )
    op.drop_constraint(op.f(TYPE_CHECK), TABLE, type_="check")
    op.create_check_constraint(
        op.f(TYPE_CHECK), TABLE, "doc_type IN ('id', 'license', 'insurance')"
    )
