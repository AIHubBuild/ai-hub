"""Job posting read API tests."""

from tests.job_discovery_helpers import (
    USER_A,
    add_posting,
    app,
    auth_headers,
    client,
    seed_company,
    seed_source,
)


def test_jobs_require_authentication_and_verified_email(client):
    assert client.get("/api/v1/job-discovery/jobs").status_code == 401
    assert client.get(
        "/api/v1/job-discovery/jobs",
        headers=auth_headers(USER_A, email_verified=False),
    ).status_code == 403


def test_job_list_filters_and_detail(app, client):
    berlin = seed_company(
        app, name="Berlin Systems", website="https://berlin.example.com"
    )
    munich = seed_company(
        app, name="Munich Cloud", website="https://munich.example.com"
    )
    berlin_source = seed_source(
        app, berlin, identifier="berlin-board"
    )
    munich_source = seed_source(
        app, munich, provider="lever", identifier="munich-board"
    )
    add_posting(
        app,
        berlin,
        berlin_source,
        external_posting_id="berlin-1",
        title="IT Support Engineer",
        city="Berlin",
        country_code="DE",
    )
    add_posting(
        app,
        munich,
        munich_source,
        external_posting_id="munich-1",
        title="Cloud Engineer",
        city="Munich",
        country_code="DE",
    )
    add_posting(
        app,
        berlin,
        berlin_source,
        external_posting_id="berlin-stale",
        title="Old Support Role",
        city="Berlin",
        status="stale",
    )

    default = client.get(
        "/api/v1/job-discovery/jobs", headers=auth_headers(USER_A)
    )
    assert default.status_code == 200
    assert default.json()["data"]["total"] == 2

    by_company = client.get(
        "/api/v1/job-discovery/jobs",
        headers=auth_headers(USER_A),
        params={"company_id": berlin.id},
    )
    assert by_company.status_code == 200
    assert by_company.json()["data"]["total"] == 1
    item = by_company.json()["data"]["items"][0]
    assert item["title"] == "IT Support Engineer"
    assert "source_url" in item
    assert "description" not in item
    assert "identifier" not in item

    by_provider = client.get(
        "/api/v1/job-discovery/jobs",
        headers=auth_headers(USER_A),
        params={"provider": "lever"},
    )
    assert by_provider.status_code == 200
    assert by_provider.json()["data"]["total"] == 1
    assert by_provider.json()["data"]["items"][0]["title"] == "Cloud Engineer"

    by_city = client.get(
        "/api/v1/job-discovery/jobs",
        headers=auth_headers(USER_A),
        params={"city": "Berlin", "status": "active"},
    )
    assert by_city.status_code == 200
    assert by_city.json()["data"]["total"] == 1

    searched = client.get(
        "/api/v1/job-discovery/jobs",
        headers=auth_headers(USER_A),
        params={"q": "Cloud"},
    )
    assert searched.status_code == 200
    assert searched.json()["data"]["total"] == 1

    stale = client.get(
        "/api/v1/job-discovery/jobs",
        headers=auth_headers(USER_A),
        params={"status": "stale"},
    )
    assert stale.status_code == 200
    assert stale.json()["data"]["total"] == 1

    detail = client.get(
        f"/api/v1/job-discovery/jobs/"
        f"{by_company.json()['data']['items'][0]['job_id']}",
        headers=auth_headers(USER_A),
    )
    assert detail.status_code == 200
    detail_data = detail.json()["data"]
    assert detail_data["description"] == (
        "Support users with Active Directory and M365."
    )
    assert detail_data["description_truncated"] is False


def test_job_list_pagination_and_inactive_company_filter(app, client):
    company = seed_company(app)
    source = seed_source(app, company)
    for index in range(3):
        add_posting(
            app,
            company,
            source,
            external_posting_id=f"job-{index}",
            title=f"Support Role {index}",
        )

    page = client.get(
        "/api/v1/job-discovery/jobs",
        headers=auth_headers(USER_A),
        params={"page": 2, "page_size": 2},
    )
    assert page.status_code == 200
    data = page.json()["data"]
    assert data["total"] == 3
    assert data["total_pages"] == 2
    assert len(data["items"]) == 1

    inactive = seed_company(
        app,
        name="Inactive",
        website="https://inactive.example.com",
        is_active=False,
    )
    inactive_source = seed_source(
        app, inactive, identifier="inactive-board"
    )
    add_posting(
        app,
        inactive,
        inactive_source,
        external_posting_id="inactive-job",
        title="Hidden Role",
    )

    visible = client.get(
        "/api/v1/job-discovery/jobs", headers=auth_headers(USER_A)
    )
    assert visible.json()["data"]["total"] == 3


def test_missing_job_returns_404(client):
    response = client.get(
        "/api/v1/job-discovery/jobs/550e8400-e29b-41d4-a716-446655440099",
        headers=auth_headers(USER_A),
    )
    assert response.status_code == 404


def test_job_search_matches_description_keywords(app, client):
    company = seed_company(app)
    source = seed_source(app, company)
    add_posting(
        app,
        company,
        source,
        external_posting_id="description-search",
        title="Workplace Engineer",
        description="Support Microsoft Intune and PowerShell for users.",
    )

    response = client.get(
        "/api/v1/job-discovery/jobs",
        headers=auth_headers(USER_A),
        params={"q": "Intune"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["total"] == 1
    assert response.json()["data"]["items"][0]["title"] == "Workplace Engineer"
