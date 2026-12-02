"""Manual scan orchestration, cooldown, limits, and ownership tests."""

from fastapi.testclient import TestClient

from app.domains.job_discovery.connectors import (
    ConnectorError,
    register_connector,
)
from app.models.job_discovery import JobPosting, JobScan

from tests.job_discovery_helpers import (
    ADMIN_ID,
    USER_A,
    USER_B,
    FakeConnector,
    add_posting,
    app,
    auth_headers,
    build_app,
    clean_registry,
    make_posting,
    seed_company,
    seed_source,
)


def _scan_headers(user_id: str = USER_A) -> dict:
    return auth_headers(user_id)


def test_scan_requires_authentication_and_verified_email(app):
    client = TestClient(app)
    assert client.post("/api/v1/job-discovery/scans", json={}).status_code == 401
    assert client.post(
        "/api/v1/job-discovery/scans",
        headers=auth_headers(USER_A, email_verified=False),
        json={},
    ).status_code == 403


def test_manual_scan_persists_postings_and_history(app, clean_registry):
    company = seed_company(app)
    source = seed_source(app, company)
    connector = FakeConnector(
        postings=[
            make_posting(external_posting_id="job-1"),
            make_posting(external_posting_id="job-2", title="Cloud Engineer"),
        ]
    )
    register_connector(connector)
    client = TestClient(app)

    response = client.post(
        "/api/v1/job-discovery/scans",
        headers=_scan_headers(),
        json={},
    )
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "completed"
    assert data["sources_total"] == 1
    assert data["sources_succeeded"] == 1
    assert data["postings_seen"] == 2
    assert data["postings_created"] == 2
    assert data["sources"][0]["status"] == "success"
    assert len(connector.calls) == 1
    assert connector.calls[0][1] == 500
    assert connector.last_client is not None
    assert connector.last_policy is not None
    assert connector.last_policy.allowed_hosts == frozenset(
        {"boards-api.greenhouse.io"}
    )
    budget = connector.last_budget
    assert budget is not None
    assert budget.budget_id
    assert budget.scan_id == data["scan_id"]
    assert budget.source_id == source.id
    assert budget.source_deadline_at <= budget.scan_deadline_at

    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 2
        assert session.query(JobScan).count() == 1

    scan_id = data["scan_id"]
    own = client.get(
        f"/api/v1/job-discovery/scans/{scan_id}",
        headers=_scan_headers(USER_A),
    )
    assert own.status_code == 200

    other = client.get(
        f"/api/v1/job-discovery/scans/{scan_id}",
        headers=_scan_headers(USER_B),
    )
    assert other.status_code == 404

    other_list = client.get(
        "/api/v1/job-discovery/scans", headers=_scan_headers(USER_B)
    )
    assert other_list.status_code == 200
    assert other_list.json()["data"]["total"] == 0

    admin = client.get(
        f"/api/v1/job-discovery/admin/scans/{scan_id}",
        headers=_scan_headers(ADMIN_ID),
    )
    assert admin.status_code == 200


def test_scan_issues_distinct_budgets_per_source(app, clean_registry):
    company = seed_company(app)
    source_a = seed_source(app, company, identifier="budget-a")
    source_b = seed_source(app, company, identifier="budget-b")
    connector = FakeConnector(postings=[])
    register_connector(connector)
    client = TestClient(app)

    response = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["sources_total"] == 2
    assert len(connector.budgets) == 2
    assert {budget.source_id for budget in connector.budgets} == {
        source_a.id,
        source_b.id,
    }
    assert {budget.scan_id for budget in connector.budgets} == {
        data["scan_id"]
    }
    assert len({budget.budget_id for budget in connector.budgets}) == 2
    assert all(
        budget.source_deadline_at <= budget.scan_deadline_at
        for budget in connector.budgets
    )


def test_manual_scan_cooldown_is_server_enforced(app, clean_registry):
    company = seed_company(app)
    seed_source(app, company)
    register_connector(FakeConnector(postings=[make_posting()]))
    client = TestClient(app)

    first = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert first.status_code == 201

    second = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert second.status_code == 429
    assert "retry-after" in {k.lower() for k in second.headers}


def test_scan_returns_503_when_no_connector_is_registered(app, clean_registry):
    company = seed_company(app)
    seed_source(app, company)
    client = TestClient(app)

    response = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert response.status_code == 503
    with app.state.session_factory() as session:
        assert session.query(JobScan).count() == 0


def test_mixed_sources_complete_with_errors(tmp_path, clean_registry):
    app = build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
    )
    company = seed_company(app)
    seed_source(app, company, provider="greenhouse", identifier="gh-board")
    seed_source(app, company, provider="lever", identifier="lever-board")
    register_connector(
        FakeConnector(
            provider="greenhouse",
            postings=[make_posting()],
        )
    )
    client = TestClient(app)

    response = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "completed_with_errors"
    assert data["sources_succeeded"] == 1
    assert data["sources_failed"] == 1
    statuses = {item["status"] for item in data["sources"]}
    assert statuses == {"success", "skipped"}


