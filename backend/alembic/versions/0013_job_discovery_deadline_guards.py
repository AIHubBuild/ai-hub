"""add PostgreSQL deadline guards for job discovery scans

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-29

The deferred constraint triggers validate the transaction-local scan/source
deadline during COMMIT. The application watchdog remains an early abort
mechanism and is not the correctness boundary.
"""

from alembic import op

from app.domains.job_discovery.transaction_guards import (
    DEADLINE_GUARD_DROP_SQL,
    DEADLINE_GUARD_INSTALL_SQL,
)

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_context().dialect.name != "postgresql":
        return
    for statement in DEADLINE_GUARD_INSTALL_SQL:
        op.execute(statement)


def downgrade() -> None:
    if op.get_context().dialect.name != "postgresql":
        return
    for statement in DEADLINE_GUARD_DROP_SQL:
        op.execute(statement)
