"""endpoint dei modelli del provider: dove leggere l'elenco, se non è quello predefinito

Revision ID: f2a7d4e9c013
Revises: e8b3c6d2a147
Create Date: 2026-12-02 21:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2a7d4e9c013"
down_revision: str | Sequence[str] | None = "e8b3c6d2a147"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("providers", sa.Column("models_url", sa.Text(), nullable=True))
    # Chi aveva incollato l'elenco dei modelli come base («…/openai/v1/models»): la base vera.
    op.execute(
        "UPDATE providers SET base_url = regexp_replace(base_url, '/models/?$', '') "
        "WHERE kind = 'openai' AND base_url ~ '/models/?$'"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("providers", "models_url")
