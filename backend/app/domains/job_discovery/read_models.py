"""Read models for job discovery list and detail endpoints."""

from __future__ import annotations

from datetime import datetime
from math import ceil
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.domains.job_discovery.classification import (
    category_group_label,
    category_label,
    classify_category_group,
    classify_experience_level,
    classify_job_category,
    detect_job_flags,
    experience_level_label,
    extract_skills,
)
from app.domains.job_discovery.language import (
    canonical_languages,
    classify_language_requirements,
    matches_language_filter,
    matches_languages_filter,
)
from app.models.job_discovery import (
    Company,
    CompanyCareerSource,
    JobPosting,
    JobScan,
    JobScanSource,
)

MAX_PAGE_SIZE = 100


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _page(total: int, page: int, page_size: int) -> dict[str, Any]:
    return {
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": ceil(total / page_size) if total else 0,
    }


def company_summary(company: Company) -> dict[str, Any]:
    return {
        "company_id": company.id,
        "name": company.name,
        "website": company.website,
        "normalized_domain": company.normalized_domain,
        "industry": company.industry,
        "headquarters": company.headquarters,
        "country_code": company.country_code,
        "is_active": company.is_active,
        "created_at": _iso(company.created_at),
        "updated_at": _iso(company.updated_at),
    }


def company_detail(company: Company) -> dict[str, Any]:
    return company_summary(company)


def source_summary(source: CompanyCareerSource) -> dict[str, Any]:
    return {
        "source_id": source.id,
        "company_id": source.company_id,
        "source_type": source.source_type,
        "provider": source.provider,
        "identifier": source.identifier,
        "region": source.region,
        "base_url": source.base_url,
        "display_name": source.display_name,
        "status": source.status,
        "terms_reviewed": source.terms_reviewed,
        "robots_reviewed": source.robots_reviewed,
        "terms_reference": source.terms_reference,
        "access_restrictions": source.access_restrictions,
        "config": source.config,
        "approved_by_admin_id": source.approved_by_admin_id,
        "approved_at": _iso(source.approved_at),
        "last_scanned_at": _iso(source.last_scanned_at),
        "last_scan_status": source.last_scan_status,
        "created_at": _iso(source.created_at),
        "updated_at": _iso(source.updated_at),
    }


def job_summary(job: JobPosting, company_name: str | None) -> dict[str, Any]:
    category = classify_job_category(job.title, job.description)
    category_group = classify_category_group(job.title, job.description)
    experience_level = classify_experience_level(job.title, job.description)
    flags = detect_job_flags(job.title, job.description)
    metadata = (
        job.provider_metadata
        if isinstance(job.provider_metadata, dict)
        else {}
    )
    provider_updated_at = metadata.get("provider_updated_at")
    return {
        "job_id": job.id,
        "company_id": job.company_id,
        "company_name": company_name,
        "provider": job.provider,
        "title": job.title,
        "description_snippet": (job.description or "")[:300],
        "location_text": job.location_text,
        "city": job.city,
        "region": job.region,
        "country_code": job.country_code,
        "workplace_type": job.workplace_type,
        "employment_type": job.employment_type,
        "department": job.department,
        "salary_text": job.salary_text,
        "posted_at": _iso(job.posted_at),
        "provider_updated_at": (
            provider_updated_at
            if isinstance(provider_updated_at, str)
            else None
        ),
        "expires_at": _iso(job.expires_at),
        "source_url": job.source_url,
        "apply_url": job.apply_url or job.source_url,
        "status": job.status,
        "language": classify_language_requirements(job.description),
        "category": category,
        "category_label": category_label(category),
        "category_group": category_group,
        "category_group_label": category_group_label(category_group),
        "experience_level": experience_level,
        "experience_level_label": experience_level_label(experience_level),
        "visa_sponsorship": flags["visa_sponsorship"],
        "relocation_assistance": flags["relocation_assistance"],
        "education_requirement": flags["education_requirement"],
        "experience_requirement": flags["experience_requirement"],
        "experience_min_years": flags["experience_min_years"],
        "salary_disclosed": bool(job.salary_text),
        "skills": extract_skills(job.title, job.description),
        "first_seen_at": _iso(job.first_seen_at),
        "last_seen_at": _iso(job.last_seen_at),
    }


