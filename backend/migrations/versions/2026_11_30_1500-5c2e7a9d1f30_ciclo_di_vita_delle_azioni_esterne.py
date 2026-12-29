"""ciclo di vita delle azioni esterne

Revision ID: 5c2e7a9d1f30
Revises: 831bba4de0a1
Create Date: 2026-11-30 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5c2e7a9d1f30"
down_revision: str | Sequence[str] | None = "831bba4de0a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "tool_receipts",
        sa.Column("scope", sa.String(length=200), server_default="", nullable=False),
    )
    op.create_index(op.f("ix_tool_receipts_scope"), "tool_receipts", ["scope"], unique=False)
    # Le ricevute già salvate sono di azioni riuscite.
    op.add_column(
        "tool_receipts",
        sa.Column("status", sa.String(length=16), server_default="done", nullable=False),
    )
    op.add_column(
        "tool_receipts",
        sa.Column("execution", sa.String(length=32), server_default="", nullable=False),
    )
    op.add_column("tool_receipts", sa.Column("args", sa.JSON(), nullable=True))
    op.add_column(
        "tool_receipts",
        sa.Column("actor", sa.String(length=120), server_default="", nullable=False),
    )
    op.add_column(
        "tool_receipts",
        sa.Column("request_id", sa.String(length=64), server_default="", nullable=False),
    )
    op.add_column("tool_receipts", sa.Column("conversation_id", sa.Uuid(), nullable=True))
    op.add_column(
        "tool_receipts",
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    for column in ("updated_at", "conversation_id", "request_id", "actor", "args", "execution",
                   "status"):  # fmt: skip
        op.drop_column("tool_receipts", column)
    op.drop_index(op.f("ix_tool_receipts_scope"), table_name="tool_receipts")
    op.drop_column("tool_receipts", "scope")
