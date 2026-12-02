"""Approved career source configuration API tests."""

from app.models.admin import AdminAuditEvent
from app.models.job_discovery import JobPosting

from tests.job_discovery_helpers import (
    ADMIN_ID,
    USER_A,
    add_posting,
    app,
    auth_headers,
    client,
    seed_company,
    seed_source,
)


def _source_payload(**overrides) -> dict:
    data = {
        "source_type": "ats_api",
        "provider": "greenhouse",
        "identifier": "test-board",
        "terms_reviewed": False,
        "terms_reference": "https://example.com/terms",
    }
    data.update(overrides)
    return data


def test_source_configuration_is_admin_only(app, client):
    company = seed_company(app)
    assert client.get(
        f"/api/v1/job-discovery/companies/{company.id}/sources",
        headers=auth_headers(USER_A),
    ).status_code == 403
    assert client.get(
        "/api/v1/job-discovery/sources",
        headers=auth_headers(USER_A),
    ).status_code == 403


def test_admin_creates_pending_source(app, client):
    company = seed_company(app)
    response = client.post(
        f"/api/v1/job-discovery/companies/{company.id}/sources",
        headers=auth_headers(ADMIN_ID),
        json=_source_payload(),
    )
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "pending"
    assert data["provider"] == "greenhouse"
    assert data["source_type"] == "ats_api"
    assert data["approved_at"] is None

    listed = client.get(
        "/api/v1/job-discovery/sources",
        headers=auth_headers(ADMIN_ID),
    )
    assert listed.status_code == 200
    assert listed.json()["data"]["total"] == 1

    with app.state.session_factory() as session:
        assert (
            session.query(AdminAuditEvent)
            .filter(
                AdminAuditEvent.action
                == "job_discovery.source.created"
            )
            .count()
            == 1
        )


def test_source_provider_type_compatibility_and_validation(app, client):
    company = seed_company(app)
    mismatch = client.post(
        f"/api/v1/job-discovery/companies/{company.id}/sources",
        headers=auth_headers(ADMIN_ID),
        json=_source_payload(
            source_type="career_page",
            provider="greenhouse",
            base_url="https://careers.example.com",
        ),
    )
    assert mismatch.status_code == 422

    missing_base = client.post(
        f"/api/v1/job-discovery/companies/{company.id}/sources",
        headers=auth_headers(ADMIN_ID),
        json=_source_payload(
            source_type="career_page",
            provider="custom",
        ),
    )
    assert missing_base.status_code == 422

    bad_identifier = client.post(
        f"/api/v1/job-discovery/companies/{company.id}/sources",
        headers=auth_headers(ADMIN_ID),
        json=_source_payload(identifier="contains spaces!"),
    )
    assert bad_identifier.status_code == 422

    http_base = client.post(
        f"/api/v1/job-discovery/companies/{company.id}/sources",
        headers=auth_headers(ADMIN_ID),
        json=_source_payload(
            source_type="career_page",
            provider="custom",
            base_url="http://careers.example.com",
        ),
    )
    assert http_base.status_code == 422


def test_ats_base_url_must_match_provider_allowlist(app, client):
    company = seed_company(app)
    response = client.post(
        f"/api/v1/job-discovery/companies/{company.id}/sources",
        headers=auth_headers(ADMIN_ID),
        json=_source_payload(base_url="https://evil.example.com"),
    )
    assert response.status_code == 400
    assert "base_url" in response.json()["message"]


def test_duplicate_source_returns_409(app, client):
    company = seed_company(app)
    seed_source(app, company, identifier="duplicate-board")
    response = client.post(
        f"/api/v1/job-discovery/companies/{company.id}/sources",
        headers=auth_headers(ADMIN_ID),
        json=_source_payload(identifier="duplicate-board"),
    )
    assert response.status_code == 409


