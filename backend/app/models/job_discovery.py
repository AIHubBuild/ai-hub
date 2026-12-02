"""Job discovery persistence models.

The company directory, approved career sources, normalised postings, and
scan history are backend-only records. Companies, sources, and postings
are platform-shared; scan history is user-owned when it has an
``initiated_by_user_id``. User identities remain owned by Supabase Auth.
"""

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _new_id() -> str:
    return str(uuid4())


class Company(Base):
    __tablename__ = "companies"
    __table_args__ = (
        UniqueConstraint(
            "normalized_domain", name="uq_companies_normalized_domain"
        ),
        Index("ix_companies_name", "name"),
        Index("ix_companies_country_code", "country_code"),
        Index("ix_companies_is_active", "is_active"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=_new_id
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    normalized_domain: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    industry: Mapped[str | None] = mapped_column(String(200), nullable=True)
    headquarters: Mapped[str | None] = mapped_column(String(200), nullable=True)
    country_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    created_by_admin_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )


class CompanyCareerSource(Base):
    __tablename__ = "company_career_sources"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "identifier",
            "region",
            name="uq_company_career_sources_provider_identifier_region",
        ),
        CheckConstraint(
            "source_type IN ('ats_api', 'career_page')",
            name="ck_company_career_sources_source_type",
        ),
        CheckConstraint(
            "provider IN ('greenhouse', 'lever', 'ashby', "
            "'smartrecruiters', 'custom')",
            name="ck_company_career_sources_provider",
        ),
        CheckConstraint(
            "(source_type = 'ats_api' AND provider IN "
            "('greenhouse', 'lever', 'ashby', 'smartrecruiters')) "
            "OR (source_type = 'career_page' AND provider = 'custom')",
            name="ck_company_career_sources_type_provider",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'disabled')",
            name="ck_company_career_sources_status",
        ),
        CheckConstraint(
            "status != 'approved' OR (approved_by_admin_id IS NOT NULL "
            "AND approved_at IS NOT NULL)",
            name="ck_company_career_sources_approval",
        ),
        CheckConstraint(
            "last_scan_status IS NULL OR last_scan_status IN "
            "('success', 'failed', 'skipped')",
            name="ck_company_career_sources_last_scan_status",
        ),
        Index("ix_company_career_sources_company_id", "company_id"),
        Index("ix_company_career_sources_status", "status"),
        Index("ix_company_career_sources_provider", "provider"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=_new_id
    )
    company_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    identifier: Mapped[str] = mapped_column(String(200), nullable=False)
    region: Mapped[str] = mapped_column(
        String(16), nullable=False, default="global"
    )
    base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    display_name: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending"
    )
    terms_reviewed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    robots_reviewed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    terms_reference: Mapped[str | None] = mapped_column(
        String(1000), nullable=True
    )
    access_restrictions: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    approved_by_admin_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_scanned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_scan_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True
    )
    created_by_admin_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )


class JobPosting(Base):
    __tablename__ = "job_postings"
    __table_args__ = (
        UniqueConstraint(
            "career_source_id",
            "external_posting_id",
            name="uq_job_postings_source_external",
        ),
        CheckConstraint(
            "workplace_type IN ('onsite', 'hybrid', 'remote', 'unknown')",
            name="ck_job_postings_workplace_type",
        ),
        CheckConstraint(
            "status IN ('active', 'stale', 'closed')",
            name="ck_job_postings_status",
        ),
        Index("ix_job_postings_company_id", "company_id"),
        Index("ix_job_postings_career_source_id", "career_source_id"),
        Index(
            "ix_job_postings_country_code_posted_at",
            "country_code",
            "posted_at",
        ),
        Index("ix_job_postings_last_seen_at", "last_seen_at"),
        Index("ix_job_postings_status", "status"),
        Index("ix_job_postings_dedupe_fingerprint", "dedupe_fingerprint"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=_new_id
    )
    company_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
    )
    career_source_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("company_career_sources.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_posting_id: Mapped[str] = mapped_column(
        String(255), nullable=False
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(
        Text, nullable=False, default=""
    )
    description_truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    location_text: Mapped[str | None] = mapped_column(
        String(300), nullable=True
    )
    city: Mapped[str | None] = mapped_column(String(200), nullable=True)
    region: Mapped[str | None] = mapped_column(String(200), nullable=True)
    country_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    workplace_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown"
    )
    employment_type: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    department: Mapped[str | None] = mapped_column(String(200), nullable=True)
    salary_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    apply_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    source_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    dedupe_fingerprint: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active"
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    provider_metadata: Mapped[dict | None] = mapped_column(
        JSON, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )


class JobScan(Base):
    __tablename__ = "job_scans"
    __table_args__ = (
        CheckConstraint(
            "trigger IN ('manual', 'scheduled')",
            name="ck_job_scans_trigger",
        ),
        CheckConstraint(
            "status IN ('running', 'completed', "
            "'completed_with_errors', 'failed')",
            name="ck_job_scans_status",
        ),
        Index(
            "ix_job_scans_initiated_by_created_at",
            "initiated_by_user_id",
            "created_at",
        ),
        Index(
            "ix_job_scans_status_created_at",
            "status",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=_new_id
    )
    initiated_by_user_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False), nullable=True
    )
    trigger: Mapped[str] = mapped_column(
        String(16), nullable=False, default="manual"
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="running"
    )
    scope_company_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
    )
    scope_career_source_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("company_career_sources.id", ondelete="SET NULL"),
        nullable=True,
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sources_total: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    sources_succeeded: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    sources_failed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    postings_seen: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    postings_created: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    postings_updated: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    postings_unchanged: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    duplicates_detected: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class JobScanSource(Base):
    __tablename__ = "job_scan_sources"
    __table_args__ = (
        UniqueConstraint(
            "scan_id",
            "provider",
            "identifier",
            "region",
            name="uq_job_scan_sources_scan_provider_identifier_region",
        ),
        CheckConstraint(
            "status IN ('success', 'failed', 'skipped')",
            name="ck_job_scan_sources_status",
        ),
        Index("ix_job_scan_sources_scan_id", "scan_id"),
        Index(
            "ix_job_scan_sources_career_source_id", "career_source_id"
        ),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=_new_id
    )
    scan_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("job_scans.id", ondelete="CASCADE"),
        nullable=False,
    )
    career_source_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("company_career_sources.id", ondelete="SET NULL"),
        nullable=True,
    )
    company_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
    )
    company_name: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    identifier: Mapped[str] = mapped_column(String(200), nullable=False)
    region: Mapped[str] = mapped_column(
        String(16), nullable=False, default="global"
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    postings_fetched: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    postings_created: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    postings_updated: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    postings_unchanged: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    duplicates_detected: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
