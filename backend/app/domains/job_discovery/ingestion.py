"""Normalised posting ingestion, deduplication, and stale handling."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import logging

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domains.job_discovery.connectors.base import NormalizedJobPosting
from app.domains.job_discovery.normalization import (
    InvalidJobPostingError,
    build_normalized_posting,
    compute_content_hash,
    compute_dedupe_fingerprint,
)
from app.domains.job_discovery.transaction_guards import (
    install_maintenance_deadline,
)
from app.models.job_discovery import Company, CompanyCareerSource, JobPosting

logger = logging.getLogger(__name__)


@dataclass
class IngestionStats:
    seen: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    duplicates_detected: int = 0
    skipped_invalid: int = 0
    skipped_errors: int = 0


def _revalidate(
    posting: NormalizedJobPosting, *, max_description_chars: int
) -> NormalizedJobPosting:
    revalidated = build_normalized_posting(
        external_posting_id=posting.external_posting_id,
        title=posting.title,
        description=posting.description,
        source_url=posting.source_url,
        apply_url=posting.apply_url,
        location_text=posting.location_text,
        city=posting.city,
        region=posting.region,
        country_code=posting.country_code,
        workplace_type=posting.workplace_type,
        employment_type=posting.employment_type,
        department=posting.department,
        salary_text=posting.salary_text,
        posted_at=posting.posted_at,
        expires_at=posting.expires_at,
        provider_metadata=posting.provider_metadata,
        max_description_chars=max_description_chars,
    )
    if posting.description_truncated:
        revalidated = replace(revalidated, description_truncated=True)
    return revalidated


def _upsert_once(
    session: Session,
    *,
    source: CompanyCareerSource,
    company: Company | None,
    posting: NormalizedJobPosting,
    scan_started_at: datetime,
) -> tuple[str, str | None]:
    content_hash = compute_content_hash(posting)
    fingerprint = compute_dedupe_fingerprint(
        company.name if company is not None else "", posting
    )
    existing = (
        session.query(JobPosting)
        .filter(
            JobPosting.career_source_id == source.id,
            JobPosting.external_posting_id == posting.external_posting_id,
        )
        .one_or_none()
    )
    now = datetime.now(timezone.utc)

    if existing is None:
        record = JobPosting(
            company_id=source.company_id,
            career_source_id=source.id,
            provider=source.provider,
            external_posting_id=posting.external_posting_id,
            title=posting.title,
            description=posting.description,
            description_truncated=posting.description_truncated,
            location_text=posting.location_text,
            city=posting.city,
            region=posting.region,
            country_code=posting.country_code,
            workplace_type=posting.workplace_type,
            employment_type=posting.employment_type,
            department=posting.department,
            salary_text=posting.salary_text,
            posted_at=posting.posted_at,
            expires_at=posting.expires_at,
            apply_url=posting.apply_url,
            source_url=posting.source_url,
            content_hash=content_hash,
            dedupe_fingerprint=fingerprint,
            status="active",
            first_seen_at=scan_started_at,
            last_seen_at=scan_started_at,
            provider_metadata=posting.provider_metadata,
            created_at=now,
            updated_at=now,
        )
        session.add(record)
        session.flush()
        return "created", record.id

    changed = existing.content_hash != content_hash
    if changed or existing.status != "active":
        existing.title = posting.title
        existing.description = posting.description
        existing.description_truncated = posting.description_truncated
        existing.location_text = posting.location_text
        existing.city = posting.city
        existing.region = posting.region
        existing.country_code = posting.country_code
        existing.workplace_type = posting.workplace_type
        existing.employment_type = posting.employment_type
        existing.department = posting.department
        existing.salary_text = posting.salary_text
        if posting.posted_at is not None:
            existing.posted_at = posting.posted_at
        existing.expires_at = posting.expires_at
        existing.apply_url = posting.apply_url
        existing.source_url = posting.source_url
        existing.content_hash = content_hash
        existing.dedupe_fingerprint = fingerprint
        existing.provider_metadata = posting.provider_metadata
        existing.status = "active"
        existing.updated_at = now
    existing.last_seen_at = scan_started_at
    session.flush()
    return ("updated" if changed else "unchanged"), existing.id


def _has_duplicate_fingerprint(
    session: Session, *, fingerprint: str, posting_id: str
) -> bool:
    return (
        session.query(JobPosting.id)
        .filter(
            JobPosting.dedupe_fingerprint == fingerprint,
            JobPosting.id != posting_id,
            JobPosting.status == "active",
        )
        .first()
        is not None
    )


def ingest_postings(
    session: Session,
    *,
    source: CompanyCareerSource,
    postings: list[NormalizedJobPosting],
    scan_started_at: datetime,
    max_description_chars: int,
    should_stop: Callable[[], None] | None = None,
) -> IngestionStats:
    stats = IngestionStats()
    company = session.get(Company, source.company_id)

    for raw in postings:
        if should_stop is not None:
            should_stop()
        stats.seen += 1
        try:
            posting = _revalidate(
                raw, max_description_chars=max_description_chars
            )
        except InvalidJobPostingError:
            stats.skipped_invalid += 1
            continue
        except (TypeError, ValueError):
            stats.skipped_invalid += 1
            continue

        try:
            with session.begin_nested():
                outcome, posting_id = _upsert_once(
                    session,
                    source=source,
                    company=company,
                    posting=posting,
                    scan_started_at=scan_started_at,
                )
                if posting_id is not None:
                    fingerprint = compute_dedupe_fingerprint(
                        company.name if company is not None else "", posting
                    )
                    if _has_duplicate_fingerprint(
                        session,
                        fingerprint=fingerprint,
                        posting_id=posting_id,
                    ):
                        stats.duplicates_detected += 1
        except IntegrityError:
            # A concurrent insert won the unique key race. Re-read and
            # update in a fresh savepoint instead of failing the scan.
            try:
                with session.begin_nested():
                    outcome, posting_id = _upsert_once(
                        session,
                        source=source,
                        company=company,
                        posting=posting,
                        scan_started_at=scan_started_at,
                    )
            except IntegrityError:
                stats.skipped_errors += 1
                continue
        except Exception as exc:
            stats.skipped_errors += 1
            logger.warning(
                "job_discovery_ingest_failed source_id=%s error_type=%s",
                source.id,
                type(exc).__name__,
            )
            continue

        if outcome == "created":
            stats.created += 1
        elif outcome == "updated":
            stats.updated += 1
        else:
            stats.unchanged += 1

    return stats


def mark_missing_postings_stale(
    session: Session,
    *,
    source_id: str,
    scan_started_at: datetime,
) -> int:
    """Mark unseen active postings stale after a fully successful fetch."""
    result = session.execute(
        update(JobPosting)
        .where(
            JobPosting.career_source_id == source_id,
            JobPosting.status == "active",
            JobPosting.last_seen_at < scan_started_at,
        )
        .values(status="stale", updated_at=datetime.now(timezone.utc))
    )
    return int(result.rowcount or 0)


def mark_source_postings_stale(session: Session, *, source_id: str) -> int:
    bind = session.get_bind()
    if getattr(getattr(bind, "dialect", None), "name", "") == (
        "postgresql"
    ):
        install_maintenance_deadline(session)
    result = session.execute(
        update(JobPosting)
        .where(
            JobPosting.career_source_id == source_id,
            JobPosting.status == "active",
        )
        .values(status="stale", updated_at=datetime.now(timezone.utc))
    )
    return int(result.rowcount or 0)
