"""Greenhouse and Lever connector tests using mocked provider responses."""

from __future__ import annotations

import pytest

from app.domains.job_discovery.connectors import (
    CareerSourceRef,
    ConnectorError,
    register_builtin_connectors,
    registered_providers,
)
from app.domains.job_discovery.connectors.greenhouse import (
    GreenhouseConnector,
)
from app.domains.job_discovery.connectors.lever import LeverConnector
from app.domains.job_discovery.connectors.common import (
    infer_country_code,
    infer_region,
)
from app.domains.job_discovery.http_runtime import ProviderRateLimitError
from app.domains.job_discovery.http_safety import (
    SafeHttpClient,
    SafeHttpFetchError,
)
from app.models.job_discovery import JobPosting
from fastapi.testclient import TestClient
from tests.job_discovery_helpers import (
    USER_A,
    app,
    auth_headers,
    build_app,
    clean_registry,
    seed_company,
    seed_source,
)


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def fetch_json(self, url, *, policy, source_id):
        self.calls.append(
            {"url": url, "policy": policy, "source_id": source_id}
        )
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def source(
    *,
    provider: str = "greenhouse",
    identifier: str = "example-board",
    region: str = "global",
) -> CareerSourceRef:
    return CareerSourceRef(
        source_id="source-1",
        company_name="Example Company",
        provider=provider,
        identifier=identifier,
        region=region,
        base_url=None,
        config=None,
    )


def fetch(connector, client, *, max_postings=1000, src=None):
    return connector.fetch_postings(
        src or source(provider=connector.provider),
        client=client,
        policy=object(),
        budget=object(),
        max_postings=max_postings,
    )


def greenhouse_job(job_id: int, title: str = "IT Support Engineer"):
    return {
        "id": job_id,
        "title": title,
        "absolute_url": (
            f"https://boards.greenhouse.io/example-board/jobs/{job_id}"
        ),
        "content": (
            "<p>Hybrid role supporting Microsoft 365 and Active Directory.</p>"
        ),
        "location": {"name": "Berlin, Germany"},
        "departments": [{"name": "IT"}],
        "updated_at": "2026-01-02T03:04:05Z",
    }


def lever_job(job_id: int, title: str = "Data Engineer"):
    return {
        "id": f"lever-{job_id}",
        "text": title,
        "hostedUrl": f"https://jobs.lever.co/example-board/lever-{job_id}",
        "applyUrl": (
            f"https://jobs.lever.co/example-board/lever-{job_id}/apply"
        ),
        "description": "<p>Build reliable data pipelines.</p>",
        "lists": [
            {"text": "Requirements", "content": "<li>Python and SQL</li>"}
        ],
        "categories": {
            "location": "Munich",
            "team": "Data",
            "commitment": "Full-time",
            "allLocations": ["Munich", "Germany"],
        },
        "workplaceType": "hybrid",
        "createdAt": 1700000000000,
    }


def test_greenhouse_maps_public_job_fields():
    client = FakeClient([({"jobs": [greenhouse_job(101)]}, 200)])

    result = fetch(GreenhouseConnector(), client)

    assert result.provider == "greenhouse"
    assert result.complete is True
    assert result.http_status == 200
    assert len(result.postings) == 1
    posting = result.postings[0]
    assert posting.external_posting_id == "101"
    assert posting.title == "IT Support Engineer"
    assert posting.source_url.endswith("/jobs/101")
    assert posting.apply_url == posting.source_url
    assert posting.location_text == "Berlin, Germany"
    assert posting.city == "Berlin"
    assert posting.country_code == "DE"
    assert posting.workplace_type == "hybrid"
    assert posting.department == "IT"
    assert posting.posted_at is None
    assert posting.provider_metadata["provider"] == "greenhouse"
    assert "provider_updated_at" in posting.provider_metadata
    assert client.calls[0]["url"] == (
        "https://boards-api.greenhouse.io/v1/boards/"
        "example-board/jobs?content=true"
    )
    assert client.calls[0]["source_id"] == "source-1"


def test_greenhouse_invalid_identifier_is_rejected_before_fetch():
    client = FakeClient([])

    with pytest.raises(ConnectorError) as exc:
        fetch(
            GreenhouseConnector(),
            client,
            src=source(identifier="bad board!"),
        )

    assert exc.value.code == "invalid_board_identifier"
    assert client.calls == []


def test_greenhouse_invalid_shape_and_invalid_postings_are_handled():
    with pytest.raises(ConnectorError) as exc:
        fetch(GreenhouseConnector(), FakeClient([({"jobs": "no"}, 200)]))
    assert exc.value.code == "invalid_provider_response"

    result = fetch(
        GreenhouseConnector(),
        FakeClient([({"jobs": [{"id": 1}, greenhouse_job(2)]}, 200)]),
    )
    assert len(result.postings) == 1
    assert result.complete is False


