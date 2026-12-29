"""ricordi globali espliciti

Revision ID: b4e1d7a92c55
Revises: 9a3f6c2d4b17
Create Date: 2026-12-01 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b4e1d7a92c55"
down_revision: str | Sequence[str] | None = "9a3f6c2d4b17"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "facts", sa.Column("is_global", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    # Profilo e preferenze erano già trattati come validi ovunque: diventano globali espliciti.
    # Gli altri ricordi senza workspace (dalle chat senza progetto) restano fuori dai workspace.
    op.execute(
        "UPDATE facts SET is_global = TRUE "
        "WHERE workspace_id IS NULL AND kind IN ('profile', 'preference')"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("facts", "is_global")
