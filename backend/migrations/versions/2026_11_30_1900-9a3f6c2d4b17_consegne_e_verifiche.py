"""consegne e verifiche dei compiti

Revision ID: 9a3f6c2d4b17
Revises: 7d41b0c3e8a2
Create Date: 2026-11-30 19:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9a3f6c2d4b17"
down_revision: str | Sequence[str] | None = "7d41b0c3e8a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("team_tasks", sa.Column("handoff", sa.JSON(), nullable=True))
    op.add_column("team_tasks", sa.Column("verification", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("team_tasks", "verification")
    op.drop_column("team_tasks", "handoff")
