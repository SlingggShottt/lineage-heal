"""Allow `version_conflict` as a signal kind.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-05
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = (
    "kind IN ('test_failed', 'test_warning', 'test_error', 'model_error', 'run_error', "
    "'ingestion_error')"
)
AFTER = (
    "kind IN ('test_failed', 'test_warning', 'test_error', 'model_error', 'run_error', "
    "'ingestion_error', 'version_conflict')"
)
# The naming convention prefixes this to `ck_signal_kind_is_known`, as in 0004.
CONSTRAINT = "kind_is_known"


def _replace_kind_check(condition: str) -> None:
    # Batch mode rebuilds the table on SQLite, which cannot alter a check constraint in place,
    # and issues plain ALTER statements on Postgres. Rows are copied across unchanged.
    with op.batch_alter_table("signal") as batch:
        batch.drop_constraint(CONSTRAINT, type_="check")
        batch.create_check_constraint(CONSTRAINT, condition)


def upgrade() -> None:
    """Add the version-conflict kind to the signal table's check constraint (LH-086)."""
    _replace_kind_check(AFTER)


def downgrade() -> None:
    """Restore the old constraint.

    Version-conflict signals would violate it, so they are deleted first. Nothing else is lost:
    the next detection finds them again from the warehouse and the ingestion log.
    """
    op.execute("DELETE FROM signal WHERE kind = 'version_conflict'")
    _replace_kind_check(BEFORE)
