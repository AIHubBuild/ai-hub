"""Connector contracts for approved job sources.

Production connectors must return only normalised plain-text postings and
must use the shared ``SafeHttpClient`` so DNS, redirects, allowlists, and
response limits are enforced consistently.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from app.domains.job_discovery.budget import ExecutionBudget
    from app.domains.job_discovery.http_safety import (
        FetchPolicy,
        SafeHttpClient,
    )


class ConnectorError(RuntimeError):
    """A source fetch failed in a way that is safe to record."""

    def __init__(
        self,
        code: str,
        message: str = "Job source fetch failed.",
        *,
        http_status: int | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


@dataclass(frozen=True)
class CareerSourceRef:
    source_id: str
    company_name: str
    provider: str
    identifier: str
    region: str
    base_url: str | None
    config: dict | None


@dataclass(frozen=True)
class NormalizedJobPosting:
    external_posting_id: str
    title: str
    description: str
    source_url: str
    apply_url: str | None = None
    location_text: str | None = None
    city: str | None = None
    region: str | None = None
    country_code: str | None = None
    workplace_type: str = "unknown"
    employment_type: str | None = None
    department: str | None = None
    salary_text: str | None = None
    posted_at: datetime | None = None
    expires_at: datetime | None = None
    description_truncated: bool = False
    provider_metadata: dict | None = None


@dataclass(frozen=True)
class ConnectorResult:
    provider: str
    postings: list[NormalizedJobPosting]
    complete: bool
    http_status: int | None = None
    warnings: list[str] = field(default_factory=list)


class JobConnector(Protocol):
    provider: str

    def fetch_postings(
        self,
        source: CareerSourceRef,
        *,
        client: "SafeHttpClient",
        policy: "FetchPolicy",
        budget: "ExecutionBudget",
        max_postings: int,
    ) -> ConnectorResult:
        """Fetch normalised postings for one approved source.

        Connectors must use ``client`` and ``policy`` for every external
        request and pass ``source_id=source.source_id``. They must not
        construct an independent HTTP client, policy authority, or
        replacement policy.

        ``budget`` is the orchestrator-issued, immutable execution-budget
        context binding this scan, this source, and their authoritative
        deadlines. The orchestrator separately binds the authoritative budget
        out-of-band on the HTTP client before invoking the connector; HTTP
        enforcement uses only that bound context. Connectors must not
        construct, replace, alter, bind, or reuse a budget, and a budget
        passed here is for read-only introspection only.

        Use only the public ``client.fetch_json``/``fetch_text`` methods.
        Private transport, DNS, pinning, and client-factory helpers are not
        connector-facing; the static guard rejects access to them.
        """
        ...
