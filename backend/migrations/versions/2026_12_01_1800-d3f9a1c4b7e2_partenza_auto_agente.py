"""partenza Auto per agente: da quale gradino della scala parte un agente in Auto

Revision ID: d3f9a1c4b7e2
Revises: c7a2e5f81d09
Create Date: 2026-12-01 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d3f9a1c4b7e2"
down_revision: str | Sequence[str] | None = "c7a2e5f81d09"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("team_agents", sa.Column("auto_start", sa.String(length=200), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("team_agents", "auto_start")
