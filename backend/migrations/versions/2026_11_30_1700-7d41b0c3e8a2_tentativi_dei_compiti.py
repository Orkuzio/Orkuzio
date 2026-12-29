"""tentativi dei compiti e routine eseguite dal tavolo

Revision ID: 7d41b0c3e8a2
Revises: 5c2e7a9d1f30
Create Date: 2026-11-30 17:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7d41b0c3e8a2"
down_revision: str | Sequence[str] | None = "5c2e7a9d1f30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("team_tasks", sa.Column("attempts", sa.JSON(), nullable=True))
    op.add_column("routines", sa.Column("team_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_routines_team_id_teams"), "routines", "teams", ["team_id"], ["id"],
        ondelete="SET NULL",
    )  # fmt: skip


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("fk_routines_team_id_teams"), "routines", type_="foreignkey")
    op.drop_column("routines", "team_id")
    op.drop_column("team_tasks", "attempts")