def test_greenhouse_limit_and_provider_errors():
    jobs = [greenhouse_job(index) for index in range(3)]
    result = fetch(
        GreenhouseConnector(),
        FakeClient([({"jobs": jobs}, 200)]),
        max_postings=2,
    )
    assert len(result.postings) == 3
    assert result.complete is False

    with pytest.raises(ConnectorError) as exc:
        fetch(
            GreenhouseConnector(),
            FakeClient([SafeHttpFetchError("http_error", status=503)]),
        )
    assert exc.value.code == "provider_unavailable"
    assert exc.value.http_status == 503

    with pytest.raises(ConnectorError) as exc:
        fetch(
            GreenhouseConnector(),
            FakeClient([SafeHttpFetchError("total_timeout")]),
        )
    assert exc.value.code == "provider_timeout"

    with pytest.raises(ConnectorError) as exc:
        fetch(
            GreenhouseConnector(),
            FakeClient([SafeHttpFetchError("http_error", status=429)]),
        )
    assert exc.value.code == "provider_rate_limited"

    with pytest.raises(ConnectorError) as exc:
        fetch(
            GreenhouseConnector(),
            FakeClient([SafeHttpFetchError("http_error", status=404)]),
        )
    assert exc.value.code == "invalid_board_identifier"

    with pytest.raises(ConnectorError) as exc:
        fetch(
            GreenhouseConnector(),
            FakeClient([ProviderRateLimitError()]),
        )
    assert exc.value.code == "provider_rate_limited"


def test_lever_maps_public_job_fields():
    client = FakeClient([([lever_job(1)], 200)])

    result = fetch(LeverConnector(), client)

    assert result.provider == "lever"
    assert result.complete is True
    assert len(result.postings) == 1
    posting = result.postings[0]
    assert posting.external_posting_id == "lever-1"
    assert posting.title == "Data Engineer"
    assert posting.source_url.endswith("/lever-1")
    assert posting.apply_url.endswith("/lever-1/apply")
    assert posting.location_text == "Munich"
    assert posting.city == "Munich"
    assert posting.country_code == "DE"
    assert posting.workplace_type == "hybrid"
    assert posting.employment_type == "Full-time"
    assert posting.department == "Data"
    assert posting.posted_at is not None
    assert "Build reliable data pipelines." in posting.description
    assert "Requirements" in posting.description
    assert client.calls[0]["url"].startswith(
        "https://api.lever.co/v0/postings/example-board?"
    )
    assert "mode=json" in client.calls[0]["url"]


def test_lever_pagination_and_eu_host():
    first_page = [lever_job(index) for index in range(100)]
    second_page = [lever_job(100)]
    client = FakeClient([(first_page, 200), (second_page, 200)])

    result = fetch(
        LeverConnector(),
        client,
        max_postings=150,
        src=source(provider="lever", region="eu"),
    )

    assert result.complete is True
    assert len(result.postings) == 101
    assert len(client.calls) == 2
    assert client.calls[0]["url"].startswith(
        "https://api.eu.lever.co/v0/postings/example-board?"
    )
    assert "skip=0" in client.calls[0]["url"]
    assert "limit=100" in client.calls[0]["url"]
    assert "skip=100" in client.calls[1]["url"]


def test_lever_truncation_and_invalid_response():
    result = fetch(
        LeverConnector(),
        FakeClient([([lever_job(1), lever_job(2)], 200)]),
        max_postings=1,
    )
    assert result.complete is False
    assert len(result.postings) == 2

    with pytest.raises(ConnectorError) as exc:
        fetch(LeverConnector(), FakeClient([({"jobs": []}, 200)]))
    assert exc.value.code == "invalid_provider_response"


def test_lever_invalid_identifier_is_rejected_before_fetch():
    client = FakeClient([])

    with pytest.raises(ConnectorError) as exc:
        fetch(
            LeverConnector(),
            client,
            src=source(provider="lever", identifier="../bad"),
        )

    assert exc.value.code == "invalid_board_identifier"
    assert client.calls == []


def test_builtin_connectors_register_once(clean_registry):
    register_builtin_connectors()
    register_builtin_connectors()

    assert registered_providers() == frozenset({"greenhouse", "lever"})


def test_manual_scan_with_greenhouse_connector_persists_jobs(
    app, clean_registry, monkeypatch
):
    company = seed_company(app)
    seed_source(app, company, identifier="example-board")
    register_builtin_connectors()

    def fake_fetch_json(self, url, *, policy, source_id):
        assert "boards-api.greenhouse.io" in url
        assert source_id
        return {"jobs": [greenhouse_job(201, "Desktop Support Engineer")]}, 200

    monkeypatch.setattr(SafeHttpClient, "fetch_json", fake_fetch_json)
    client = TestClient(app)

    response = client.post(
        "/api/v1/job-discovery/scans",
        headers=auth_headers(USER_A),
        json={},
    )

    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert data["postings_created"] == 1
    assert data["sources_succeeded"] == 1
    with app.state.session_factory() as session:
        posting = session.query(JobPosting).one()
        assert posting.title == "Desktop Support Engineer"
        assert posting.country_code == "DE"
        assert posting.provider == "greenhouse"


def test_application_startup_registers_builtins_outside_test(
    tmp_path, clean_registry
):
    build_app(tmp_path, environment="development")

    assert registered_providers() == frozenset({"greenhouse", "lever"})


def test_global_country_and_region_inference_from_provider_locations():
    assert infer_country_code("Berlin, Germany") == "DE"
    assert infer_country_code("Lagos, Nigeria") == "NG"
    assert infer_country_code("New York, NY, United States") == "US"
    assert infer_country_code("London, United Kingdom") == "GB"
    assert infer_country_code("UK") == "GB"
    assert infer_country_code("Paris, France") == "FR"
    assert infer_country_code("Remote") is None

    assert infer_region("New York, NY, United States") == "NY"
    assert infer_region("Parsdorf, Bavaria, Germany") == "Bavaria"
    assert infer_region("London, United Kingdom") is None