def test_connector_error_fails_source(app, clean_registry):
    company = seed_company(app)
    seed_source(app, company)
    register_connector(
        FakeConnector(
            error=ConnectorError(
                "provider_error",
                "Provider returned an error.",
                http_status=503,
            )
        )
    )
    client = TestClient(app)

    response = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["sources_failed"] == 1
    assert data["sources"][0]["error_code"] == "provider_error"
    assert data["sources"][0]["http_status"] == 503


def test_scan_scope_validation_and_source_limit(tmp_path, clean_registry):
    app = build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
        job_discovery_max_sources_per_scan=1,
    )
    company = seed_company(app)
    source = seed_source(app, company, identifier="board-1")
    seed_source(app, company, identifier="board-2")
    register_connector(FakeConnector(postings=[]))
    client = TestClient(app)

    both = client.post(
        "/api/v1/job-discovery/scans",
        headers=_scan_headers(),
        json={"company_id": company.id, "career_source_id": source.id},
    )
    assert both.status_code == 422

    too_many = client.post(
        "/api/v1/job-discovery/scans",
        headers=_scan_headers(),
        json={},
    )
    assert too_many.status_code == 409

    scoped = client.post(
        "/api/v1/job-discovery/scans",
        headers=_scan_headers(),
        json={"career_source_id": source.id},
    )
    assert scoped.status_code == 201
    assert scoped.json()["data"]["sources_total"] == 1


def test_incomplete_fetch_does_not_mark_postings_stale(
    tmp_path, clean_registry
):
    app = build_app(
        tmp_path, job_discovery_manual_scan_cooldown_seconds=0
    )
    company = seed_company(app)
    source = seed_source(app, company)
    posting = add_posting(app, company, source)
    connector = FakeConnector(postings=[], complete=False)
    register_connector(connector)
    client = TestClient(app)

    first = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert first.status_code == 201
    with app.state.session_factory() as session:
        assert session.get(JobPosting, posting.id).status == "active"

    connector.complete = True
    second = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert second.status_code == 201
    with app.state.session_factory() as session:
        assert session.get(JobPosting, posting.id).status == "stale"


def test_scan_budget_marks_remaining_sources_skipped(
    tmp_path, clean_registry
):
    app = build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
        job_discovery_scan_budget_seconds=0.000001,
        job_discovery_source_budget_seconds=1,
    )
    company = seed_company(app)
    seed_source(app, company, identifier="budget-1")
    seed_source(app, company, identifier="budget-2")
    register_connector(FakeConnector(postings=[]))
    client = TestClient(app)

    response = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["sources_total"] == 2
    assert data["sources_succeeded"] == 0
    statuses = {item["status"] for item in data["sources"]}
    assert statuses == {"skipped"}
    assert all(
        item["error_code"] == "scan_budget_exhausted"
        for item in data["sources"]
    )


def test_source_budget_marks_source_failed(tmp_path, clean_registry):
    app = build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
        job_discovery_scan_budget_seconds=10,
        job_discovery_source_budget_seconds=0.01,
    )
    company = seed_company(app)
    seed_source(app, company, identifier="source-budget")
    register_connector(
        FakeConnector(postings=[], delay_seconds=0.05)
    )
    client = TestClient(app)

    response = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["sources"][0]["status"] == "failed"
    assert data["sources"][0]["error_code"] == "source_budget_exhausted"


def test_scan_error_message_is_redacted(tmp_path, clean_registry):
    app = build_app(
        tmp_path, job_discovery_manual_scan_cooldown_seconds=0
    )
    company = seed_company(app)
    seed_source(app, company)
    register_connector(
        FakeConnector(
            error=ConnectorError(
                "provider_error",
                "failed https://api.example.com/jobs?token=secret "
                "user@example.com 10.0.0.5",
                http_status=500,
            )
        )
    )
    client = TestClient(app)

    response = client.post(
        "/api/v1/job-discovery/scans", headers=_scan_headers(), json={}
    )
    assert response.status_code == 201
    message = response.json()["data"]["sources"][0]["error_message"]
    assert "https://" not in message
    assert "secret" not in message
    assert "user@example.com" not in message
    assert "10.0.0.5" not in message
    assert "[url]" in message
    assert "[email]" in message
    assert "[ip]" in message


def test_scan_detail_always_returns_a_sources_list(app):
    from datetime import datetime, timezone

    from app.domains.job_discovery import read_models
    from app.models.job_discovery import JobScan

    now = datetime.now(timezone.utc)
    with app.state.session_factory() as session:
        scan = JobScan(
            initiated_by_user_id=USER_A,
            trigger="manual",
            status="completed",
            started_at=now,
            created_at=now,
        )
        session.add(scan)
        session.commit()
        session.refresh(scan)
        data = read_models.scan_detail(scan, [])
        assert data["sources"] == []
