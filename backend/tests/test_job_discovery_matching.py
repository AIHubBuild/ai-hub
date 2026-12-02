"""Tests for Job Discovery CV-to-job matching.

The AI provider is a scripted double installed through the same ai_core
wiring the application uses. The deterministic Resume ATS matcher owns
the score and evidence; the double only supplies recommendations.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.ai_core import AICore, DomainModelConfig, create_ai_core
from app.ai_core.providers.openai import ProviderError
from app.ai_core.run_records import RunStatus
from app.ai_core.run_records_db import SQLAlchemyRunRecordStore
from app.domains.job_discovery.matching import (
    JOB_MATCH_DOMAIN,
    JOB_MATCH_PROMPT_ID,
    JOB_MATCH_WORKFLOW_ID,
    wire_job_discovery_matching,
)
from app.domains.resume_ats.job_description import strip_boilerplate
from app.domains.resume_ats.matching import analyze_job_match
from app.domains.resume_ats.prompts import register_prompts
from app.models.resume import AtsAnalysisRecord
from tests.job_discovery_helpers import (
    USER_A,
    USER_B,
    add_posting,
    auth_headers,
    build_app,
    seed_company,
    seed_source,
)
from tests.profile_test_helpers import seed_complete_profile

RESUME_TEXT = (
    "Jane Doe\n"
    "IT Support Engineer at Acme GmbH (2021 - 2025)\n"
    "Administered Active Directory and Microsoft 365 for 400 users.\n"
    "Maintained VPN connectivity across 12 sites.\n"
    "Built PowerShell scripts that reduced onboarding time by 30%.\n"
    "Earned ITIL Foundation certification.\n"
    "Bachelor of Science in Computer Science.\n"
    "Supported Windows 10 and Windows 11 endpoints with 99.5% SLA compliance.\n"
)
JOB_DESCRIPTION = (
    "Requirements:\n"
    "- Active Directory administration\n"
    "- Microsoft 365 administration\n"
    "- VPN connectivity\n"
    "- PowerShell scripting\n"
    "- Windows administration\n"
    "- ITIL certification\n"
    "Experience:\n"
    "- 3+ years in an IT support role\n"
    "Qualifications:\n"
    "- Bachelor's degree in Computer Science\n"
)
FAKE_RECOMMENDATIONS = (
    "Add a concrete example of Intune administration if you have it."
)


class FakeProvider:
    def __init__(self, *, responses=None, error=None):
        self.responses = list(responses or [])
        self.error = error
        self.calls = 0

    def complete(self, *, system, user, model, temperature):
        self.calls += 1
        if self.error is not None:
            raise self.error
        if self.responses:
            return self.responses.pop(0)
        return FAKE_RECOMMENDATIONS


def install_ai(app: FastAPI, provider: FakeProvider) -> None:
    ai_core: AICore = create_ai_core(
        run_store=SQLAlchemyRunRecordStore(app.state.session_factory)
    )
    ai_core.llm_factory.register_config(
        DomainModelConfig(
            domain="resume_ats", provider="openai", model="test-model"
        )
    )
    ai_core.llm_factory.register_provider("openai", provider)
    register_prompts(ai_core.prompts)
    wire_job_discovery_matching(ai_core)
    app.state.ai_core = ai_core


@pytest.fixture
def app(tmp_path):
    app = build_app(tmp_path)
    seed_complete_profile(app, USER_A, USER_B)
    return app


@pytest.fixture
def client(app):
    install_ai(app, FakeProvider())
    return TestClient(app)


def seed_active_job(
    app: FastAPI,
    *,
    description: str = JOB_DESCRIPTION,
    status: str = "active",
):
    company = seed_company(
        app, name="Example Company", website="https://example.com"
    )
    source = seed_source(app, company, identifier="example-board")
    return add_posting(
        app,
        company,
        source,
        title="IT Support Engineer",
        description=description,
        status=status,
    )


def upload_resume(
    client: TestClient,
    *,
    user_id: str = USER_A,
    content: str = RESUME_TEXT,
) -> str:
    response = client.post(
        "/api/v1/resumes",
        files={"file": ("resume.txt", content.encode("utf-8"), "text/plain")},
        headers=auth_headers(user_id),
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["resume_id"]


def match(
    client: TestClient,
    job_id: str,
    resume_id: str,
    *,
    user_id: str = USER_A,
):
    return client.post(
        f"/api/v1/job-discovery/jobs/{job_id}/match",
        json={"resume_id": resume_id},
        headers=auth_headers(user_id),
    )


def test_match_returns_evidence_based_report(app, client):
    job = seed_active_job(app)
    resume_id = upload_resume(client)

    response = match(client, job.id, resume_id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is True
    data = body["data"]

    expected = analyze_job_match(
        RESUME_TEXT, strip_boilerplate(JOB_DESCRIPTION)
    )
    assert data["match_score"] == expected.estimated_score
    assert data["score_label"] == "Estimated resume-to-job match"
    assert data["requirement_coverage"] == expected.requirement_coverage
    assert data["evidence_confidence"] == expected.evidence_confidence
    assert data["matching_keywords"] == expected.supported_terms
    assert data["partial_keywords"] == expected.partial_terms
    assert data["unverified_keywords"] == expected.unverified_terms
    assert data["missing_keywords"] == expected.missing_terms
    assert data["score_breakdown"]
    assert data["recommendations"] == FAKE_RECOMMENDATIONS
    assert data["job"]["job_id"] == job.id
    assert data["job"]["title"] == job.title
    assert data["resume_id"] == resume_id
    assert data["run_id"]

    # The match report is not the tailoring workflow.
    assert "tailored_resume" not in data
    assert "cover_letter" not in data
    assert "improvement_suggestions" not in data

    categories = {
        item["category"] for item in data["requirement_analysis"]
    }
    assert "experience" in categories
    assert "qualifications" in categories

    record = app.state.ai_core.run_records.get(data["run_id"])
    assert record is not None
    assert record.workflow_id == JOB_MATCH_WORKFLOW_ID
    assert record.domain == JOB_MATCH_DOMAIN
    assert record.user_id == USER_A
    assert record.prompt_id == JOB_MATCH_PROMPT_ID
    assert record.prompt_version is not None
    assert record.status is RunStatus.SUCCESS
    assert record.input_state["job_description"] == JOB_DESCRIPTION

    # The lightweight match must not create Resume ATS analysis rows.
    with app.state.session_factory() as session:
        assert session.query(AtsAnalysisRecord).count() == 0


def test_match_uses_full_job_description_not_list_snippet(app, client):
    description = (
        "About us: "
        + ("We build reliable systems for customers. " * 20)
        + "\n\nRequirements:\n"
        "- Active Directory administration\n"
        "- Intune administration\n"
    )
    job = seed_active_job(app, description=description)
    resume_id = upload_resume(client)

    response = match(client, job.id, resume_id)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    expected = analyze_job_match(
        RESUME_TEXT, strip_boilerplate(description)
    )
    assert data["match_score"] == expected.estimated_score
    assert "active directory" in data["matching_keywords"]
    assert "intune" in data["missing_keywords"]


def test_match_warns_on_boilerplate_only_description(tmp_path):
    app = build_app(tmp_path)
    seed_complete_profile(app, USER_A)
    install_ai(app, FakeProvider())
    job = seed_active_job(
        app,
        description=(
            "About us: We are a growing company. "
            "Benefits: free coffee and a great team."
        ),
    )
    with TestClient(app) as test_client:
        resume_id = upload_resume(test_client)
        response = match(test_client, job.id, resume_id)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["job_description_warning"]
    assert data["match_score"] == 0


def test_match_of_other_users_resume_returns_404(app, client):
    job = seed_active_job(app)
    resume_id = upload_resume(client, user_id=USER_A)

    response = match(client, job.id, resume_id, user_id=USER_B)

    assert response.status_code == 404
    assert response.json()["message"] == "Resume not found."
    assert app.state.ai_core.run_records.list_for_user(USER_B) == []


def test_match_requires_active_job(app, client):
    job = seed_active_job(app, status="stale")
    resume_id = upload_resume(client)

    response = match(client, job.id, resume_id)

    assert response.status_code == 404
    assert response.json()["message"] == "Job posting not found."


def test_match_unknown_job_returns_404(app, client):
    resume_id = upload_resume(client)

    response = match(
        client, "550e8400-e29b-41d4-a716-446655440000", resume_id
    )

    assert response.status_code == 404
    assert response.json()["message"] == "Job posting not found."


def test_match_requires_authentication(app, client):
    job = seed_active_job(app)
    resume_id = upload_resume(client)

    response = client.post(
        f"/api/v1/job-discovery/jobs/{job.id}/match",
        json={"resume_id": resume_id},
    )

    assert response.status_code == 401


def test_match_requires_verified_email(app, client):
    job = seed_active_job(app)
    resume_id = upload_resume(client)

    response = client.post(
        f"/api/v1/job-discovery/jobs/{job.id}/match",
        json={"resume_id": resume_id},
        headers=auth_headers(USER_A, email_verified=False),
    )

    assert response.status_code == 403
    assert response.json()["message"] == "Email verification is required."


def test_match_requires_complete_profile(app, client):
    job = seed_active_job(app)
    unprofiled = "880e8400-e29b-41d4-a716-446655440099"

    response = client.post(
        f"/api/v1/job-discovery/jobs/{job.id}/match",
        json={"resume_id": "550e8400-e29b-41d4-a716-446655440000"},
        headers=auth_headers(unprofiled),
    )

    assert response.status_code == 403
    assert response.json()["message"] == "Profile completion required."


def test_match_without_provider_returns_503_and_no_run(tmp_path):
    app = build_app(tmp_path)
    seed_complete_profile(app, USER_A)
    job = seed_active_job(app)
    with TestClient(app) as test_client:
        resume_id = upload_resume(test_client)
        response = match(test_client, job.id, resume_id)

    assert response.status_code == 503
    assert response.json()["success"] is False
    assert app.state.ai_core.run_records.list_for_user(USER_A) == []
    with app.state.session_factory() as session:
        assert session.query(AtsAnalysisRecord).count() == 0


def test_match_provider_failure_returns_502_and_error_run(tmp_path):
    app = build_app(tmp_path)
    seed_complete_profile(app, USER_A)
    install_ai(
        app,
        FakeProvider(
            error=ProviderError(
                "AI provider returned HTTP 500.", status=500
            )
        ),
    )
    job = seed_active_job(app)
    with TestClient(app) as test_client:
        resume_id = upload_resume(test_client)
        response = match(test_client, job.id, resume_id)

    assert response.status_code == 502
    assert response.json()["success"] is False
    records = app.state.ai_core.run_records.list_for_user(USER_A)
    assert len(records) == 1
    assert records[0].status is RunStatus.ERROR
    assert records[0].workflow_id == JOB_MATCH_WORKFLOW_ID
    with app.state.session_factory() as session:
        assert session.query(AtsAnalysisRecord).count() == 0


def test_match_rejects_missing_resume_id(app, client):
    job = seed_active_job(app)

    response = client.post(
        f"/api/v1/job-discovery/jobs/{job.id}/match",
        json={},
        headers=auth_headers(USER_A),
    )

    assert response.status_code == 422
