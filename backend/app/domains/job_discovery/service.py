"""Admin-managed company directory and approved career sources."""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlsplit

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import add_admin_audit_event
from app.core.security import AuthUser
from app.domains.job_discovery.http_safety import (
    UnsafeUrlError,
    validate_provider_base_url,
    validate_url_syntax,
)
from app.domains.job_discovery.ingestion import mark_source_postings_stale
from app.domains.job_discovery.schemas import (
    CareerSourceCreate,
    CareerSourceUpdate,
    CompanyCreate,
    CompanyUpdate,
    SourceApproveRequest,
    SourceDisableRequest,
    SourceRejectRequest,
)
from app.models.job_discovery import Company, CompanyCareerSource


class CompanyNotFoundError(KeyError):
    """No company exists under the requested id."""


class SourceNotFoundError(KeyError):
    """No career source exists under the requested id."""


class DuplicateCompanyError(ValueError):
    """Another company already uses the normalized domain."""


class DuplicateSourceError(ValueError):
    """Another source already uses the provider/identifier/region."""


class InvalidSourceError(ValueError):
    """A source configuration is invalid or cannot be approved."""


def normalize_domain(website: str | None) -> str | None:
    if not website:
        return None
    parsed = urlsplit(website)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return None
    if host.startswith("www."):
        host = host[4:]
    return host[:255] or None


def _audit(
    session: Session,
    admin: AuthUser,
    *,
    action: str,
    target_type: str,
    target_id: str,
    details: dict | None = None,
    reason: str | None = None,
) -> None:
    add_admin_audit_event(
        session,
        actor_user_id=admin.id,
        admin_user_id=admin.id,
        actor_is_admin=True,
        action=action,
        target_type=target_type,
        target_id=target_id,
        success=True,
        reason=reason,
        details=details,
    )


def _commit(session: Session) -> None:
    try:
        session.commit()
    except Exception:
        session.rollback()
        raise


def _validate_identity(
    *,
    source_type: str,
    provider: str,
    identifier: str,
    region: str,
    base_url: str | None,
) -> None:
    if not source_type:
        raise InvalidSourceError("source_type is required.")
    if not provider:
        raise InvalidSourceError("provider is required.")
    if not identifier:
        raise InvalidSourceError("identifier is required.")
    if not region:
        raise InvalidSourceError("region is required.")

    if source_type == "ats_api":
        if provider == "custom":
            raise InvalidSourceError(
                "ats_api sources require a supported ATS provider."
            )
        if base_url:
            try:
                validate_provider_base_url(provider, base_url)
            except UnsafeUrlError as exc:
                raise InvalidSourceError(
                    "ATS base_url is not allowed for this provider."
                ) from exc
        return

    if source_type == "career_page":
        if provider != "custom":
            raise InvalidSourceError(
                "career_page sources require provider='custom'."
            )
        if not base_url:
            raise InvalidSourceError("career_page sources require base_url.")
        try:
            validate_url_syntax(base_url, require_https=True)
        except UnsafeUrlError as exc:
            raise InvalidSourceError(
                "career_page base_url must be a public https URL."
            ) from exc
        return

    raise InvalidSourceError("Unsupported source_type.")


def _duplicate_source_exists(
    session: Session,
    *,
    provider: str,
    identifier: str,
    region: str,
    exclude_id: str | None = None,
) -> bool:
    query = session.query(CompanyCareerSource.id).filter(
        CompanyCareerSource.provider == provider,
        CompanyCareerSource.identifier == identifier,
        CompanyCareerSource.region == region,
    )
    if exclude_id is not None:
        query = query.filter(CompanyCareerSource.id != exclude_id)
    return query.first() is not None


def create_company(
    session: Session, admin: AuthUser, payload: CompanyCreate
) -> Company:
    domain = normalize_domain(payload.website)
    if domain and (
        session.query(Company.id)
        .filter(Company.normalized_domain == domain)
        .first()
        is not None
    ):
        raise DuplicateCompanyError("A company with this website exists.")

    company = Company(
        name=payload.name,
        website=payload.website,
        normalized_domain=domain,
        industry=payload.industry,
        headquarters=payload.headquarters,
        country_code=payload.country_code,
        is_active=payload.is_active,
        created_by_admin_id=admin.id,
    )
    session.add(company)
    session.flush()
    _audit(
        session,
        admin,
        action="job_discovery.company.created",
        target_type="job_discovery_company",
        target_id=company.id,
        details={
            "name": company.name,
            "normalized_domain": company.normalized_domain,
            "is_active": company.is_active,
        },
    )
    try:
        _commit(session)
    except IntegrityError as exc:
        raise DuplicateCompanyError(
            "A company with this website exists."
        ) from exc
    session.refresh(company)
    return company


