"""Greenhouse public job board connector.

Uses the documented public board endpoint:
``https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true``

The board token is the admin-approved source identifier. The connector never
accepts a URL from job content and performs no crawling beyond that endpoint.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

from app.domains.job_discovery.connectors.base import (
    CareerSourceRef,
    ConnectorError,
    ConnectorResult,
    NormalizedJobPosting,
)
from app.domains.job_discovery.http_runtime import ProviderRuntimeError
from app.domains.job_discovery.http_safety import SafeHttpFetchError
from app.domains.job_discovery.connectors.common import (
    as_text,
    connector_error_from,
    first_text,
    infer_city,
    infer_country_code,
    infer_employment_type,
    infer_region,
    infer_workplace_type,
    parse_datetime,
    require_board_identifier,
)

if TYPE_CHECKING:
    from app.domains.job_discovery.budget import ExecutionBudget
    from app.domains.job_discovery.http_safety import (
        FetchPolicy,
        SafeHttpClient,
    )

GREENHOUSE_JOBS_URL = (
    "https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
)


class GreenhouseConnector:
    provider = "greenhouse"

    def fetch_postings(
        self,
        source: CareerSourceRef,
        *,
        client: "SafeHttpClient",
        policy: "FetchPolicy",
        budget: "ExecutionBudget",
        max_postings: int,
    ) -> ConnectorResult:
        token = require_board_identifier(source)
        url = GREENHOUSE_JOBS_URL.format(token=quote(token, safe=""))
        try:
            payload, status = client.fetch_json(
                url, policy=policy, source_id=source.source_id
            )
        except (SafeHttpFetchError, ProviderRuntimeError) as exc:
            raise connector_error_from(exc) from exc

        if not isinstance(payload, dict) or not isinstance(
            payload.get("jobs"), list
        ):
            raise ConnectorError(
                "invalid_provider_response",
                "The job provider returned an unexpected response.",
                http_status=status,
            )

        postings: list[NormalizedJobPosting] = []
        rejected = 0
        for raw in payload["jobs"]:
            posting = _posting_from_job(raw, token)
            if posting is None:
                rejected += 1
                continue
            postings.append(posting)

        warnings = []
        if rejected:
            warnings.append("Some provider postings were invalid.")
        if len(postings) > max_postings:
            warnings.append("Provider returned more postings than the scan limit.")

        return ConnectorResult(
            provider=self.provider,
            postings=postings,
            complete=not rejected and len(postings) <= max_postings,
            http_status=status,
            warnings=warnings,
        )


def _posting_from_job(raw: object, token: str) -> NormalizedJobPosting | None:
    if not isinstance(raw, dict):
        return None

    external_id = first_text(raw.get("id"), raw.get("internal_job_id"))
    title = as_text(raw.get("title"))
    source_url = first_text(raw.get("absolute_url"), raw.get("url"))
    if not external_id or not title or not source_url:
        return None

    location = raw.get("location")
    location_text = (
        as_text(location.get("name")) if isinstance(location, dict) else ""
    )
    if not location_text:
        location_text = as_text(raw.get("location"))

    departments = raw.get("departments")
    department = ""
    if isinstance(departments, list):
        department = first_text(
            *(
                item.get("name")
                for item in departments
                if isinstance(item, dict)
            )
        )

    offices = raw.get("offices")
    office_names = []
    if isinstance(offices, list):
        office_names = [
            as_text(item.get("name"))
            for item in offices
            if isinstance(item, dict) and as_text(item.get("name"))
        ]

    description = first_text(raw.get("content"), raw.get("description"))
    updated_at = parse_datetime(raw.get("updated_at"))
    posted_at = parse_datetime(
        first_text(
            raw.get("first_published"),
            raw.get("posted_at"),
            raw.get("created_at"),
        )
    )
    metadata: dict[str, object] = {
        "provider": "greenhouse",
        "board": token,
    }
    if updated_at is not None:
        metadata["provider_updated_at"] = updated_at.isoformat()
    if office_names:
        metadata["offices"] = office_names[:20]

    return NormalizedJobPosting(
        external_posting_id=external_id,
        title=title,
        description=description,
        source_url=source_url,
        apply_url=source_url,
        location_text=location_text or None,
        city=infer_city(location_text),
        region=infer_region(location_text),
        country_code=infer_country_code(location_text),
        workplace_type=infer_workplace_type(
            None, title, location_text, description
        ),
        employment_type=infer_employment_type(None, title, description),
        department=department or None,
        salary_text=None,
        posted_at=posted_at,
        expires_at=None,
        provider_metadata=metadata,
    )
