"""Lever public job postings connector.

Uses the documented public postings endpoint:
``https://api.lever.co/v0/postings/{site}?mode=json``

EU-region sources may use ``api.eu.lever.co``. Both hosts are already in the
provider allowlist. The site name is the admin-approved source identifier.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote, urlencode

from app.domains.job_discovery.connectors.base import (
    CareerSourceRef,
    ConnectorError,
    ConnectorResult,
    NormalizedJobPosting,
)
from app.domains.job_discovery.connectors.common import (
    as_text,
    connector_error_from,
    first_text,
    infer_city,
    infer_country_code,
    infer_employment_type,
    infer_region,
    infer_workplace_type,
    parse_epoch,
    require_board_identifier,
)
from app.domains.job_discovery.http_runtime import ProviderRuntimeError
from app.domains.job_discovery.http_safety import SafeHttpFetchError

if TYPE_CHECKING:
    from app.domains.job_discovery.budget import ExecutionBudget
    from app.domains.job_discovery.http_safety import (
        FetchPolicy,
        SafeHttpClient,
    )

LEVER_PAGE_SIZE = 100
LEVER_MAX_PAGES = 100
LEVER_EU_REGIONS = frozenset({"eu", "europe"})


class LeverConnector:
    provider = "lever"

    def fetch_postings(
        self,
        source: CareerSourceRef,
        *,
        client: "SafeHttpClient",
        policy: "FetchPolicy",
        budget: "ExecutionBudget",
        max_postings: int,
    ) -> ConnectorResult:
        site = require_board_identifier(source)
        host = (
            "api.eu.lever.co"
            if (source.region or "").strip().lower() in LEVER_EU_REGIONS
            else "api.lever.co"
        )
        page_size = min(
            LEVER_PAGE_SIZE,
            max(1, int(max_postings) + 1),
        )
        postings: list[NormalizedJobPosting] = []
        rejected = 0
        skip = 0
        complete = True
        status: int | None = None

        for _page in range(LEVER_MAX_PAGES):
            params = urlencode(
                {"mode": "json", "skip": skip, "limit": page_size}
            )
            url = (
                f"https://{host}/v0/postings/"
                f"{quote(site, safe='')}?{params}"
            )
            try:
                payload, status = client.fetch_json(
                    url, policy=policy, source_id=source.source_id
                )
            except (SafeHttpFetchError, ProviderRuntimeError) as exc:
                raise connector_error_from(exc) from exc

            if not isinstance(payload, list):
                raise ConnectorError(
                    "invalid_provider_response",
                    "The job provider returned an unexpected response.",
                    http_status=status,
                )
            if not payload:
                break

            for raw in payload:
                posting = _posting_from_job(raw, site)
                if posting is None:
                    rejected += 1
                    continue
                postings.append(posting)

            skip += len(payload)
            if len(postings) > max_postings:
                complete = False
                break
            if len(payload) < page_size:
                break
        else:
            complete = False

        if rejected:
            complete = False
        warnings = []
        if rejected:
            warnings.append("Some provider postings were invalid.")
        if len(postings) > max_postings:
            warnings.append("Provider returned more postings than the scan limit.")
        if not complete and not rejected and len(postings) <= max_postings:
            warnings.append("Provider pagination did not finish within the limit.")

        return ConnectorResult(
            provider=self.provider,
            postings=postings,
            complete=complete,
            http_status=status,
            warnings=warnings,
        )


def _posting_from_job(raw: object, site: str) -> NormalizedJobPosting | None:
    if not isinstance(raw, dict):
        return None

    external_id = as_text(raw.get("id"))
    title = as_text(raw.get("text"))
    source_url = as_text(raw.get("hostedUrl"))
    if not external_id or not title or not source_url:
        return None

    categories = raw.get("categories")
    category_map = categories if isinstance(categories, dict) else {}
    all_locations = category_map.get("allLocations")
    joined_locations = (
        ", ".join(
            as_text(item) for item in all_locations if as_text(item)
        )
        if isinstance(all_locations, list)
        else ""
    )
    location_text = first_text(
        category_map.get("location"), joined_locations
    )
    location_context = " ".join(
        part for part in (location_text, joined_locations) if part
    )

    description = _description_html(raw)
    workplace = infer_workplace_type(
        raw.get("workplaceType"),
        title,
        location_text,
        description,
    )
    if not location_text and workplace == "remote":
        location_text = "Remote"

    metadata: dict[str, object] = {
        "provider": "lever",
        "site": site,
    }
    created_at = parse_epoch(raw.get("createdAt"))
    if created_at is not None:
        metadata["provider_created_at"] = created_at.isoformat()
    if category_map:
        metadata["categories"] = {
            key: category_map.get(key)
            for key in ("team", "department", "commitment", "location")
            if category_map.get(key)
        }

    return NormalizedJobPosting(
        external_posting_id=external_id,
        title=title,
        description=description,
        source_url=source_url,
        apply_url=first_text(raw.get("applyUrl"), source_url),
        location_text=location_text or None,
        city=infer_city(location_text),
        region=infer_region(location_text),
        country_code=infer_country_code(location_context),
        workplace_type=workplace,
        employment_type=infer_employment_type(
            category_map.get("commitment"), title, description
        ),
        department=first_text(
            category_map.get("team"), category_map.get("department")
        )
        or None,
        salary_text=None,
        posted_at=created_at,
        expires_at=None,
        provider_metadata=metadata,
    )


def _description_html(raw: dict) -> str:
    parts: list[str] = []
    main = first_text(raw.get("description"), raw.get("descriptionPlain"))
    if main:
        parts.append(main)

    lists = raw.get("lists")
    if isinstance(lists, list):
        for item in lists:
            if not isinstance(item, dict):
                continue
            heading = as_text(item.get("text"))
            content = as_text(item.get("content"))
            if heading or content:
                parts.append(f"<h3>{heading}</h3>{content}")

    additional = first_text(raw.get("additional"), raw.get("additionalPlain"))
    if additional:
        parts.append(additional)
    return "\n".join(parts)
