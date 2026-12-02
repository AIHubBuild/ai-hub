"""H-03 Stage 3C: central ingestion validation and resource limits."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.domains.job_discovery.connectors import register_connector
from app.domains.job_discovery.ingestion_limits import (
    HARD_MAX_POSTINGS_PER_SCAN,
    HARD_MAX_POSTINGS_PER_SOURCE,
    IngestionLimits,
    InvalidIngestionResultError,
    guard_connector_postings,
)
from app.domains.job_discovery.schemas import CompanyCreate
from app.models.job_discovery import JobPosting, JobScan, JobScanSource

from tests.job_discovery_helpers import (
    FakeConnector,
    add_posting,
    auth_headers,
    build_app,
    clean_registry,
    make_posting,
    seed_company,
    seed_source,
)


def _limits(**overrides) -> IngestionLimits:
    values = dict(
        max_postings_per_source=5000,
        max_postings_per_scan=20000,
        max_metadata_entries=100,
        max_metadata_depth=4,
        max_metadata_bytes=10000,
        max_raw_description_chars=1_000_000,
        max_description_chars=20000,
    )
    values.update(overrides)
    return IngestionLimits(**values)


def _postings(count: int, **overrides):
    return [
        make_posting(external_posting_id=f"job-{index}", **overrides)
        for index in range(count)
    ]


def _guard(postings, *, per_source=5000, scan_remaining=20000, limits=None):
    return guard_connector_postings(
        postings,
        source_id="source-a",
        per_source_limit=per_source,
        scan_remaining=scan_remaining,
        limits=limits or _limits(),
    )


def _scan(client):
    return client.post(
        "/api/v1/job-discovery/scans",
        headers=auth_headers(),
        json={},
    )


# ---------------------------------------------------------------------------
# Central guard unit tests
# ---------------------------------------------------------------------------


def test_guard_truncates_at_configured_source_limit():
    batch = _guard(_postings(3), per_source=2, limits=_limits())
    assert batch.accepted == 2
    assert batch.inspected == 3
    assert batch.truncated is True
    assert batch.complete is False


def test_guard_clamps_to_source_hard_ceiling():
    batch = _guard(
        _postings(3),
        per_source=10,
        limits=_limits(max_postings_per_source=2),
    )
    assert batch.accepted == 2
    assert batch.truncated is True


def test_limits_from_settings_cannot_exceed_hard_ceilings():
    settings = SimpleNamespace(
        job_discovery_max_postings_per_source=999999,
        job_discovery_max_postings_per_scan=999999,
        job_discovery_max_metadata_entries=999999,
        job_discovery_max_metadata_depth=999999,
        job_discovery_max_metadata_bytes=999999,
        job_discovery_max_raw_description_chars=9999999,
        job_discovery_max_description_chars=999999,
    )
    limits = IngestionLimits.from_settings(settings)
    assert limits.max_postings_per_source == HARD_MAX_POSTINGS_PER_SOURCE
    assert limits.max_postings_per_scan == HARD_MAX_POSTINGS_PER_SCAN
    assert limits.max_metadata_entries == 1000
    assert limits.max_metadata_depth == 10
    assert limits.max_metadata_bytes == 10000
    assert limits.max_raw_description_chars == 5_000_000
    assert limits.max_description_chars == 100000


def test_guard_respects_scan_remaining():
    limits = _limits(max_postings_per_scan=2)
    first = _guard(_postings(2), scan_remaining=2, limits=limits)
    second = _guard(_postings(2), scan_remaining=0, limits=limits)
    assert first.accepted == 2
    assert first.complete is True
    assert second.accepted == 0
    assert second.truncated is True
    assert second.complete is False


def test_guard_bounds_infinite_iterable():
    counter = {"n": 0}

    def infinite():
        while True:
            counter["n"] += 1
            yield make_posting(
                external_posting_id=f"job-{counter['n']}"
            )

    batch = _guard(infinite(), per_source=2)
    assert batch.accepted == 2
    assert batch.truncated is True
    assert counter["n"] <= 3


def test_guard_rejects_non_iterable_result():
    with pytest.raises(InvalidIngestionResultError):
        _guard(None)


def test_guard_rejects_oversized_title_and_external_id():
    title = _guard([make_posting(title="x" * 301)])
    external = _guard([make_posting(external_posting_id="x" * 256)])
    assert title.rejected == 1 and title.accepted == 0
    assert external.rejected == 1 and external.accepted == 0


def test_guard_rejects_oversized_description_and_truncates_normal():
    rejected = _guard(
        [make_posting(description="x" * 101)],
        limits=_limits(max_raw_description_chars=100),
    )
    accepted = _guard([make_posting(description="x" * 30000)])
    assert rejected.rejected == 1
    assert accepted.accepted == 1
    assert accepted.postings[0].description_truncated is True


@pytest.mark.parametrize(
    "metadata",
    [
        {"a": {"b": {"c": 1}}},
        {"a": 1, "b": 2, "c": 3},
        {"a": {1, 2}},
        {"a": b"bytes"},
        {"a": 10 ** 1000},
        {"a": "x" * 200},
        {"a": float("inf")},
    ],
)
def test_guard_rejects_unsafe_or_oversized_metadata(metadata):
    batch = _guard(
        [make_posting(provider_metadata=metadata)],
        limits=_limits(
            max_metadata_depth=2,
            max_metadata_entries=2,
            max_metadata_bytes=50,
        ),
    )
    assert batch.rejected == 1
    assert batch.accepted == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"title": 123},
        {"description": object()},
        {"posted_at": "yesterday"},
        {"apply_url": 123},
        {"provider_metadata": "not-a-dict"},
    ],
)
def test_guard_rejects_invalid_field_types(overrides):
    batch = _guard([make_posting(**overrides)])
    assert batch.rejected == 1
    assert batch.accepted == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_url": "http://api.example.com/jobs/1"},
        {"apply_url": "javascript:alert(1)"},
        {"source_url": "https://user:pass@api.example.com/jobs/1"},
        {"apply_url": "https://user:pass@api.example.com/apply"},
        {"source_url": "https://api.example.com/" + "a" * 1000},
    ],
)
def test_guard_rejects_malformed_urls(overrides):
    batch = _guard([make_posting(**overrides)])
    assert batch.rejected == 1
    assert batch.accepted == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("location_text", "x" * 301),
        ("city", "x" * 201),
        ("region", "x" * 201),
        ("employment_type", "x" * 65),
        ("department", "x" * 201),
        ("salary_text", "x" * 201),
        ("country_code", "DEU"),
    ],
)
def test_guard_rejects_oversized_or_invalid_fields(field, value):
    batch = _guard([make_posting(**{field: value})])
    assert batch.rejected == 1
    assert batch.accepted == 0


def test_company_name_limit_is_admin_controlled():
    with pytest.raises(ValidationError):
        CompanyCreate(name="x" * 201)
    assert CompanyCreate(name="x" * 200).name == "x" * 200


def test_guard_deduplicates_within_source_only():
    first = make_posting(external_posting_id="job-1", title="First")
    second = make_posting(external_posting_id="job-1", title="Second")
    batch = _guard([first, second])
    assert batch.accepted == 1
    assert batch.duplicates_within_source == 1
    assert batch.complete is True
    assert batch.postings[0].title == "First"


# ---------------------------------------------------------------------------
# Scan-boundary integration tests
# ---------------------------------------------------------------------------


def test_scan_truncates_configured_max_and_marks_partial(
    tmp_path, clean_registry
):
    app = build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
        job_discovery_max_postings_per_source=2,
    )
    company = seed_company(app)
    seed_source(app, company)
    register_connector(FakeConnector(postings=_postings(3)))
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["sources_succeeded"] == 0
    assert data["sources_failed"] == 1
    source = data["sources"][0]
    assert source["status"] == "failed"
    assert source["error_code"] == "ingestion_partial"
    assert source["postings_fetched"] == 3
    assert source["postings_created"] == 2
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 2


def test_scan_scan_wide_ceiling_marks_later_source_partial(
    tmp_path, clean_registry
):
    app = build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
        job_discovery_max_postings_per_source=10,
        job_discovery_max_postings_per_scan=2,
    )
    company = seed_company(app)
    seed_source(app, company, identifier="source-a")
    seed_source(app, company, identifier="source-b")
    register_connector(FakeConnector(postings=_postings(2)))
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["sources_succeeded"] == 1
    assert data["sources_failed"] == 1
    assert data["status"] == "completed_with_errors"
    statuses = {item["status"] for item in data["sources"]}
    assert statuses == {"success", "failed"}
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 2


def test_scan_infinite_generator_is_bounded(tmp_path, clean_registry):
    app = build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
        job_discovery_max_postings_per_source=2,
    )
    company = seed_company(app)
    seed_source(app, company)
    counter = {"n": 0}

    def infinite():
        while True:
            counter["n"] += 1
            yield make_posting(
                external_posting_id=f"job-{counter['n']}"
            )

    register_connector(FakeConnector(postings=infinite()))
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    assert counter["n"] <= 3
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 2


def test_scan_invalid_postings_never_reach_database(
    tmp_path, clean_registry
):
    app = build_app(
        tmp_path, job_discovery_manual_scan_cooldown_seconds=0
    )
    company = seed_company(app)
    seed_source(app, company)
    register_connector(
        FakeConnector(
            postings=[
                make_posting(
                    external_posting_id="bad-1",
                    title="x" * 301,
                    description="SECRET-PAYLOAD",
                ),
                make_posting(
                    external_posting_id="bad-2",
                    source_url="http://api.example.com/jobs/2",
                    description="SECRET-PAYLOAD",
                ),
            ]
        )
    )
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["sources"][0]["error_code"] == "ingestion_partial"
    assert "SECRET-PAYLOAD" not in data["sources"][0]["error_message"]
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 0


def test_scan_truncation_does_not_mark_stale(tmp_path, clean_registry):
    app = build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
        job_discovery_max_postings_per_source=2,
    )
    company = seed_company(app)
    source = seed_source(app, company)
    existing = add_posting(app, company, source)
    register_connector(FakeConnector(postings=_postings(3)))
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    with app.state.session_factory() as session:
        refreshed = session.get(JobPosting, existing.id)
        assert refreshed.status == "active"


def test_scan_duplicate_within_source_single_write(
    tmp_path, clean_registry
):
    app = build_app(
        tmp_path, job_discovery_manual_scan_cooldown_seconds=0
    )
    company = seed_company(app)
    seed_source(app, company)
    register_connector(
        FakeConnector(
            postings=[
                make_posting(external_posting_id="job-1"),
                make_posting(external_posting_id="job-1"),
            ]
        )
    )
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "completed"
    assert data["postings_created"] == 1
    assert data["duplicates_detected"] >= 1
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 1


def test_scan_cross_source_duplicates_are_not_merged(
    tmp_path, clean_registry
):
    app = build_app(
        tmp_path, job_discovery_manual_scan_cooldown_seconds=0
    )
    company = seed_company(app)
    seed_source(app, company, identifier="source-a")
    seed_source(app, company, identifier="source-b")
    register_connector(FakeConnector(postings=_postings(1)))
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "completed"
    assert data["postings_created"] == 2
    assert data["duplicates_detected"] >= 1
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 2


def test_scan_source_config_cannot_raise_global_limits(
    tmp_path, clean_registry
):
    app = build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
        job_discovery_max_postings_per_source=2,
    )
    company = seed_company(app)
    seed_source(
        app,
        company,
        config={"max_postings": 999999},
    )
    register_connector(FakeConnector(postings=_postings(3)))
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["sources"][0]["error_code"] == "ingestion_partial"
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 2


def test_scan_valid_postings_still_complete(tmp_path, clean_registry):
    app = build_app(
        tmp_path, job_discovery_manual_scan_cooldown_seconds=0
    )
    company = seed_company(app)
    seed_source(app, company)
    register_connector(FakeConnector(postings=_postings(2)))
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "completed"
    assert data["postings_created"] == 2
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 2
        assert session.query(JobScan).count() == 1
        assert session.query(JobScanSource).count() == 1