def update_company(
    session: Session,
    admin: AuthUser,
    company_id: str,
    payload: CompanyUpdate,
) -> Company:
    company = session.get(Company, company_id)
    if company is None:
        raise CompanyNotFoundError(company_id)

    fields = payload.model_fields_set
    changed: list[str] = []
    old_domain = company.normalized_domain

    if "name" in fields and payload.name is not None:
        company.name = payload.name
        changed.append("name")
    if "website" in fields:
        company.website = payload.website
        company.normalized_domain = normalize_domain(payload.website)
        changed.append("website")
    if "industry" in fields:
        company.industry = payload.industry
        changed.append("industry")
    if "headquarters" in fields:
        company.headquarters = payload.headquarters
        changed.append("headquarters")
    if "country_code" in fields:
        company.country_code = payload.country_code
        changed.append("country_code")
    if "is_active" in fields and payload.is_active is not None:
        company.is_active = payload.is_active
        changed.append("is_active")

    if company.normalized_domain and company.normalized_domain != old_domain:
        duplicate = (
            session.query(Company.id)
            .filter(
                Company.normalized_domain == company.normalized_domain,
                Company.id != company.id,
            )
            .first()
        )
        if duplicate is not None:
            raise DuplicateCompanyError(
                "A company with this website exists."
            )

    company.updated_at = datetime.now(timezone.utc)
    _audit(
        session,
        admin,
        action="job_discovery.company.updated",
        target_type="job_discovery_company",
        target_id=company.id,
        details={"changed_fields": changed},
    )
    try:
        _commit(session)
    except IntegrityError as exc:
        raise DuplicateCompanyError(
            "A company with this website exists."
        ) from exc
    session.refresh(company)
    return company


def create_source(
    session: Session,
    admin: AuthUser,
    company_id: str,
    payload: CareerSourceCreate,
) -> CompanyCareerSource:
    company = session.get(Company, company_id)
    if company is None:
        raise CompanyNotFoundError(company_id)
    if not company.is_active:
        raise InvalidSourceError("Company is inactive.")

    _validate_identity(
        source_type=payload.source_type,
        provider=payload.provider,
        identifier=payload.identifier,
        region=payload.region,
        base_url=payload.base_url,
    )
    if _duplicate_source_exists(
        session,
        provider=payload.provider,
        identifier=payload.identifier,
        region=payload.region,
    ):
        raise DuplicateSourceError(
            "A source with this provider, identifier, and region exists."
        )

    source = CompanyCareerSource(
        company_id=company.id,
        source_type=payload.source_type,
        provider=payload.provider,
        identifier=payload.identifier,
        region=payload.region,
        base_url=payload.base_url,
        display_name=payload.display_name,
        status="pending",
        terms_reviewed=payload.terms_reviewed,
        robots_reviewed=payload.robots_reviewed,
        terms_reference=payload.terms_reference,
        access_restrictions=payload.access_restrictions,
        config=payload.config,
        created_by_admin_id=admin.id,
    )
    session.add(source)
    session.flush()
    _audit(
        session,
        admin,
        action="job_discovery.source.created",
        target_type="job_discovery_source",
        target_id=source.id,
        details={
            "provider": source.provider,
            "source_type": source.source_type,
            "status": source.status,
        },
    )
    try:
        _commit(session)
    except IntegrityError as exc:
        raise DuplicateSourceError(
            "A source with this provider, identifier, and region exists."
        ) from exc
    session.refresh(source)
    return source