def test_approval_requires_terms_reference_and_robots(app, client):
    company = seed_company(app)

    no_terms = seed_source(
        app,
        company,
        identifier="no-terms",
        status="pending",
        terms_reviewed=False,
        terms_reference="https://example.com/terms",
    )
    response = client.post(
        f"/api/v1/job-discovery/sources/{no_terms.id}/approve",
        headers=auth_headers(ADMIN_ID),
        json={},
    )
    assert response.status_code == 400

    no_reference = seed_source(
        app,
        company,
        identifier="no-reference",
        status="pending",
        terms_reviewed=True,
        terms_reference=None,
    )
    response = client.post(
        f"/api/v1/job-discovery/sources/{no_reference.id}/approve",
        headers=auth_headers(ADMIN_ID),
        json={},
    )
    assert response.status_code == 400

    career_page = seed_source(
        app,
        company,
        identifier="careers.example.com",
        provider="custom",
        source_type="career_page",
        base_url="https://careers.example.com",
        status="pending",
        terms_reviewed=True,
        robots_reviewed=False,
        terms_reference="https://careers.example.com/terms",
    )
    response = client.post(
        f"/api/v1/job-discovery/sources/{career_page.id}/approve",
        headers=auth_headers(ADMIN_ID),
        json={},
    )
    assert response.status_code == 400
    assert "robots.txt" in response.json()["message"]


def test_approve_source_sets_reviewer_metadata_and_audit(app, client):
    company = seed_company(app)
    source = seed_source(
        app,
        company,
        identifier="approve-me",
        status="pending",
        terms_reviewed=True,
        terms_reference="https://example.com/terms",
    )

    response = client.post(
        f"/api/v1/job-discovery/sources/{source.id}/approve",
        headers=auth_headers(ADMIN_ID),
        json={"review_notes": "Terms reviewed."},
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "approved"
    assert data["approved_by_admin_id"] == ADMIN_ID
    assert data["approved_at"] is not None

    with app.state.session_factory() as session:
        assert (
            session.query(AdminAuditEvent)
            .filter(
                AdminAuditEvent.action
                == "job_discovery.source.approved"
            )
            .count()
            == 1
        )


def test_identity_change_resets_approval(app, client):
    company = seed_company(app)
    source = seed_source(app, company, identifier="old-board")

    response = client.patch(
        f"/api/v1/job-discovery/sources/{source.id}",
        headers=auth_headers(ADMIN_ID),
        json={"identifier": "new-board"},
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["identifier"] == "new-board"
    assert data["status"] == "pending"
    assert data["approved_at"] is None
    assert data["approved_by_admin_id"] is None


def test_update_rejects_null_identity_fields(app, client):
    company = seed_company(app)
    source = seed_source(app, company, identifier="identity-board")

    response = client.patch(
        f"/api/v1/job-discovery/sources/{source.id}",
        headers=auth_headers(ADMIN_ID),
        json={"provider": None},
    )
    assert response.status_code == 400


def test_disable_source_marks_postings_stale(app, client):
    company = seed_company(app)
    source = seed_source(app, company, identifier="disable-me")
    posting = add_posting(app, company, source)

    response = client.post(
        f"/api/v1/job-discovery/sources/{source.id}/disable",
        headers=auth_headers(ADMIN_ID),
        json={"reason": "Provider terms changed."},
    )
    assert response.status_code == 200
    assert response.json()["data"]["status"] == "disabled"

    with app.state.session_factory() as session:
        refreshed = session.get(JobPosting, posting.id)
        assert refreshed is not None
        assert refreshed.status == "stale"


def test_reject_requires_reason_and_audits(app, client):
    company = seed_company(app)
    source = seed_source(app, company, identifier="reject-me")

    invalid = client.post(
        f"/api/v1/job-discovery/sources/{source.id}/reject",
        headers=auth_headers(ADMIN_ID),
        json={"reason": "no"},
    )
    assert invalid.status_code == 422

    response = client.post(
        f"/api/v1/job-discovery/sources/{source.id}/reject",
        headers=auth_headers(ADMIN_ID),
        json={"reason": "Terms prohibit automated access."},
    )
    assert response.status_code == 200
    assert response.json()["data"]["status"] == "rejected"

    with app.state.session_factory() as session:
        assert (
            session.query(AdminAuditEvent)
            .filter(
                AdminAuditEvent.action
                == "job_discovery.source.rejected"
            )
            .count()
            == 1
        )
