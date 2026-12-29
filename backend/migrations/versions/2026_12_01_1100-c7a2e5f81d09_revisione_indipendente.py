"""revisione indipendente: criteri dei compiti e modello della revisione

Revision ID: c7a2e5f81d09
Revises: b4e1d7a92c55
Create Date: 2026-12-01 11:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c7a2e5f81d09"
down_revision: str | Sequence[str] | None = "b4e1d7a92c55"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("team_tasks", sa.Column("criteria", sa.Text(), server_default="", nullable=False))
    op.add_column(
        "teams",
        sa.Column(
            "review_model", sa.String(length=200), server_default="auto-diverso", nullable=False
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("teams", "review_model")
    op.drop_column("team_tasks", "criteria")
