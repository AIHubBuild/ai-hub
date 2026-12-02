"""Stage 3A trusted execution-budget context tests (offline)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
import time

import pytest

from app.domains.job_discovery.budget import (
    ExecutionBudget,
    ExecutionBudgetAuthority,
    InvalidExecutionBudgetError,
    validate_execution_budget,
)
from app.domains.job_discovery.http_safety import Deadline


def _authority():
    return ExecutionBudgetAuthority()


def _issue(
    authority,
    *,
    scan_id="scan-1",
    source_id="source-1",
    scan_seconds=60.0,
    source_seconds=30.0,
):
    scan_deadline = Deadline(scan_seconds)
    source_deadline = Deadline(
        min(source_seconds, scan_deadline.remaining())
    )
    budget = authority.issue(
        scan_id=scan_id,
        source_id=source_id,
        scan_deadline=scan_deadline,
        source_deadline=source_deadline,
    )
    return budget, scan_deadline, source_deadline


def test_valid_orchestrator_issued_context():
    authority = _authority()
    budget, scan_deadline, source_deadline = _issue(authority)

    assert budget.budget_id
    assert budget.scan_id == "scan-1"
    assert budget.source_id == "source-1"
    assert budget.scan_deadline_at == scan_deadline.expires_at
    assert budget.source_deadline_at == source_deadline.expires_at
    assert budget.source_deadline_at <= budget.scan_deadline_at

    snapshot = authority.validate(
        budget, scan_id="scan-1", source_id="source-1"
    )
    assert snapshot.budget_id == budget.budget_id
    assert snapshot.scan_deadline_at == budget.scan_deadline_at
    assert snapshot.source_deadline_at == budget.source_deadline_at

    module_snapshot = validate_execution_budget(
        budget, scan_id="scan-1", source_id="source-1"
    )
    assert module_snapshot.budget_id == budget.budget_id
    authority.revoke_all()


@pytest.mark.parametrize("missing", [None, object(), "budget", {}])
def test_missing_context_rejected(missing):
    authority = _authority()
    with pytest.raises(InvalidExecutionBudgetError):
        authority.validate(missing, scan_id="scan-1", source_id="source-1")
    with pytest.raises(InvalidExecutionBudgetError):
        validate_execution_budget(
            missing, scan_id="scan-1", source_id="source-1"
        )


def test_forged_context_rejected():
    authority = _authority()
    now = time.monotonic()
    forged = ExecutionBudget(
        scan_id="scan-1",
        source_id="source-1",
        scan_deadline_at=now + 60,
        source_deadline_at=now + 30,
    )
    with pytest.raises(InvalidExecutionBudgetError, match="untrusted"):
        authority.validate(
            forged, scan_id="scan-1", source_id="source-1"
        )

    fabricated_id = ExecutionBudget(
        scan_id="scan-1",
        source_id="source-1",
        scan_deadline_at=now + 60,
        source_deadline_at=now + 30,
        budget_id="fabricated-id",
    )
    with pytest.raises(
        InvalidExecutionBudgetError, match="untrusted or revoked"
    ):
        authority.validate(
            fabricated_id, scan_id="scan-1", source_id="source-1"
        )


def test_modified_or_widened_deadlines_rejected():
    authority = _authority()
    budget, _scan_deadline, _source_deadline = _issue(authority)

    widened = replace(
        budget,
        scan_deadline_at=budget.scan_deadline_at + 3600,
        source_deadline_at=budget.source_deadline_at + 3600,
    )
    with pytest.raises(InvalidExecutionBudgetError, match="altered"):
        authority.validate(
            widened, scan_id="scan-1", source_id="source-1"
        )

    narrowed = replace(
        budget, source_deadline_at=budget.source_deadline_at - 5
    )
    with pytest.raises(InvalidExecutionBudgetError, match="altered"):
        authority.validate(
            narrowed, scan_id="scan-1", source_id="source-1"
        )

    with pytest.raises(FrozenInstanceError):
        budget.source_deadline_at = budget.scan_deadline_at
    authority.revoke_all()


def test_source_deadline_cannot_exceed_scan_deadline():
    now = time.monotonic()
    with pytest.raises(InvalidExecutionBudgetError, match="cannot exceed"):
        ExecutionBudget(
            scan_id="scan-1",
            source_id="source-1",
            scan_deadline_at=now + 10,
            source_deadline_at=now + 20,
        )


def test_cross_scan_and_cross_source_substitution_rejected():
    authority = _authority()
    budget, _scan_deadline, _source_deadline = _issue(
        authority, scan_id="scan-1", source_id="source-1"
    )

    with pytest.raises(InvalidExecutionBudgetError, match="scan budget"):
        authority.validate(
            budget, scan_id="scan-2", source_id="source-1"
        )
    with pytest.raises(
        InvalidExecutionBudgetError, match="source budget"
    ):
        authority.validate(
            budget, scan_id="scan-1", source_id="source-2"
        )
    authority.revoke_all()


def test_revoked_context_cannot_be_reused():
    authority = _authority()
    budget, _scan_deadline, _source_deadline = _issue(authority)
    authority.revoke_all()

    with pytest.raises(
        InvalidExecutionBudgetError, match="untrusted or revoked"
    ):
        authority.validate(
            budget, scan_id="scan-1", source_id="source-1"
        )

    other_authority = _authority()
    with pytest.raises(
        InvalidExecutionBudgetError, match="untrusted or revoked"
    ):
        other_authority.validate(
            budget, scan_id="scan-1", source_id="source-1"
        )

    replacement, _s, _src = _issue(authority)
    assert replacement.budget_id != budget.budget_id
    authority.validate(
        replacement, scan_id="scan-1", source_id="source-1"
    )
    authority.revoke_all()


def test_budgets_are_distinct_per_source_and_scan():
    authority = _authority()
    scan_deadline = Deadline(60)
    first = authority.issue(
        scan_id="scan-1",
        source_id="source-1",
        scan_deadline=scan_deadline,
        source_deadline=Deadline(30),
    )
    second = authority.issue(
        scan_id="scan-1",
        source_id="source-2",
        scan_deadline=scan_deadline,
        source_deadline=Deadline(30),
    )
    assert first.budget_id != second.budget_id
    assert first.source_id != second.source_id

    with pytest.raises(
        InvalidExecutionBudgetError, match="source budget"
    ):
        authority.validate(
            first, scan_id="scan-1", source_id="source-2"
        )
    authority.revoke_all()


def test_invalid_identity_rejected():
    authority = _authority()
    scan_deadline = Deadline(60)
    source_deadline = Deadline(30)
    for kwargs in (
        {"scan_id": "", "source_id": "source-1"},
        {"scan_id": "scan-1", "source_id": ""},
    ):
        with pytest.raises(InvalidExecutionBudgetError):
            authority.issue(
                scan_deadline=scan_deadline,
                source_deadline=source_deadline,
                **kwargs,
            )
