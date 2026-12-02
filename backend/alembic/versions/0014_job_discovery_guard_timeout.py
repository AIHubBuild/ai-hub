"""add constraint-timing-independent timeouts to job discovery guards

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-29

Migration 0013 may have been applied in an earlier draft in a disposable
environment. This forward revision installs the mandatory deadline
function and triggers again, including timeout settings that are not
affected by SET CONSTRAINTS.
"""

from alembic import op

from app.domains.job_discovery.transaction_guards import (
    DEADLINE_GUARD_DROP_SQL,
    DEADLINE_GUARD_INSTALL_SQL,
)

revision = "0014"
down_revision = "0013"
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