def update_source(
    session: Session,
    admin: AuthUser,
    source_id: str,
    payload: CareerSourceUpdate,
) -> CompanyCareerSource:
    source = session.get(CompanyCareerSource, source_id)
    if source is None:
        raise SourceNotFoundError(source_id)

    fields = payload.model_fields_set
    old_status = source.status
    changed: list[str] = []
    approval_relevant = False

    for name in ("source_type", "provider", "identifier", "region", "base_url"):
        if name in fields:
            value = getattr(payload, name)
            setattr(source, name, value)
            changed.append(name)
            approval_relevant = True

    _validate_identity(
        source_type=source.source_type,
        provider=source.provider,
        identifier=source.identifier,
        region=source.region,
        base_url=source.base_url,
    )

    for name in (
        "display_name",
        "terms_reviewed",
        "robots_reviewed",
        "terms_reference",
        "access_restrictions",
        "config",
    ):
        if name in fields:
            value = getattr(payload, name)
            setattr(source, name, value)
            changed.append(name)
            if name in {
                "terms_reviewed",
                "robots_reviewed",
                "terms_reference",
            }:
                approval_relevant = True

    if _duplicate_source_exists(
        session,
        provider=source.provider,
        identifier=source.identifier,
        region=source.region,
        exclude_id=source.id,
    ):
        raise DuplicateSourceError(
            "A source with this provider, identifier, and region exists."
        )

    if approval_relevant and source.status == "approved":
        source.status = "pending"
        source.approved_by_admin_id = None
        source.approved_at = None

    source.updated_at = datetime.now(timezone.utc)
    _audit(
        session,
        admin,
        action="job_discovery.source.updated",
        target_type="job_discovery_source",
        target_id=source.id,
        details={
            "changed_fields": changed,
            "old_status": old_status,
            "new_status": source.status,
            "provider": source.provider,
            "source_type": source.source_type,
        },
    )
    try:
        _commit(session)
    except IntegrityError as exc:
        raise DuplicateSourceError(
            "A source with this provider, identifier, and region exists."
        ) from exc
    session.refresh(source)
    return source


def approve_source(
    session: Session,
    admin: AuthUser,
    source_id: str,
    payload: SourceApproveRequest,
) -> CompanyCareerSource:
    source = session.get(CompanyCareerSource, source_id)
    if source is None:
        raise SourceNotFoundError(source_id)

    company = session.get(Company, source.company_id)
    if company is None or not company.is_active:
        raise InvalidSourceError("Company is inactive.")

    _validate_identity(
        source_type=source.source_type,
        provider=source.provider,
        identifier=source.identifier,
        region=source.region,
        base_url=source.base_url,
    )
    if not source.terms_reviewed:
        raise InvalidSourceError(
            "Provider terms must be reviewed before approval."
        )
    if not source.terms_reference:
        raise InvalidSourceError(
            "A provider terms reference must be recorded before approval."
        )
    if source.source_type == "career_page" and not source.robots_reviewed:
        raise InvalidSourceError(
            "robots.txt and access restrictions must be reviewed before "
            "approving a career page."
        )

    old_status = source.status
    source.status = "approved"
    source.approved_by_admin_id = admin.id
    source.approved_at = datetime.now(timezone.utc)
    source.updated_at = datetime.now(timezone.utc)
    _audit(
        session,
        admin,
        action="job_discovery.source.approved",
        target_type="job_discovery_source",
        target_id=source.id,
        details={
            "old_status": old_status,
            "new_status": source.status,
            "provider": source.provider,
            "source_type": source.source_type,
        },
        reason=(payload.review_notes or "").strip() or None,
    )
    _commit(session)
    session.refresh(source)
    return source


def reject_source(
    session: Session,
    admin: AuthUser,
    source_id: str,
    payload: SourceRejectRequest,
) -> CompanyCareerSource:
    source = session.get(CompanyCareerSource, source_id)
    if source is None:
        raise SourceNotFoundError(source_id)
    old_status = source.status
    source.status = "rejected"
    source.approved_by_admin_id = None
    source.approved_at = None
    source.updated_at = datetime.now(timezone.utc)
    mark_source_postings_stale(session, source_id=source.id)
    _audit(
        session,
        admin,
        action="job_discovery.source.rejected",
        target_type="job_discovery_source",
        target_id=source.id,
        details={
            "old_status": old_status,
            "new_status": source.status,
            "provider": source.provider,
            "source_type": source.source_type,
        },
        reason=payload.reason,
    )
    _commit(session)
    session.refresh(source)
    return source


def disable_source(
    session: Session,
    admin: AuthUser,
    source_id: str,
    payload: SourceDisableRequest,
) -> CompanyCareerSource:
    source = session.get(CompanyCareerSource, source_id)
    if source is None:
        raise SourceNotFoundError(source_id)
    old_status = source.status
    source.status = "disabled"
    source.updated_at = datetime.now(timezone.utc)
    mark_source_postings_stale(session, source_id=source.id)
    _audit(
        session,
        admin,
        action="job_discovery.source.disabled",
        target_type="job_discovery_source",
        target_id=source.id,
        details={
            "old_status": old_status,
            "new_status": source.status,
            "provider": source.provider,
            "source_type": source.source_type,
        },
        reason=payload.reason,
    )
    _commit(session)
    session.refresh(source)
    return source
