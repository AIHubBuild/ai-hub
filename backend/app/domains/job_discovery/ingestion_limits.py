"""Central ingestion validation and resource limits for Job Discovery.

Connector results are untrusted. Every posting returned by a connector passes
through this module before persistence or downstream processing. The guard
bounds iteration, validates fields and URLs, validates nested metadata, and
deduplicates within one source response.

Policy:
- Counts are truncated at the effective per-source limit (configured value,
  scan remaining, and global hard ceilings). Truncation or rejection makes
  the batch incomplete; the scan orchestrator records the source as failed
  with error code ``ingestion_partial`` and does not mark missing postings
  stale.
- Invalid postings are rejected individually. Rejection also makes the batch
  incomplete, but valid postings in the same batch are still returned.
- Within one source, duplicate external posting IDs are kept once (first
  occurrence) and counted. Duplicates do not make the batch incomplete.
- Cross-source duplicate handling remains in ``ingestion.ingest_postings``:
  rows are never merged across sources; fingerprint duplicates are counted.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
import json
import math
from typing import Any

from app.domains.job_discovery.connectors.base import NormalizedJobPosting
from app.domains.job_discovery.http_safety import (
    UnsafeUrlError,
    validate_url_syntax,
)
from app.domains.job_discovery.normalization import (
    InvalidJobPostingError,
    build_normalized_posting,
    normalize_country_code,
)

HARD_MAX_POSTINGS_PER_SOURCE = 5000
HARD_MAX_POSTINGS_PER_SCAN = 20000
HARD_MAX_METADATA_ENTRIES = 1000
HARD_MAX_METADATA_DEPTH = 10
HARD_MAX_METADATA_BYTES = 10000
HARD_MAX_RAW_DESCRIPTION_CHARS = 5_000_000
HARD_MAX_DESCRIPTION_CHARS = 100_000

MAX_TITLE_CHARS = 300
MAX_LOCATION_CHARS = 300
MAX_CITY_CHARS = 200
MAX_REGION_CHARS = 200
MAX_COUNTRY_CODE_CHARS = 2
MAX_EMPLOYMENT_TYPE_CHARS = 64
MAX_DEPARTMENT_CHARS = 200
MAX_SALARY_TEXT_CHARS = 200
MAX_EXTERNAL_ID_CHARS = 255
MAX_URL_CHARS = 1000
# Company name is admin/DB controlled, not connector supplied.
MAX_COMPANY_NAME_CHARS = 200


class IngestionPostingError(ValueError):
    """A single connector posting failed central validation."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class InvalidIngestionResultError(ValueError):
    """A connector result is not a bounded iterable of postings."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class IngestionLimits:
    max_postings_per_source: int
    max_postings_per_scan: int
    max_metadata_entries: int
    max_metadata_depth: int
    max_metadata_bytes: int
    max_raw_description_chars: int
    max_description_chars: int

    @classmethod
    def from_settings(cls, settings: Any) -> "IngestionLimits":
        return cls(
            max_postings_per_source=min(
                int(settings.job_discovery_max_postings_per_source),
                HARD_MAX_POSTINGS_PER_SOURCE,
            ),
            max_postings_per_scan=min(
                int(settings.job_discovery_max_postings_per_scan),
                HARD_MAX_POSTINGS_PER_SCAN,
            ),
            max_metadata_entries=min(
                int(settings.job_discovery_max_metadata_entries),
                HARD_MAX_METADATA_ENTRIES,
            ),
            max_metadata_depth=min(
                int(settings.job_discovery_max_metadata_depth),
                HARD_MAX_METADATA_DEPTH,
            ),
            max_metadata_bytes=min(
                int(settings.job_discovery_max_metadata_bytes),
                HARD_MAX_METADATA_BYTES,
            ),
            max_raw_description_chars=min(
                int(settings.job_discovery_max_raw_description_chars),
                HARD_MAX_RAW_DESCRIPTION_CHARS,
            ),
            max_description_chars=min(
                int(settings.job_discovery_max_description_chars),
                HARD_MAX_DESCRIPTION_CHARS,
            ),
        )


@dataclass(frozen=True)
class IngestionBatch:
    postings: list[NormalizedJobPosting]
    inspected: int
    accepted: int
    rejected: int
    duplicates_within_source: int
    truncated: bool

    @property
    def complete(self) -> bool:
        return not self.truncated and self.rejected == 0


def _text(
    value: Any,
    name: str,
    max_chars: int,
    *,
    required: bool = False,
    allow_none: bool = False,
) -> str | None:
    if value is None:
        if required or not allow_none:
            raise IngestionPostingError(f"{name}_required")
        return None
    if not isinstance(value, str):
        raise IngestionPostingError(f"{name}_type")
    if len(value) > max_chars:
        raise IngestionPostingError(f"{name}_too_long")
    if required and not value.strip():
        raise IngestionPostingError(f"{name}_required")
    return value


def _validate_url(value: str, name: str) -> None:
    try:
        validate_url_syntax(value, require_https=True)
    except UnsafeUrlError as exc:
        raise IngestionPostingError(f"{name}_invalid") from exc


def validate_metadata(
    value: Any, limits: IngestionLimits
) -> dict | None:
    """Validate nested JSON metadata depth, entries, types, and bytes."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise IngestionPostingError("metadata_type")
    entries = 0
    byte_count = 0

    def add_bytes(amount: int) -> None:
        nonlocal byte_count
        byte_count += amount
        if byte_count > limits.max_metadata_bytes:
            raise IngestionPostingError("metadata_too_large")

    def walk(node: Any, depth: int) -> None:
        nonlocal entries
        if depth > limits.max_metadata_depth:
            raise IngestionPostingError("metadata_too_deep")
        if isinstance(node, dict):
            for key, item in node.items():
                if not isinstance(key, str):
                    raise IngestionPostingError("metadata_key_type")
                entries += 1
                if entries > limits.max_metadata_entries:
                    raise IngestionPostingError(
                        "metadata_too_many_entries"
                    )
                add_bytes(len(key.encode("utf-8")))
                walk(item, depth + 1)
        elif isinstance(node, list):
            for item in node:
                entries += 1
                if entries > limits.max_metadata_entries:
                    raise IngestionPostingError(
                        "metadata_too_many_entries"
                    )
                walk(item, depth + 1)
        elif isinstance(node, str):
            add_bytes(len(node.encode("utf-8")))
        elif isinstance(node, bool) or node is None:
            return
        elif isinstance(node, int):
            if node.bit_length() > 512:
                raise IngestionPostingError(
                    "metadata_number_too_large"
                )
        elif isinstance(node, float):
            if not math.isfinite(node):
                raise IngestionPostingError("metadata_non_finite")
        else:
            raise IngestionPostingError("metadata_value_type")

    walk(value, 1)
    try:
        encoded = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise IngestionPostingError("metadata_not_serializable") from exc
    if len(encoded.encode("utf-8")) > limits.max_metadata_bytes:
        raise IngestionPostingError("metadata_too_large")
    return value