def job_detail(job: JobPosting, company_name: str | None) -> dict[str, Any]:
    data = job_summary(job, company_name)
    data.update(
        {
            "description": job.description,
            "description_truncated": job.description_truncated,
            "apply_url": job.apply_url or job.source_url,
            "created_at": _iso(job.created_at),
            "updated_at": _iso(job.updated_at),
        }
    )
    return data


def scan_source_summary(row: JobScanSource) -> dict[str, Any]:
    return {
        "scan_source_id": row.id,
        "career_source_id": row.career_source_id,
        "company_id": row.company_id,
        "company_name": row.company_name,
        "provider": row.provider,
        "identifier": row.identifier,
        "region": row.region,
        "status": row.status,
        "http_status": row.http_status,
        "postings_fetched": row.postings_fetched,
        "postings_created": row.postings_created,
        "postings_updated": row.postings_updated,
        "postings_unchanged": row.postings_unchanged,
        "duplicates_detected": row.duplicates_detected,
        "error_code": row.error_code,
        "error_message": row.error_message,
        "started_at": _iso(row.started_at),
        "finished_at": _iso(row.finished_at),
    }


def _terminal_reason(scan: JobScan) -> str:
    summary = (scan.error_summary or "").lower()
    if summary.startswith("scan cancelled"):
        return "cancelled"
    if summary.startswith("scan timed out"):
        return "timed_out"
    if scan.status == "completed":
        return "completed"
    if scan.status == "completed_with_errors":
        return "partial"
    if scan.status == "running":
        return "running"
    if (
        scan.postings_created
        + scan.postings_updated
        + scan.postings_unchanged
        > 0
    ):
        return "partial"
    return "failed"


def scan_summary(scan: JobScan) -> dict[str, Any]:
    return {
        "scan_id": scan.id,
        "initiated_by_user_id": scan.initiated_by_user_id,
        "trigger": scan.trigger,
        "status": scan.status,
        "terminal_reason": _terminal_reason(scan),
        "scope_company_id": scan.scope_company_id,
        "scope_career_source_id": scan.scope_career_source_id,
        "started_at": _iso(scan.started_at),
        "finished_at": _iso(scan.finished_at),
        "sources_total": scan.sources_total,
        "sources_succeeded": scan.sources_succeeded,
        "sources_failed": scan.sources_failed,
        "postings_seen": scan.postings_seen,
        "postings_created": scan.postings_created,
        "postings_updated": scan.postings_updated,
        "postings_unchanged": scan.postings_unchanged,
        "duplicates_detected": scan.duplicates_detected,
        "error_summary": scan.error_summary,
        "created_at": _iso(scan.created_at),
    }


