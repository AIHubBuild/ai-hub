"""Offline helpers for binding trusted execution budgets in tests."""

from __future__ import annotations

from app.domains.job_discovery.budget import ExecutionBudgetAuthority
from app.domains.job_discovery.http_safety import Deadline


def bind_budget(
    client,
    *,
    source_id: str = "test-source",
    scan_id: str = "test-scan",
    seconds: float = 60.0,
    rebind: bool = False,
):
    """Bind an orchestrator-issued budget to a test client.

    Mirrors the trusted out-of-band handoff used by scan orchestration.
    """
    if rebind:
        client._clear_execution_budget()
    authority = ExecutionBudgetAuthority()
    scan_deadline = Deadline(seconds)
    source_deadline = Deadline.at(scan_deadline.expires_at)
    budget = authority.issue(
        scan_id=scan_id,
        source_id=source_id,
        scan_deadline=scan_deadline,
        source_deadline=source_deadline,
    )
    client._bind_execution_budget(
        budget, scan_id=scan_id, source_id=source_id
    )
    return authority, budget