def sanitize_posting(
    posting: Any, limits: IngestionLimits
) -> NormalizedJobPosting:
    """Validate and normalize one connector posting before persistence."""
    if not isinstance(posting, NormalizedJobPosting):
        raise IngestionPostingError("posting_type")

    external_id = _text(
        posting.external_posting_id,
        "external_posting_id",
        MAX_EXTERNAL_ID_CHARS,
        required=True,
    )
    title = _text(
        posting.title, "title", MAX_TITLE_CHARS, required=True
    )
    description = posting.description
    if description is not None:
        if not isinstance(description, str):
            raise IngestionPostingError("description_type")
        if len(description) > limits.max_raw_description_chars:
            raise IngestionPostingError("description_too_long")

    source_url = _text(
        posting.source_url, "source_url", MAX_URL_CHARS, required=True
    )
    _validate_url(source_url, "source_url")

    apply_url = posting.apply_url
    if apply_url is not None:
        if not isinstance(apply_url, str):
            raise IngestionPostingError("apply_url_type")
        if not apply_url.strip():
            apply_url = None
        else:
            if len(apply_url) > MAX_URL_CHARS:
                raise IngestionPostingError("apply_url_too_long")
            _validate_url(apply_url, "apply_url")

    location = _text(
        posting.location_text,
        "location_text",
        MAX_LOCATION_CHARS,
        allow_none=True,
    )
    city = _text(
        posting.city, "city", MAX_CITY_CHARS, allow_none=True
    )
    region = _text(
        posting.region, "region", MAX_REGION_CHARS, allow_none=True
    )

    country = posting.country_code
    if country is not None:
        if not isinstance(country, str):
            raise IngestionPostingError("country_code_type")
        if not country.strip():
            country = None
        else:
            if len(country.strip()) != MAX_COUNTRY_CODE_CHARS:
                raise IngestionPostingError("country_code_invalid")
            if normalize_country_code(country) is None:
                raise IngestionPostingError("country_code_invalid")

    workplace = posting.workplace_type
    if workplace is not None and not isinstance(workplace, str):
        raise IngestionPostingError("workplace_type_type")

    employment = _text(
        posting.employment_type,
        "employment_type",
        MAX_EMPLOYMENT_TYPE_CHARS,
        allow_none=True,
    )
    department = _text(
        posting.department,
        "department",
        MAX_DEPARTMENT_CHARS,
        allow_none=True,
    )
    salary = _text(
        posting.salary_text,
        "salary_text",
        MAX_SALARY_TEXT_CHARS,
        allow_none=True,
    )

    for value, name in (
        (posting.posted_at, "posted_at"),
        (posting.expires_at, "expires_at"),
    ):
        if value is not None and not isinstance(value, datetime):
            raise IngestionPostingError(f"{name}_type")

    if not isinstance(posting.description_truncated, bool):
        raise IngestionPostingError("description_truncated_type")

    metadata = validate_metadata(posting.provider_metadata, limits)
    try:
        return build_normalized_posting(
            external_posting_id=external_id,
            title=title,
            description=description,
            source_url=source_url,
            apply_url=apply_url,
            location_text=location,
            city=city,
            region=region,
            country_code=country,
            workplace_type=workplace,
            employment_type=employment,
            department=department,
            salary_text=salary,
            posted_at=posting.posted_at,
            expires_at=posting.expires_at,
            provider_metadata=metadata,
            max_description_chars=limits.max_description_chars,
        )
    except InvalidJobPostingError as exc:
        raise IngestionPostingError("normalization_failed") from exc