def list_companies(
    session: Session,
    *,
    q: str | None,
    country_code: str | None,
    is_active: bool | None,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    query = session.query(Company)
    if q:
        term = f"%{q.strip()}%"
        query = query.filter(
            or_(
                Company.name.ilike(term),
                Company.industry.ilike(term),
                Company.headquarters.ilike(term),
                Company.normalized_domain.ilike(term),
            )
        )
    if country_code:
        query = query.filter(Company.country_code == country_code.upper())
    if is_active is not None:
        query = query.filter(Company.is_active.is_(is_active))
    total = query.count()
    rows = (
        query.order_by(Company.name.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    data = _page(total, page, page_size)
    data["items"] = [company_summary(row) for row in rows]
    return data


def get_company(session: Session, company_id: str) -> Company | None:
    return session.get(Company, company_id)


def list_sources(
    session: Session,
    *,
    company_id: str | None,
    status: str | None,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    query = session.query(CompanyCareerSource)
    if company_id:
        query = query.filter(CompanyCareerSource.company_id == company_id)
    if status:
        query = query.filter(CompanyCareerSource.status == status)
    total = query.count()
    rows = (
        query.order_by(CompanyCareerSource.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    data = _page(total, page, page_size)
    data["items"] = [source_summary(row) for row in rows]
    return data


def get_source(
    session: Session, source_id: str
) -> CompanyCareerSource | None:
    return session.get(CompanyCareerSource, source_id)


def list_jobs(
    session: Session,
    *,
    q: str | None,
    company_id: str | None,
    provider: str | None,
    country_code: str | None,
    country_codes: list[str] | None,
    city: str | None,
    region: str | None,
    workplace_type: str | None,
    workplace_types: list[str] | None,
    remote_scope: str | None,
    employment_type: str | None,
    status: str | None,
    language: str | None,
    languages: list[str] | None,
    language_status: str,
    category: str | None,
    categories: list[str] | None,
    experience_level: str | None,
    has_salary: bool | None,
    visa_sponsorship: bool | None,
    relocation_assistance: bool | None,
    education_requirement: str | None,
    experience_requirement: str | None,
    posted_after: datetime | None,
    posted_before: datetime | None,
    sort: str,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    query = (
        session.query(JobPosting, Company.name)
        .join(Company, JobPosting.company_id == Company.id)
        .filter(Company.is_active.is_(True))
    )
    if q:
        term = f"%{q.strip()}%"
        query = query.filter(
            or_(
                JobPosting.title.ilike(term),
                Company.name.ilike(term),
                JobPosting.location_text.ilike(term),
                JobPosting.city.ilike(term),
                JobPosting.description.ilike(term),
            )
        )
    if company_id:
        query = query.filter(JobPosting.company_id == company_id)
    if provider:
        query = query.filter(JobPosting.provider == provider)
    country_values = [
        code.strip().upper()
        for code in (country_codes or [])
        if len((code or "").strip()) == 2
    ]
    if country_code:
        country_values.append(country_code.upper())
    country_values = list(dict.fromkeys(country_values))
    if country_values:
        query = query.filter(JobPosting.country_code.in_(country_values))
    if city:
        query = query.filter(JobPosting.city.ilike(f"%{city.strip()}%"))
    if region:
        query = query.filter(JobPosting.region.ilike(f"%{region.strip()}%"))
    workplace_values = [
        value.strip().lower()
        for value in (workplace_types or [])
        if value.strip()
    ]
    if workplace_type:
        workplace_values.append(workplace_type)
    workplace_values = list(dict.fromkeys(workplace_values))
    if workplace_values:
        query = query.filter(JobPosting.workplace_type.in_(workplace_values))
    if remote_scope == "worldwide":
        query = query.filter(
            JobPosting.workplace_type == "remote",
            JobPosting.country_code.is_(None),
        )
    elif remote_scope == "location_restricted":
        query = query.filter(
            JobPosting.workplace_type == "remote",
            JobPosting.country_code.is_not(None),
        )
    if employment_type:
        query = query.filter(
            JobPosting.employment_type == employment_type
        )
    if status:
        query = query.filter(JobPosting.status == status)
    if posted_after:
        query = query.filter(JobPosting.posted_at >= posted_after)
    if posted_before:
        query = query.filter(JobPosting.posted_at <= posted_before)

    if sort == "posted":
        ordering = (
            JobPosting.posted_at.desc().nullslast(),
            JobPosting.first_seen_at.desc(),
        )
    else:
        ordering = (JobPosting.first_seen_at.desc(),)

    selected_languages = canonical_languages(languages)
    use_language_list = bool(selected_languages)
    selected_categories = list(dict.fromkeys(
        value.strip()
        for value in (categories or [])
        if value and value.strip()
    ))
    if category and category not in selected_categories:
        selected_categories.append(category)
    advanced_filter = bool(
        use_language_list
        or language
        or language_status != "any"
        or selected_categories
        or experience_level
        or has_salary is not None
        or visa_sponsorship is not None
        or relocation_assistance is not None
        or education_requirement
        or experience_requirement
    )

    if advanced_filter:
        # These fields are derived from title/description. No migration is
        # required; classify in Python before pagination so totals are exact.
        all_rows = query.order_by(*ordering, JobPosting.id.asc()).all()
        filtered_rows = []
        for job, name in all_rows:
            if use_language_list:
                info = classify_language_requirements(job.description)
                if not matches_languages_filter(
                    info, selected_languages, status=language_status
                ):
                    continue
            elif language:
                info = classify_language_requirements(job.description)
                if not matches_language_filter(info, language):
                    continue
                if language_status != "any" and not matches_languages_filter(
                    info, [], status=language_status
                ):
                    continue
            elif language_status != "any":
                info = classify_language_requirements(job.description)
                if not matches_languages_filter(
                    info, [], status=language_status
                ):
                    continue

            if selected_categories and classify_category_group(
                job.title, job.description
            ) not in selected_categories:
                continue
            if experience_level and classify_experience_level(
                job.title, job.description
            ) != experience_level:
                continue

            flags = detect_job_flags(job.title, job.description)
            if has_salary is not None and bool(job.salary_text) != has_salary:
                continue
            if (
                visa_sponsorship is not None
                and flags["visa_sponsorship"] != visa_sponsorship
            ):
                continue
            if (
                relocation_assistance is not None
                and flags["relocation_assistance"] != relocation_assistance
            ):
                continue
            if education_requirement:
                detected = str(flags["education_requirement"] or "").lower()
                if education_requirement.strip().lower() not in detected:
                    continue
            if experience_requirement:
                detected = str(flags["experience_requirement"] or "").lower()
                if experience_requirement.strip().lower() not in detected:
                    continue
            filtered_rows.append((job, name))

        total = len(filtered_rows)
        start = (page - 1) * page_size
        rows = filtered_rows[start : start + page_size]
    else:
        total = query.count()
        rows = (
            query.order_by(*ordering, JobPosting.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )

    data = _page(total, page, page_size)
    data["items"] = [job_summary(job, name) for job, name in rows]
    return data


def get_job(session: Session, job_id: str) -> tuple[JobPosting, str] | None:
    row = (
        session.query(JobPosting, Company.name)
        .join(Company, JobPosting.company_id == Company.id)
        .filter(JobPosting.id == job_id)
        .one_or_none()
    )
    return row


def list_scans(
    session: Session,
    *,
    user_id: str | None,
    is_admin: bool,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    query = session.query(JobScan)
    if not is_admin:
        query = query.filter(JobScan.initiated_by_user_id == user_id)
    total = query.count()
    rows = (
        query.order_by(JobScan.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    data = _page(total, page, page_size)
    data["items"] = [scan_summary(row) for row in rows]
    return data


def get_scan(
    session: Session,
    scan_id: str,
    *,
    user_id: str | None,
    is_admin: bool,
) -> JobScan | None:
    scan = session.get(JobScan, scan_id)
    if scan is None:
        return None
    if not is_admin and scan.initiated_by_user_id != user_id:
        return None
    return scan


def scan_sources(session: Session, scan_id: str) -> list[JobScanSource]:
    return (
        session.query(JobScanSource)
        .filter(JobScanSource.scan_id == scan_id)
        .order_by(JobScanSource.started_at.asc())
        .all()
    )


def scan_detail(
    scan: JobScan, sources: list[JobScanSource]
) -> dict[str, Any]:
    data = scan_summary(scan)
    data["sources"] = [scan_source_summary(row) for row in sources]
    return data
