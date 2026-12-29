"""priorità e scadenza delle attività

Revision ID: a4c8e1f6b902
Revises: f2a7d4e9c013
Create Date: 2026-12-11 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a4c8e1f6b902"
down_revision: str | Sequence[str] | None = "f2a7d4e9c013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "tasks",
        sa.Column("priority", sa.String(length=8), nullable=False, server_default="normal"),
    )
    op.add_column("tasks", sa.Column("due_on", sa.Date(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("tasks", "due_on")
    op.drop_column("tasks", "priority")
