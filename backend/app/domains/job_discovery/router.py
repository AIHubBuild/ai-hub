"""Job discovery API routes.

All non-admin endpoints require a verified email. Company and source
configuration requires a verified administrator. Job scans are
user-owned; cross-user scan access returns 404. No external content is
executed or rendered by these endpoints.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.ai_core import AICore, get_ai_core
from app.core.access import require_complete_profile, require_verified_email
from app.core.config import Settings, get_app_settings
from app.core.security import AuthUser
from app.db.session import get_db
from app.domains.job_discovery import matching, read_models, service, scans
from app.domains.job_discovery.dependencies import (
    require_job_discovery_admin,
)
from app.domains.job_discovery.schemas import (
    CareerSourceCreate,
    CareerSourceUpdate,
    CompanyCreate,
    CompanyUpdate,
    JobMatchRequest,
    ScanCreate,
    SourceApproveRequest,
    SourceDisableRequest,
    SourceRejectRequest,
)
from app.domains.resume_ats.service import ResumeNotFoundError

router = APIRouter(prefix="/job-discovery", tags=["job-discovery"])

JobStatus = Literal["active", "stale", "closed"]
SourceStatus = Literal["pending", "approved", "rejected", "disabled"]
SortOrder = Literal["newest", "posted"]
LanguageFilter = Literal["english", "german", "english_or_german"]
LanguageStatus = Literal["any", "mandatory", "preferred", "optional", "unspecified"]


def _error(
    status_code: int,
    message: str,
    headers: dict | None = None,
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"success": False, "message": message},
        headers=headers,
    )


def _not_found(message: str) -> HTTPException:
    return _error(404, message)


def _company_data(company) -> dict:
    return read_models.company_detail(company)


def _source_data(source) -> dict:
    return read_models.source_summary(source)


def _scan_data(session: Session, scan) -> dict:
    return read_models.scan_detail(
        scan, read_models.scan_sources(session, scan.id)
    )


@router.post("/companies", status_code=201)
def create_company(
    body: CompanyCreate,
    admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    try:
        company = service.create_company(session, admin, body)
    except service.DuplicateCompanyError as exc:
        raise _error(409, str(exc)) from exc
    return {
        "success": True,
        "message": "Company created.",
        "data": _company_data(company),
    }


@router.patch("/companies/{company_id}")
def update_company(
    company_id: UUID,
    body: CompanyUpdate,
    admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    try:
        company = service.update_company(
            session, admin, str(company_id), body
        )
    except service.CompanyNotFoundError as exc:
        raise _not_found("Company not found.") from exc
    except service.DuplicateCompanyError as exc:
        raise _error(409, str(exc)) from exc
    return {
        "success": True,
        "message": "Company updated.",
        "data": _company_data(company),
    }


@router.get("/companies")
def list_companies(
    q: str | None = Query(None, max_length=100),
    country_code: str | None = Query(None, max_length=2),
    is_active: bool | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(
        25, ge=1, le=read_models.MAX_PAGE_SIZE
    ),
    _user: AuthUser = Depends(require_verified_email),
    session: Session = Depends(get_db),
) -> dict:
    return {
        "success": True,
        "message": "Companies retrieved.",
        "data": read_models.list_companies(
            session,
            q=q,
            country_code=country_code,
            is_active=is_active,
            page=page,
            page_size=page_size,
        ),
    }


@router.get("/companies/{company_id}")
def get_company(
    company_id: UUID,
    _user: AuthUser = Depends(require_verified_email),
    session: Session = Depends(get_db),
) -> dict:
    company = read_models.get_company(session, str(company_id))
    if company is None:
        raise _not_found("Company not found.")
    return {
        "success": True,
        "message": "Company retrieved.",
        "data": _company_data(company),
    }


@router.post("/companies/{company_id}/sources", status_code=201)
def create_source(
    company_id: UUID,
    body: CareerSourceCreate,
    admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    try:
        source = service.create_source(
            session, admin, str(company_id), body
        )
    except service.CompanyNotFoundError as exc:
        raise _not_found("Company not found.") from exc
    except service.DuplicateSourceError as exc:
        raise _error(409, str(exc)) from exc
    except service.InvalidSourceError as exc:
        raise _error(400, str(exc)) from exc
    return {
        "success": True,
        "message": "Career source created.",
        "data": _source_data(source),
    }


@router.get("/companies/{company_id}/sources")
def list_company_sources(
    company_id: UUID,
    status: SourceStatus | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(
        25, ge=1, le=read_models.MAX_PAGE_SIZE
    ),
    _admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    return {
        "success": True,
        "message": "Career sources retrieved.",
        "data": read_models.list_sources(
            session,
            company_id=str(company_id),
            status=status,
            page=page,
            page_size=page_size,
        ),
    }


@router.get("/sources")
def list_sources(
    company_id: UUID | None = None,
    status: SourceStatus | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(
        25, ge=1, le=read_models.MAX_PAGE_SIZE
    ),
    _admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    return {
        "success": True,
        "message": "Career sources retrieved.",
        "data": read_models.list_sources(
            session,
            company_id=str(company_id) if company_id else None,
            status=status,
            page=page,
            page_size=page_size,
        ),
    }


@router.get("/sources/{source_id}")
def get_source(
    source_id: UUID,
    _admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    source = read_models.get_source(session, str(source_id))
    if source is None:
        raise _not_found("Career source not found.")
    return {
        "success": True,
        "message": "Career source retrieved.",
        "data": _source_data(source),
    }


@router.patch("/sources/{source_id}")
def update_source(
    source_id: UUID,
    body: CareerSourceUpdate,
    admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    try:
        source = service.update_source(
            session, admin, str(source_id), body
        )
    except service.SourceNotFoundError as exc:
        raise _not_found("Career source not found.") from exc
    except service.DuplicateSourceError as exc:
        raise _error(409, str(exc)) from exc
    except service.InvalidSourceError as exc:
        raise _error(400, str(exc)) from exc
    return {
        "success": True,
        "message": "Career source updated.",
        "data": _source_data(source),
    }


@router.post("/sources/{source_id}/approve")
def approve_source(
    source_id: UUID,
    body: SourceApproveRequest,
    admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    try:
        source = service.approve_source(
            session, admin, str(source_id), body
        )
    except service.SourceNotFoundError as exc:
        raise _not_found("Career source not found.") from exc
    except service.InvalidSourceError as exc:
        raise _error(400, str(exc)) from exc
    return {
        "success": True,
        "message": "Career source approved.",
        "data": _source_data(source),
    }


@router.post("/sources/{source_id}/reject")
def reject_source(
    source_id: UUID,
    body: SourceRejectRequest,
    admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    try:
        source = service.reject_source(
            session, admin, str(source_id), body
        )
    except service.SourceNotFoundError as exc:
        raise _not_found("Career source not found.") from exc
    return {
        "success": True,
        "message": "Career source rejected.",
        "data": _source_data(source),
    }


@router.post("/sources/{source_id}/disable")
def disable_source(
    source_id: UUID,
    body: SourceDisableRequest,
    admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    try:
        source = service.disable_source(
            session, admin, str(source_id), body
        )
    except service.SourceNotFoundError as exc:
        raise _not_found("Career source not found.") from exc
    return {
        "success": True,
        "message": "Career source disabled.",
        "data": _source_data(source),
    }


@router.get("/jobs")
def list_jobs(
    q: str | None = Query(None, max_length=100),
    company_id: UUID | None = None,
    provider: str | None = Query(None, max_length=32),
    country_code: str | None = Query(None, max_length=2),
    country_codes: list[str] | None = Query(None),
    city: str | None = Query(None, max_length=200),
    region: str | None = Query(None, max_length=200),
    workplace_type: Literal[
        "onsite", "hybrid", "remote", "unknown"
    ] | None = None,
    workplace_types: list[str] | None = Query(None),
    remote_scope: Literal["worldwide", "location_restricted"] | None = None,
    employment_type: str | None = Query(None, max_length=64),
    status: JobStatus | None = "active",
    language: LanguageFilter | None = None,
    languages: list[str] | None = Query(None),
    language_status: LanguageStatus = "any",
    category: str | None = Query(None, max_length=64),
    categories: list[str] | None = Query(None),
    experience_level: str | None = Query(None, max_length=32),
    has_salary: bool | None = None,
    visa_sponsorship: bool | None = None,
    relocation_assistance: bool | None = None,
    education_requirement: str | None = Query(None, max_length=100),
    experience_requirement: str | None = Query(None, max_length=100),
    posted_after: datetime | None = None,
    posted_before: datetime | None = None,
    sort: SortOrder = "newest",
    page: int = Query(1, ge=1),
    page_size: int = Query(
        25, ge=1, le=read_models.MAX_PAGE_SIZE
    ),
    _user: AuthUser = Depends(require_verified_email),
    session: Session = Depends(get_db),
) -> dict:
    return {
        "success": True,
        "message": "Jobs retrieved.",
        "data": read_models.list_jobs(
            session,
            q=q,
            company_id=str(company_id) if company_id else None,
            provider=provider,
            country_code=country_code,
            country_codes=country_codes,
            city=city,
            region=region,
            workplace_type=workplace_type,
            workplace_types=workplace_types,
            remote_scope=remote_scope,
            employment_type=employment_type,
            status=status,
            language=language,
            languages=languages,
            language_status=language_status,
            category=category,
            categories=categories,
            experience_level=experience_level,
            has_salary=has_salary,
            visa_sponsorship=visa_sponsorship,
            relocation_assistance=relocation_assistance,
            education_requirement=education_requirement,
            experience_requirement=experience_requirement,
            posted_after=posted_after,
            posted_before=posted_before,
            sort=sort,
            page=page,
            page_size=page_size,
        ),
    }


@router.get("/jobs/{job_id}")
def get_job(
    job_id: UUID,
    _user: AuthUser = Depends(require_verified_email),
    session: Session = Depends(get_db),
) -> dict:
    row = read_models.get_job(session, str(job_id))
    if row is None:
        raise _not_found("Job posting not found.")
    job, company_name = row
    return {
        "success": True,
        "message": "Job posting retrieved.",
        "data": read_models.job_detail(job, company_name),
    }


@router.post("/jobs/{job_id}/match")
def match_job(
    job_id: UUID,
    body: JobMatchRequest,
    user: AuthUser = Depends(require_complete_profile),
    session: Session = Depends(get_db),
    ai_core: AICore = Depends(get_ai_core),
) -> dict:
    try:
        report = matching.match_job(
            ai_core,
            session,
            job_id=str(job_id),
            resume_id=str(body.resume_id),
            user_id=user.id,
            style_notes=body.style_notes,
        )
    except matching.JobNotFoundError as exc:
        raise _not_found("Job posting not found.") from exc
    except ResumeNotFoundError as exc:
        raise _not_found("Resume not found.") from exc
    except matching.JobMatchProviderNotAvailableError as exc:
        raise _error(503, str(exc)) from exc
    except matching.JobMatchProviderUnavailableError as exc:
        raise _error(502, str(exc)) from exc
    return {
        "success": True,
        "message": "CV match completed.",
        "data": report,
    }


@router.post("/scans", status_code=201)
def create_scan(
    body: ScanCreate,
    user: AuthUser = Depends(require_verified_email),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict:
    try:
        scan = scans.create_manual_scan(
            session,
            user,
            company_id=str(body.company_id) if body.company_id else None,
            career_source_id=(
                str(body.career_source_id)
                if body.career_source_id
                else None
            ),
            settings=settings,
        )
    except scans.ScanCooldownError as exc:
        raise _error(
            429,
            "A manual scan was started recently. Try again later.",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except scans.NoApprovedSourcesError as exc:
        raise _error(409, str(exc)) from exc
    except scans.ScanLimitError as exc:
        raise _error(409, str(exc)) from exc
    except scans.ConnectorsUnavailableError as exc:
        raise _error(503, str(exc)) from exc
    except scans.DeadlineGuardUnavailableError as exc:
        raise _error(
            503,
            "Job discovery deadline enforcement is unavailable.",
        ) from exc
    return {
        "success": True,
        "message": "Job scan completed.",
        "data": _scan_data(session, scan),
    }


@router.get("/scans")
def list_scans(
    page: int = Query(1, ge=1),
    page_size: int = Query(
        25, ge=1, le=read_models.MAX_PAGE_SIZE
    ),
    user: AuthUser = Depends(require_verified_email),
    session: Session = Depends(get_db),
) -> dict:
    return {
        "success": True,
        "message": "Job scans retrieved.",
        "data": read_models.list_scans(
            session,
            user_id=user.id,
            is_admin=False,
            page=page,
            page_size=page_size,
        ),
    }


@router.get("/scans/{scan_id}")
def get_scan(
    scan_id: UUID,
    user: AuthUser = Depends(require_verified_email),
    session: Session = Depends(get_db),
) -> dict:
    scan = read_models.get_scan(
        session,
        str(scan_id),
        user_id=user.id,
        is_admin=False,
    )
    if scan is None:
        raise _not_found("Job scan not found.")
    return {
        "success": True,
        "message": "Job scan retrieved.",
        "data": _scan_data(session, scan),
    }


@router.post("/scans/{scan_id}/cancel")
def cancel_scan(
    scan_id: UUID,
    user: AuthUser = Depends(require_verified_email),
    session: Session = Depends(get_db),
) -> dict:
    try:
        scan = scans.cancel_scan(session, user, scan_id=str(scan_id))
    except scans.ScanNotFoundError as exc:
        raise _not_found("Job scan not found.") from exc
    except scans.ScanPersistenceCommittedError as exc:
        raise _error(
            409,
            "Job scan has committed results and cannot be cancelled.",
        ) from exc
    except scans.ScanTerminalError as exc:
        raise _error(409, "Job scan is already terminal.") from exc
    return {
        "success": True,
        "message": "Job scan cancelled.",
        "data": _scan_data(session, scan),
    }


@router.get("/admin/scans")
def admin_list_scans(
    page: int = Query(1, ge=1),
    page_size: int = Query(
        25, ge=1, le=read_models.MAX_PAGE_SIZE
    ),
    _admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    return {
        "success": True,
        "message": "All job scans retrieved.",
        "data": read_models.list_scans(
            session,
            user_id=None,
            is_admin=True,
            page=page,
            page_size=page_size,
        ),
    }


@router.get("/admin/scans/{scan_id}")
def admin_get_scan(
    scan_id: UUID,
    _admin: AuthUser = Depends(require_job_discovery_admin),
    session: Session = Depends(get_db),
) -> dict:
    scan = read_models.get_scan(
        session,
        str(scan_id),
        user_id=None,
        is_admin=True,
    )
    if scan is None:
        raise _not_found("Job scan not found.")
    return {
        "success": True,
        "message": "Job scan retrieved.",
        "data": _scan_data(session, scan),
    }
