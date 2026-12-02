"""Shared helpers for job discovery API and service tests."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from hashlib import sha256
import time

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.domains.job_discovery.connectors import (
    ConnectorResult,
    NormalizedJobPosting,
    clear_connectors,
)
from app.main import create_app
from app.models import Base
from app.models.admin import AdminUser
from app.models.job_discovery import Company, CompanyCareerSource, JobPosting

TEST_SECRET = "test-job-discovery-secret-0123456789abcdef0123456789"
ADMIN_ID = "550e8400-e29b-41d4-a716-446655440000"
USER_A = "660e8400-e29b-41d4-a716-446655440001"
USER_B = "770e8400-e29b-41d4-a716-446655440002"


def make_token(
    user_id: str,
    *,
    email: str = "user@example.com",
    email_verified: bool = True,
) -> str:
    return jwt.encode(
        {
            "sub": user_id,
            "email": email,
            "email_verified": email_verified,
            "exp": int(time.time()) + 3600,
        },
        TEST_SECRET,
        algorithm="HS256",
    )


def auth_headers(
    user_id: str = USER_A,
    *,
    email: str = "user@example.com",
    email_verified: bool = True,
) -> dict:
    token = make_token(
        user_id, email=email, email_verified=email_verified
    )
    return {"Authorization": f"Bearer {token}"}


def build_app(tmp_path, **overrides) -> FastAPI:
    settings_kwargs = {
        "_env_file": None,
        "database_url": f"sqlite:///{tmp_path / 'job-discovery.db'}",
        "supabase_jwt_secret": TEST_SECRET,
        "sqlite_explicit_transactions": True,
    }
    settings_kwargs.update(overrides)
    app = create_app(Settings(**settings_kwargs))
    Base.metadata.create_all(app.state.engine)
    add_admin(app, ADMIN_ID)
    return app


def add_admin(app: FastAPI, user_id: str = ADMIN_ID) -> None:
    with app.state.session_factory() as session:
        if session.get(AdminUser, user_id) is None:
            session.add(AdminUser(user_id=user_id))
            session.commit()


def seed_company(
    app: FastAPI,
    *,
    name: str = "Example Company",
    website: str = "https://example.com",
    country_code: str = "DE",
    is_active: bool = True,
) -> Company:
    with app.state.session_factory() as session:
        company = Company(
            name=name,
            website=website,
            normalized_domain=(
                website.removeprefix("https://").removeprefix("http://")
                .split("/")[0]
                .removeprefix("www.")
            ),
            country_code=country_code,
            is_active=is_active,
            created_by_admin_id=ADMIN_ID,
        )
        session.add(company)
        session.commit()
        session.refresh(company)
        return company


def seed_source(
    app: FastAPI,
    company: Company,
    *,
    provider: str = "greenhouse",
    identifier: str = "test-board",
    source_type: str = "ats_api",
    region: str = "global",
    base_url: str | None = None,
    status: str = "approved",
    terms_reviewed: bool = True,
    robots_reviewed: bool = True,
    terms_reference: str = "https://example.com/terms",
    config: dict | None = None,
) -> CompanyCareerSource:
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as session:
        source = CompanyCareerSource(
            company_id=company.id,
            source_type=source_type,
            provider=provider,
            identifier=identifier,
            region=region,
            base_url=base_url,
            display_name=identifier,
            status=status,
            terms_reviewed=terms_reviewed,
            robots_reviewed=robots_reviewed,
            terms_reference=terms_reference,
            config=config,
            approved_by_admin_id=ADMIN_ID if status == "approved" else None,
            approved_at=now if status == "approved" else None,
            created_by_admin_id=ADMIN_ID,
        )
        session.add(source)
        session.commit()
        session.refresh(source)
        return source


def make_posting(**overrides) -> NormalizedJobPosting:
    data = {
        "external_posting_id": "job-1",
        "title": "IT Support Engineer",
        "description": "Support users with Active Directory and M365.",
        "source_url": "https://example.com/jobs/1",
        "apply_url": "https://example.com/jobs/1/apply",
        "location_text": "Berlin, Germany",
        "city": "Berlin",
        "region": "Berlin",
        "country_code": "DE",
        "workplace_type": "hybrid",
        "employment_type": "full_time",
        "department": "IT",
        "salary_text": "EUR 50,000",
    }
    data.update(overrides)
    return NormalizedJobPosting(**data)


def add_posting(
    app: FastAPI,
    company: Company,
    source: CompanyCareerSource,
    *,
    external_posting_id: str = "job-1",
    title: str = "IT Support Engineer",
    description: str = "Support users with Active Directory and M365.",
    status: str = "active",
    country_code: str = "DE",
    city: str = "Berlin",
    provider: str | None = None,
) -> JobPosting:
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as session:
        posting = JobPosting(
            company_id=company.id,
            career_source_id=source.id,
            provider=provider or source.provider,
            external_posting_id=external_posting_id,
            title=title,
            description=description,
            location_text=f"{city}, Germany" if city else None,
            city=city,
            country_code=country_code,
            workplace_type="hybrid",
            source_url=f"https://example.com/jobs/{external_posting_id}",
            content_hash=sha256(
                f"{title}:{description}".encode()
            ).hexdigest(),
            dedupe_fingerprint=sha256(
                f"{title}:{city}".encode()
            ).hexdigest(),
            status=status,
            first_seen_at=now,
            last_seen_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(posting)
        session.commit()
        session.refresh(posting)
        return posting


class FakeConnector:
    provider = "greenhouse"

    def __init__(
        self,
        *,
        provider: str = "greenhouse",
        postings: Iterable[NormalizedJobPosting] | None = None,
        complete: bool = True,
        http_status: int = 200,
        error: Exception | None = None,
        delay_seconds: float = 0.0,
    ):
        self.provider = provider
        self.postings = postings or []
        self.complete = complete
        self.http_status = http_status
        self.error = error
        self.delay_seconds = delay_seconds
        self.calls: list[tuple[object, int]] = []
        self.last_client = None
        self.last_policy = None
        self.last_budget = None
        self.budgets: list[object] = []

    def fetch_postings(
        self,
        source,
        *,
        client=None,
        policy=None,
        budget=None,
        max_postings: int,
    ) -> ConnectorResult:
        self.calls.append((source, max_postings))
        self.last_client = client
        self.last_policy = policy
        self.last_budget = budget
        if budget is not None:
            self.budgets.append(budget)
        if self.delay_seconds:
            import time

            time.sleep(self.delay_seconds)
        if self.error is not None:
            raise self.error
        return ConnectorResult(
            provider=self.provider,
            postings=self.postings,
            complete=self.complete,
            http_status=self.http_status,
        )


@pytest.fixture
def app(tmp_path):
    return build_app(tmp_path)


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def clean_registry():
    clear_connectors()
    yield
    clear_connectors()
