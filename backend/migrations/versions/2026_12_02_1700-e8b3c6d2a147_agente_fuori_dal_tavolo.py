"""agente fuori dal tavolo: «Togli dal tavolo» lo mette da parte invece di eliminarlo

Revision ID: e8b3c6d2a147
Revises: d3f9a1c4b7e2
Create Date: 2026-12-02 17:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e8b3c6d2a147"
down_revision: str | Sequence[str] | None = "d3f9a1c4b7e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "team_agents", sa.Column("seated", sa.Boolean(), server_default=sa.true(), nullable=False)
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("team_agents", "seated")
