"""Add unique constraint uq_eval_result_run_case on evaluation_results.

Revision ID: 0006_eval_result_unique
Revises: 0005_eval_suites_results
Create Date: 2026-12-17
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006_eval_result_unique"
down_revision: str | Sequence[str] | None = "0005_eval_suites_results"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add unique constraint preventing duplicate results per (evaluation_run_id, case_id)."""
    with op.batch_alter_table("evaluation_results") as batch_op:
        batch_op.create_unique_constraint(
            "uq_eval_result_run_case",
            ["evaluation_run_id", "case_id"],
        )


def downgrade() -> None:
    """Drop uq_eval_result_run_case constraint."""
    with op.batch_alter_table("evaluation_results") as batch_op:
        batch_op.drop_constraint(
            "uq_eval_result_run_case",
            type_="unique",
        )
