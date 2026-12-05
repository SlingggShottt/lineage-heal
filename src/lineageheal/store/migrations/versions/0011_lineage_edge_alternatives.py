"""Record which lineage edges are interchangeable inputs to their target.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the nullable `alternatives` label to `lineage_edge` (LH-128).

    Stored graphs keep null, which is what they meant: every input needed on its own. The builder
    revision changed with this, so the next build stores a new version with the labels filled.
    """
    op.add_column("lineage_edge", sa.Column("alternatives", sa.Text(), nullable=True))


def downgrade() -> None:
    """Drop the label; the edges themselves are unchanged."""
    with op.batch_alter_table("lineage_edge") as batch:
        batch.drop_column("alternatives")
