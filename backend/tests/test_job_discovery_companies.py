"""Company directory API tests."""

from app.models.admin import AdminAuditEvent

from tests.job_discovery_helpers import (
    ADMIN_ID,
    USER_A,
    app,
    auth_headers,
    client,
    seed_company,
)


def _payload(**overrides) -> dict:
    data = {
        "name": "Example Company",
        "website": "https://example.com",
        "industry": "Technology",
        "headquarters": "Berlin",
        "country_code": "de",
    }
    data.update(overrides)
    return data


def test_company_endpoints_require_authentication(client):
    assert client.get("/api/v1/job-discovery/companies").status_code == 401
    assert client.post(
        "/api/v1/job-discovery/companies", json=_payload()
    ).status_code == 401


def test_unverified_user_cannot_read_companies(client):
    response = client.get(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(USER_A, email_verified=False),
    )
    assert response.status_code == 403
    assert response.json()["message"] == "Email verification is required."


def test_non_admin_cannot_create_or_update_companies(app, client):
    created = client.post(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(USER_A),
        json=_payload(),
    )
    assert created.status_code == 403

    company = seed_company(app)
    updated = client.patch(
        f"/api/v1/job-discovery/companies/{company.id}",
        headers=auth_headers(USER_A),
        json={"name": "Changed"},
    )
    assert updated.status_code == 403


def test_unverified_admin_cannot_write_companies(client):
    response = client.post(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(ADMIN_ID, email_verified=False),
        json=_payload(),
    )
    assert response.status_code == 403


def test_admin_creates_reads_and_updates_company(app, client):
    created = client.post(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(ADMIN_ID),
        json=_payload(),
    )
    assert created.status_code == 201
    data = created.json()["data"]
    assert data["name"] == "Example Company"
    assert data["normalized_domain"] == "example.com"
    assert data["country_code"] == "DE"
    assert data["is_active"] is True

    company_id = data["company_id"]
    fetched = client.get(
        f"/api/v1/job-discovery/companies/{company_id}",
        headers=auth_headers(USER_A),
    )
    assert fetched.status_code == 200
    assert fetched.json()["data"]["company_id"] == company_id

    updated = client.patch(
        f"/api/v1/job-discovery/companies/{company_id}",
        headers=auth_headers(ADMIN_ID),
        json={"name": "Renamed Company", "is_active": False},
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["name"] == "Renamed Company"
    assert updated.json()["data"]["is_active"] is False

    with app.state.session_factory() as session:
        actions = {
            event.action
            for event in session.query(AdminAuditEvent).all()
        }
    assert "job_discovery.company.created" in actions
    assert "job_discovery.company.updated" in actions


def test_duplicate_company_domain_returns_409(app, client):
    seed_company(app, website="https://example.com")
    response = client.post(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(ADMIN_ID),
        json=_payload(website="https://www.example.com"),
    )
    assert response.status_code == 409


def test_company_validation_rejects_bad_input(client):
    blank = client.post(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(ADMIN_ID),
        json=_payload(name="   "),
    )
    assert blank.status_code == 422

    bad_country = client.post(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(ADMIN_ID),
        json=_payload(country_code="DEU"),
    )
    assert bad_country.status_code == 422

    bad_site = client.post(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(ADMIN_ID),
        json=_payload(website="javascript:alert(1)"),
    )
    assert bad_site.status_code == 422


def test_company_list_search_filter_and_pagination(app, client):
    seed_company(app, name="Berlin Systems", website="https://berlin.example.com")
    seed_company(app, name="Munich Cloud", website="https://munich.example.com")
    seed_company(
        app,
        name="Inactive Corp",
        website="https://inactive.example.com",
        is_active=False,
    )

    all_rows = client.get(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(USER_A),
        params={"page_size": 2},
    )
    assert all_rows.status_code == 200
    data = all_rows.json()["data"]
    assert data["total"] == 3
    assert data["total_pages"] == 2
    assert len(data["items"]) == 2

    searched = client.get(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(USER_A),
        params={"q": "Berlin"},
    )
    assert searched.status_code == 200
    assert [item["name"] for item in searched.json()["data"]["items"]] == [
        "Berlin Systems"
    ]

    active = client.get(
        "/api/v1/job-discovery/companies",
        headers=auth_headers(USER_A),
        params={"is_active": "false"},
    )
    assert active.status_code == 200
    assert [item["name"] for item in active.json()["data"]["items"]] == [
        "Inactive Corp"
    ]


def test_missing_company_returns_404(client):
    response = client.get(
        "/api/v1/job-discovery/companies/550e8400-e29b-41d4-a716-446655440099",
        headers=auth_headers(USER_A),
    )
    assert response.status_code == 404
