"""uso dei modelli cloud del server da parte degli host

Revision ID: c1e5a9d7f304
Revises: b7d3f9a1c245
Create Date: 2026-12-28 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c1e5a9d7f304"
down_revision: str | Sequence[str] | None = "b7d3f9a1c245"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "host_usage",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("host_id", sa.String(32), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=False),
        sa.Column("tokens_out", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_host_usage_host_id", "host_usage", ["host_id"])
    op.create_index("ix_host_usage_created_at", "host_usage", ["created_at"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("host_usage")
