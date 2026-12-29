"""agenti a riposo richiamabili dal coordinatore

Revision ID: b7d3f9a1c245
Revises: a4c8e1f6b902
Create Date: 2026-12-11 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7d3f9a1c245"
down_revision: str | Sequence[str] | None = "a4c8e1f6b902"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "team_agents",
        sa.Column("on_call", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("team_agents", "on_call")
