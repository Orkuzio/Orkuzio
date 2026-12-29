"""routine a evento

Revision ID: bc3e64ded9cc
Revises: e1eb22936a0c
Create Date: 2026-11-30 11:52:02.038087

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "bc3e64ded9cc"
down_revision: str | Sequence[str] | None = "e1eb22936a0c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("routines", sa.Column("trigger_state", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("routines", "trigger_state")