def guard_connector_postings(
    postings: Iterable[NormalizedJobPosting],
    *,
    source_id: str,
    per_source_limit: int,
    scan_remaining: int,
    limits: IngestionLimits,
    should_stop: Callable[[], None] | None = None,
) -> IngestionBatch:
    """Bound, validate, and deduplicate one connector result.

    At most ``effective_limit + 1`` raw results are inspected. The extra
    result is used only to detect truncation; it is not accepted. This
    bounds memory and prevents infinite or unbounded iterables from being
    exhausted.
    """
    if not isinstance(source_id, str) or not source_id:
        raise InvalidIngestionResultError("source_id_required")
    effective = min(
        max(0, int(per_source_limit)),
        max(0, int(scan_remaining)),
        limits.max_postings_per_source,
        limits.max_postings_per_scan,
    )
    try:
        iterator = iter(postings)
    except TypeError as exc:
        raise InvalidIngestionResultError(
            "postings_not_iterable"
        ) from exc

    accepted: list[NormalizedJobPosting] = []
    seen: set[tuple[str, str]] = set()
    inspected = 0
    rejected = 0
    duplicates = 0
    truncated = False

    while True:
        if should_stop is not None:
            should_stop()
        if inspected > effective:
            try:
                next(iterator)
            except StopIteration:
                pass
            except Exception as exc:
                raise InvalidIngestionResultError(
                    "postings_iteration_failed"
                ) from exc
            else:
                truncated = True
            break
        try:
            raw = next(iterator)
        except StopIteration:
            break
        except Exception as exc:
            raise InvalidIngestionResultError(
                "postings_iteration_failed"
            ) from exc
        inspected += 1
        try:
            posting = sanitize_posting(raw, limits)
        except IngestionPostingError:
            rejected += 1
            continue
        key = (source_id, posting.external_posting_id)
        if key in seen:
            duplicates += 1
            continue
        if len(accepted) >= effective:
            truncated = True
            break
        seen.add(key)
        accepted.append(posting)

    return IngestionBatch(
        postings=accepted,
        inspected=inspected,
        accepted=len(accepted),
        rejected=rejected,
        duplicates_within_source=duplicates,
        truncated=truncated,
    )
