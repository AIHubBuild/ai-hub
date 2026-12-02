"""create job discovery directory, postings, and scan history

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-25

Additive Phase 1 schema for company discovery. All five tables are
backend-only. On PostgreSQL, RLS is enabled with no policies and every
direct privilege is revoked from PUBLIC, ``anon``, and ``authenticated``.
This is defense-in-depth on top of 0011's default-privilege lockdown:
the FastAPI backend connects as the owner role, while Supabase's Data
API roles must never read job discovery tables directly.

Downgrade drops only the new tables. It deliberately does not restore
any exposed grants, matching 0011's safe rollback posture.
"""

from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

JOB_DISCOVERY_TABLES = (
    "companies",
    "company_career_sources",
    "job_postings",
    "job_scans",
    "job_scan_sources",
)

_API_ROLES = ("anon", "authenticated")


def _protect_tables() -> None:
    if op.get_context().dialect.name != "postgresql":
        return

    for table in JOB_DISCOVERY_TABLES:
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'REVOKE ALL ON TABLE "{table}" FROM PUBLIC')

    statements: list[str] = []
    for role in _API_ROLES:
        statements.append(
            f"IF EXISTS (SELECT 1 FROM pg_roles "
            f"WHERE rolname = '{role}') THEN"
        )
        for table in JOB_DISCOVERY_TABLES:
            statements.append(
                f"EXECUTE 'REVOKE ALL ON TABLE \"{table}\" FROM {role}';"
            )
        statements.append("END IF;")

    op.execute("DO $$ BEGIN " + " ".join(statements) + " END $$")


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("website", sa.String(length=500), nullable=True),
        sa.Column("normalized_domain", sa.String(length=255), nullable=True),
        sa.Column("industry", sa.String(length=200), nullable=True),
        sa.Column("headquarters", sa.String(length=200), nullable=True),
        sa.Column("country_code", sa.String(length=2), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column("created_by_admin_id", sa.Uuid(as_uuid=False), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "normalized_domain", name="uq_companies_normalized_domain"
        ),
    )
    op.create_index("ix_companies_name", "companies", ["name"])
    op.create_index(
        "ix_companies_country_code", "companies", ["country_code"]
    )
    op.create_index(
        "ix_companies_is_active", "companies", ["is_active"]
    )

    op.create_table(
        "company_career_sources",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "company_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("companies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_type", sa.String(length=16), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("identifier", sa.String(length=200), nullable=False),
        sa.Column(
            "region",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'global'"),
        ),
        sa.Column("base_url", sa.String(length=500), nullable=True),
        sa.Column("display_name", sa.String(length=200), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "terms_reviewed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "robots_reviewed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("terms_reference", sa.String(length=1000), nullable=True),
        sa.Column("access_restrictions", sa.Text(), nullable=True),
        sa.Column("config", sa.JSON(), nullable=True),
        sa.Column("approved_by_admin_id", sa.Uuid(as_uuid=False), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_scanned_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("last_scan_status", sa.String(length=16), nullable=True),
        sa.Column("created_by_admin_id", sa.Uuid(as_uuid=False), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "provider",
            "identifier",
            "region",
            name="uq_company_career_sources_provider_identifier_region",
        ),
        sa.CheckConstraint(
            "source_type IN ('ats_api', 'career_page')",
            name="ck_company_career_sources_source_type",
        ),
        sa.CheckConstraint(
            "provider IN ('greenhouse', 'lever', 'ashby', "
            "'smartrecruiters', 'custom')",
            name="ck_company_career_sources_provider",
        ),
        sa.CheckConstraint(
            "(source_type = 'ats_api' AND provider IN "
            "('greenhouse', 'lever', 'ashby', 'smartrecruiters')) "
            "OR (source_type = 'career_page' AND provider = 'custom')",
            name="ck_company_career_sources_type_provider",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'disabled')",
            name="ck_company_career_sources_status",
        ),
        sa.CheckConstraint(
            "status != 'approved' OR (approved_by_admin_id IS NOT NULL "
            "AND approved_at IS NOT NULL)",
            name="ck_company_career_sources_approval",
        ),
        sa.CheckConstraint(
            "last_scan_status IS NULL OR last_scan_status IN "
            "('success', 'failed', 'skipped')",
            name="ck_company_career_sources_last_scan_status",
        ),
    )
    op.create_index(
        "ix_company_career_sources_company_id",
        "company_career_sources",
        ["company_id"],
    )
    op.create_index(
        "ix_company_career_sources_status",
        "company_career_sources",
        ["status"],
    )
    op.create_index(
        "ix_company_career_sources_provider",
        "company_career_sources",
        ["provider"],
    )

    op.create_table(
        "job_postings",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "company_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("companies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "career_source_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("company_career_sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column(
            "external_posting_id", sa.String(length=255), nullable=False
        ),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column(
            "description",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "description_truncated",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("location_text", sa.String(length=300), nullable=True),
        sa.Column("city", sa.String(length=200), nullable=True),
        sa.Column("region", sa.String(length=200), nullable=True),
        sa.Column("country_code", sa.String(length=2), nullable=True),
        sa.Column(
            "workplace_type",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'unknown'"),
        ),
        sa.Column("employment_type", sa.String(length=64), nullable=True),
        sa.Column("department", sa.String(length=200), nullable=True),
        sa.Column("salary_text", sa.String(length=200), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("apply_url", sa.String(length=1000), nullable=True),
        sa.Column(
            "source_url", sa.String(length=1000), nullable=False
        ),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("dedupe_fingerprint", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_metadata", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "career_source_id",
            "external_posting_id",
            name="uq_job_postings_source_external",
        ),
        sa.CheckConstraint(
            "workplace_type IN ('onsite', 'hybrid', 'remote', 'unknown')",
            name="ck_job_postings_workplace_type",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'stale', 'closed')",
            name="ck_job_postings_status",
        ),
    )
    op.create_index(
        "ix_job_postings_company_id", "job_postings", ["company_id"]
    )
    op.create_index(
        "ix_job_postings_career_source_id",
        "job_postings",
        ["career_source_id"],
    )
    op.create_index(
        "ix_job_postings_country_code_posted_at",
        "job_postings",
        ["country_code", "posted_at"],
    )
    op.create_index(
        "ix_job_postings_last_seen_at", "job_postings", ["last_seen_at"]
    )
    op.create_index(
        "ix_job_postings_status", "job_postings", ["status"]
    )
    op.create_index(
        "ix_job_postings_dedupe_fingerprint",
        "job_postings",
        ["dedupe_fingerprint"],
    )

    op.create_table(
        "job_scans",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "initiated_by_user_id", sa.Uuid(as_uuid=False), nullable=True
        ),
        sa.Column(
            "trigger",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'manual'"),
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'running'"),
        ),
        sa.Column(
            "scope_company_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("companies.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "scope_career_source_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("company_career_sources.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "sources_total",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "sources_succeeded",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "sources_failed",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "postings_seen",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "postings_created",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "postings_updated",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "postings_unchanged",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "duplicates_detected",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "trigger IN ('manual', 'scheduled')",
            name="ck_job_scans_trigger",
        ),
        sa.CheckConstraint(
            "status IN ('running', 'completed', "
            "'completed_with_errors', 'failed')",
            name="ck_job_scans_status",
        ),
    )
    op.create_index(
        "ix_job_scans_initiated_by_created_at",
        "job_scans",
        ["initiated_by_user_id", "created_at"],
    )
    op.create_index(
        "ix_job_scans_status_created_at",
        "job_scans",
        ["status", "created_at"],
    )

    op.create_table(
        "job_scan_sources",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "scan_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("job_scans.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "career_source_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("company_career_sources.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "company_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("companies.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("company_name", sa.String(length=200), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("identifier", sa.String(length=200), nullable=False),
        sa.Column(
            "region",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'global'"),
        ),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column(
            "postings_fetched",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "postings_created",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "postings_updated",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "postings_unchanged",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "duplicates_detected",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "scan_id",
            "provider",
            "identifier",
            "region",
            name="uq_job_scan_sources_scan_provider_identifier_region",
        ),
        sa.CheckConstraint(
            "status IN ('success', 'failed', 'skipped')",
            name="ck_job_scan_sources_status",
        ),
    )
    op.create_index(
        "ix_job_scan_sources_scan_id", "job_scan_sources", ["scan_id"]
    )
    op.create_index(
        "ix_job_scan_sources_career_source_id",
        "job_scan_sources",
        ["career_source_id"],
    )

    _protect_tables()


def downgrade() -> None:
    op.drop_index(
        "ix_job_scan_sources_career_source_id",
        table_name="job_scan_sources",
    )
    op.drop_index(
        "ix_job_scan_sources_scan_id", table_name="job_scan_sources"
    )
    op.drop_table("job_scan_sources")

    op.drop_index(
        "ix_job_scans_status_created_at", table_name="job_scans"
    )
    op.drop_index(
        "ix_job_scans_initiated_by_created_at", table_name="job_scans"
    )
    op.drop_table("job_scans")

    op.drop_index(
        "ix_job_postings_dedupe_fingerprint", table_name="job_postings"
    )
    op.drop_index("ix_job_postings_status", table_name="job_postings")
    op.drop_index(
        "ix_job_postings_last_seen_at", table_name="job_postings"
    )
    op.drop_index(
        "ix_job_postings_country_code_posted_at",
        table_name="job_postings",
    )
    op.drop_index(
        "ix_job_postings_career_source_id", table_name="job_postings"
    )
    op.drop_index(
        "ix_job_postings_company_id", table_name="job_postings"
    )
    op.drop_table("job_postings")

    op.drop_index(
        "ix_company_career_sources_provider",
        table_name="company_career_sources",
    )
    op.drop_index(
        "ix_company_career_sources_status",
        table_name="company_career_sources",
    )
    op.drop_index(
        "ix_company_career_sources_company_id",
        table_name="company_career_sources",
    )
    op.drop_table("company_career_sources")

    op.drop_index("ix_companies_is_active", table_name="companies")
    op.drop_index("ix_companies_country_code", table_name="companies")
    op.drop_index("ix_companies_name", table_name="companies")
    op.drop_table("companies")
