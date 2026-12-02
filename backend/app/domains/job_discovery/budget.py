"""Trusted, immutable execution-budget context for Job Discovery (Stage 3A).

The scan orchestrator is the only component that may issue a budget. Issued
budgets are registered in a process-local snapshot registry, exactly like the
H-01 fetch-policy authority. Connector-facing code receives an immutable
``ExecutionBudget`` but cannot mint a valid one, widen its deadlines, or
substitute another scan/source: validation checks the registry snapshot and
the expected scan/source binding.

Trust model and limits:

- The authority is orchestration-only and is never stored on the HTTP client.
- A forged or ``dataclasses.replace``-altered context fails snapshot equality.
- A context is bound to one scan id and one source id.
- ``scan_deadline_at`` is an upper bound on ``source_deadline_at``.
- As with H-01, same-process Python code that deliberately imports this module
  and constructs its own authority cannot be stopped at runtime; the W-02
  static guard and the orchestration-only issuance path are the barriers.
- Revocation is process-local. It is intended to expire budgets at the end of
  a scan, not to coordinate across workers.

Stage 3A only introduces and validates the context. Requiring this context at
the HTTP fetch boundary (and thereby enforcing deadlines) belongs to 3B.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
import secrets
import threading
import time

from app.domains.job_discovery.http_safety import Deadline


class InvalidExecutionBudgetError(ValueError):
    """A budget context is missing, forged, altered, or not current."""


@dataclass(frozen=True)
class ExecutionBudget:
    """Immutable absolute deadlines bound to one scan and one source."""

    scan_id: str
    source_id: str
    scan_deadline_at: float
    source_deadline_at: float
    budget_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.scan_id, str) or not self.scan_id:
            raise InvalidExecutionBudgetError("scan_id is required.")
        if not isinstance(self.source_id, str) or not self.source_id:
            raise InvalidExecutionBudgetError("source_id is required.")
        for value, name in (
            (self.scan_deadline_at, "scan_deadline_at"),
            (self.source_deadline_at, "source_deadline_at"),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
            ):
                raise InvalidExecutionBudgetError(
                    f"{name} must be a finite number."
                )
        if self.source_deadline_at > self.scan_deadline_at:
            raise InvalidExecutionBudgetError(
                "source deadline cannot exceed the scan deadline."
            )
        if self.budget_id is not None and (
            not isinstance(self.budget_id, str) or not self.budget_id
        ):
            raise InvalidExecutionBudgetError("budget_id invalid.")

    def scan_remaining(self) -> float:
        return max(0.0, self.scan_deadline_at - time.monotonic())

    def source_remaining(self) -> float:
        return max(0.0, self.source_deadline_at - time.monotonic())

    def scan_expired(self) -> bool:
        return self.scan_remaining() <= 0.0

    def source_expired(self) -> bool:
        return self.source_remaining() <= 0.0


_ISSUED_BUDGETS: dict[str, ExecutionBudget] = {}
_BUDGET_LOCK = threading.Lock()


def _snapshot_matches(
    budget: ExecutionBudget, snapshot: ExecutionBudget
) -> bool:
    return (
        budget.scan_id == snapshot.scan_id
        and budget.source_id == snapshot.source_id
        and budget.scan_deadline_at == snapshot.scan_deadline_at
        and budget.source_deadline_at == snapshot.source_deadline_at
    )


def validate_execution_budget(
    budget: ExecutionBudget, *, scan_id: str, source_id: str
) -> ExecutionBudget:
    """Validate a budget against the trusted registry snapshot.

    This is the trusted-boundary check. It does not issue budgets.
    """
    if not isinstance(budget, ExecutionBudget):
        raise InvalidExecutionBudgetError("ExecutionBudget is required.")
    if not isinstance(scan_id, str) or not scan_id:
        raise InvalidExecutionBudgetError("scan_id is required.")
    if not isinstance(source_id, str) or not source_id:
        raise InvalidExecutionBudgetError("source_id is required.")
    if not budget.budget_id:
        raise InvalidExecutionBudgetError("untrusted budget.")
    with _BUDGET_LOCK:
        snapshot = _ISSUED_BUDGETS.get(budget.budget_id)
    if snapshot is None:
        raise InvalidExecutionBudgetError("untrusted or revoked budget.")
    if budget.scan_id != scan_id or snapshot.scan_id != scan_id:
        raise InvalidExecutionBudgetError("scan budget mismatch.")
    if budget.source_id != source_id or snapshot.source_id != source_id:
        raise InvalidExecutionBudgetError("source budget mismatch.")
    if not _snapshot_matches(budget, snapshot):
        raise InvalidExecutionBudgetError("altered budget.")
    return snapshot


class ExecutionBudgetAuthority:
    """Orchestration-only issuance capability for execution budgets.

    The authority is never stored on ``SafeHttpClient``. Connector-facing code
    can only validate registered budgets at a trusted boundary; it cannot
    issue them.
    """

    def __init__(self) -> None:
        self._issued_ids: set[str] = set()

    def issue(
        self,
        *,
        scan_id: str,
        source_id: str,
        scan_deadline: Deadline,
        source_deadline: Deadline,
    ) -> ExecutionBudget:
        if not isinstance(scan_id, str) or not scan_id:
            raise InvalidExecutionBudgetError("scan_id is required.")
        if not isinstance(source_id, str) or not source_id:
            raise InvalidExecutionBudgetError("source_id is required.")
        if not isinstance(scan_deadline, Deadline):
            raise InvalidExecutionBudgetError("scan_deadline is required.")
        if not isinstance(source_deadline, Deadline):
            raise InvalidExecutionBudgetError("source_deadline is required.")
        budget = ExecutionBudget(
            scan_id=scan_id,
            source_id=source_id,
            scan_deadline_at=scan_deadline.expires_at,
            source_deadline_at=min(
                source_deadline.expires_at,
                scan_deadline.expires_at,
            ),
            budget_id=secrets.token_urlsafe(24),
        )
        with _BUDGET_LOCK:
            _ISSUED_BUDGETS[budget.budget_id] = replace(budget)
            self._issued_ids.add(budget.budget_id)
        return budget

    def validate(
        self, budget: ExecutionBudget, *, scan_id: str, source_id: str
    ) -> ExecutionBudget:
        return validate_execution_budget(
            budget, scan_id=scan_id, source_id=source_id
        )

    def revoke_all(self) -> None:
        with _BUDGET_LOCK:
            for budget_id in self._issued_ids:
                _ISSUED_BUDGETS.pop(budget_id, None)
            self._issued_ids.clear()
