"""H-03 Stage 3D: cancellation, deadlines and terminal scan states."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.domains.job_discovery import scans
from app.domains.job_discovery.connectors import register_connector
from app.domains.job_discovery.connectors.base import ConnectorResult
from app.domains.job_discovery.ingestion import ingest_postings
from app.domains.job_discovery.ingestion_limits import (
    IngestionLimits,
    guard_connector_postings,
)
from app.models.job_discovery import (
    CompanyCareerSource,
    JobPosting,
    JobScan,
)

from tests.job_discovery_helpers import (
    USER_A,
    USER_B,
    FakeConnector,
    add_posting,
    auth_headers,
    build_app,
    clean_registry,
    make_posting,
    seed_company,
    seed_source,
)


def _app(tmp_path, **overrides):
    return build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
        **overrides,
    )


def _running_scan_ids(app) -> list[tuple[str, str | None]]:
    with app.state.session_factory() as session:
        rows = (
            session.query(JobScan)
            .filter(JobScan.status == "running")
            .all()
        )
        return [(row.id, row.scope_career_source_id) for row in rows]


def _create_running_scan(app, *, user_id=USER_A, status="running") -> str:
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as session:
        scan = JobScan(
            initiated_by_user_id=user_id,
            trigger="manual",
            status=status,
            started_at=now,
            sources_total=1,
            created_at=now,
        )
        session.add(scan)
        session.commit()
        session.refresh(scan)
        return scan.id


def _scan(client, **body):
    return client.post(
        "/api/v1/job-discovery/scans",
        headers=auth_headers(),
        json=body,
    )


def _cancel(client, scan_id, user_id=USER_A):
    return client.post(
        f"/api/v1/job-discovery/scans/{scan_id}/cancel",
        headers=auth_headers(user_id),
    )


def _scan_status(app, scan_id):
    with app.state.session_factory() as session:
        scan = session.get(JobScan, scan_id)
        return scan.status, scan.error_summary, scan.finished_at


class BlockingConnector:
    def __init__(self, provider, started, release, postings=None):
        self.provider = provider
        self.started = started
        self.release = release
        self.postings = postings or []

    def fetch_postings(
        self, source, *, client, policy, budget, max_postings
    ):
        self.started.set()
        if not self.release.wait(timeout=10):
            raise RuntimeError("connector release timeout")
        return ConnectorResult(
            provider=self.provider,
            postings=self.postings,
            complete=True,
            http_status=200,
        )


class SlowConnector:
    provider = "greenhouse"

    def __init__(self, delay, postings):
        self.delay = delay
        self.postings = postings

    def fetch_postings(
        self, source, *, client, policy, budget, max_postings
    ):
        time.sleep(self.delay)
        return ConnectorResult(
            provider=self.provider,
            postings=self.postings,
            complete=True,
            http_status=200,
        )


class PerSourceConnector:
    provider = "greenhouse"

    def __init__(self, behaviour):
        self.behaviour = behaviour

    def fetch_postings(
        self, source, *, client, policy, budget, max_postings
    ):
        complete, postings = self.behaviour[source.identifier]
        return ConnectorResult(
            provider=self.provider,
            postings=postings,
            complete=complete,
            http_status=200,
        )


def test_cancel_is_owner_scoped_idempotent_and_terminal(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    scan_id = _create_running_scan(app)
    client = TestClient(app)
    try:
        other = _cancel(client, scan_id, USER_B)
        assert other.status_code == 404
        assert _scan_status(app, scan_id)[0] == "running"

        first = _cancel(client, scan_id, USER_A)
        assert first.status_code == 200
        data = first.json()["data"]
        assert data["status"] == "failed"
        assert data["terminal_reason"] == "cancelled"
        assert data["finished_at"] is not None
        assert _scan_status(app, scan_id)[0] == "failed"

        second = _cancel(client, scan_id, USER_A)
        assert second.status_code == 409
        assert _scan_status(app, scan_id)[0] == "failed"
    finally:
        scans._clear_cancel_event(scan_id)


def test_cancel_terminal_scan_is_not_overwritten(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    scan_id = _create_running_scan(app, status="completed")
    client = TestClient(app)
    response = _cancel(client, scan_id, USER_A)
    assert response.status_code == 409
    status, summary, _ = _scan_status(app, scan_id)
    assert status == "completed"
    assert summary is None


def test_cancellation_during_connector_discards_late_results(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    company = seed_company(app)
    seed_source(app, company)
    started = threading.Event()
    release = threading.Event()
    register_connector(
        BlockingConnector(
            "greenhouse", started, release, [make_posting()]
        )
    )
    client = TestClient(app)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_scan, client)
        assert started.wait(10)
        running = _running_scan_ids(app)
        assert len(running) == 1
        scan_id = running[0][0]
        scans._signal_cancel(scan_id)
        release.set()
        response = future.result(timeout=20)
    try:
        assert response.status_code == 201
        data = response.json()["data"]
        assert data["status"] == "failed"
        assert data["terminal_reason"] == "cancelled"
        assert data["sources"][0]["status"] == "skipped"
        assert data["sources"][0]["error_code"] == "scan_cancelled"
        with app.state.session_factory() as session:
            assert session.query(JobPosting).count() == 0
    finally:
        scans._clear_cancel_event(scan_id)


def test_cancelled_scan_does_not_mark_stale(tmp_path, clean_registry):
    app = _app(tmp_path)
    company = seed_company(app)
    source = seed_source(app, company)
    existing = add_posting(app, company, source, external_posting_id="old")
    started = threading.Event()
    release = threading.Event()
    register_connector(
        BlockingConnector(
            "greenhouse",
            started,
            release,
            [make_posting(external_posting_id="new")],
        )
    )
    client = TestClient(app)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_scan, client)
        assert started.wait(10)
        running = _running_scan_ids(app)
        scan_id = running[0][0]
        scans._signal_cancel(scan_id)
        release.set()
        response = future.result(timeout=20)
    try:
        assert response.status_code == 201
        with app.state.session_factory() as session:
            old = session.get(JobPosting, existing.id)
            assert old.status == "active"
            assert session.query(JobPosting).count() == 1
    finally:
        scans._clear_cancel_event(scan_id)


def test_scan_deadline_expiry_prevents_ingestion(tmp_path, clean_registry):
    app = _app(
        tmp_path,
        job_discovery_scan_budget_seconds=0.05,
        job_discovery_source_budget_seconds=10,
    )
    company = seed_company(app)
    seed_source(app, company)
    register_connector(SlowConnector(0.1, [make_posting()]))
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["terminal_reason"] == "timed_out"
    assert data["sources"][0]["error_code"] == "scan_budget_exhausted"
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 0


def test_source_deadline_expiry_prevents_late_ingestion(
    tmp_path, clean_registry
):
    app = _app(
        tmp_path,
        job_discovery_scan_budget_seconds=10,
        job_discovery_source_budget_seconds=0.03,
    )
    company = seed_company(app)
    seed_source(app, company)
    register_connector(SlowConnector(0.06, [make_posting()]))
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["sources"][0]["error_code"] == "source_budget_exhausted"
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 0


def test_complete_false_is_partial_and_not_completed(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    company = seed_company(app)
    source = seed_source(app, company)
    existing = add_posting(app, company, source, external_posting_id="old")
    register_connector(
        FakeConnector(
            postings=[make_posting(external_posting_id="new")],
            complete=False,
        )
    )
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["terminal_reason"] == "partial"
    assert data["sources"][0]["status"] == "failed"
    assert data["sources"][0]["error_code"] == "provider_incomplete"
    with app.state.session_factory() as session:
        old = session.get(JobPosting, existing.id)
        assert old.status == "active"
        assert session.query(JobPosting).count() == 2


def test_mixed_source_outcomes_produce_partial_scan(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    company = seed_company(app)
    seed_source(app, company, identifier="complete-source")
    seed_source(app, company, identifier="incomplete-source")
    register_connector(
        PerSourceConnector(
            {
                "complete-source": (
                    True,
                    [make_posting(external_posting_id="complete")],
                ),
                "incomplete-source": (
                    False,
                    [make_posting(external_posting_id="incomplete")],
                ),
            }
        )
    )
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "completed_with_errors"
    assert data["terminal_reason"] == "partial"
    assert data["sources_succeeded"] == 1
    assert data["sources_failed"] == 1
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 2


def test_concurrent_scans_have_independent_cancellation(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    company = seed_company(app)
    source_a = seed_source(
        app, company, provider="greenhouse", identifier="gh"
    )
    source_b = seed_source(
        app, company, provider="lever", identifier="lever"
    )
    started_a = threading.Event()
    release_a = threading.Event()
    started_b = threading.Event()
    release_b = threading.Event()
    register_connector(
        BlockingConnector(
            "greenhouse", started_a, release_a,
            [make_posting(external_posting_id="gh-job")],
        )
    )
    register_connector(
        BlockingConnector(
            "lever", started_b, release_b,
            [make_posting(external_posting_id="lever-job")],
        )
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(
            _scan,
            TestClient(app),
            career_source_id=str(source_a.id),
        )
        future_b = pool.submit(
            _scan,
            TestClient(app),
            career_source_id=str(source_b.id),
        )
        assert started_a.wait(10) and started_b.wait(10)
        running = dict(_running_scan_ids(app))
        scan_id_a = next(
            sid for sid, scope in running.items()
            if scope == source_a.id
        )
        scans._signal_cancel(scan_id_a)
        release_a.set()
        response_a = future_a.result(timeout=20)
        release_b.set()
        response_b = future_b.result(timeout=20)
    try:
        data_a = response_a.json()["data"]
        data_b = response_b.json()["data"]
        assert data_a["terminal_reason"] == "cancelled"
        assert data_b["status"] == "completed"
        assert data_b["terminal_reason"] == "completed"
        with app.state.session_factory() as session:
            rows = session.query(JobPosting).all()
            assert len(rows) == 1
            assert rows[0].career_source_id == source_b.id
    finally:
        scans._clear_cancel_event(scan_id_a)
        for scan_id, _scope in _running_scan_ids(app):
            scans._clear_cancel_event(scan_id)


class CancelOnReturnConnector:
    provider = "greenhouse"

    def __init__(self, started, release, holder, postings):
        self.started = started
        self.release = release
        self.holder = holder
        self.postings = postings

    def fetch_postings(
        self, source, *, client, policy, budget, max_postings
    ):
        self.started.set()
        if not self.release.wait(timeout=10):
            raise RuntimeError("connector release timeout")
        scan_id = self.holder.get("scan_id")
        if scan_id:
            scans._signal_cancel(scan_id)
        return ConnectorResult(
            provider=self.provider,
            postings=self.postings,
            complete=True,
            http_status=200,
        )


def test_cancellation_immediately_before_ingestion(tmp_path, clean_registry):
    app = _app(tmp_path)
    company = seed_company(app)
    seed_source(app, company)
    started = threading.Event()
    release = threading.Event()
    holder: dict[str, str] = {}
    register_connector(
        CancelOnReturnConnector(
            started, release, holder, [make_posting()]
        )
    )
    client = TestClient(app)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_scan, client)
        assert started.wait(10)
        running = _running_scan_ids(app)
        assert len(running) == 1
        scan_id = running[0][0]
        holder["scan_id"] = scan_id
        release.set()
        response = future.result(timeout=20)
    try:
        assert response.status_code == 201
        data = response.json()["data"]
        assert data["terminal_reason"] == "cancelled"
        assert data["sources"][0]["error_code"] == "scan_cancelled"
        with app.state.session_factory() as session:
            assert session.query(JobPosting).count() == 0
    finally:
        scans._clear_cancel_event(scan_id)


def test_guard_and_ingest_check_cancellation_hook(
    tmp_path, clean_registry
):
    limits = IngestionLimits(
        max_postings_per_source=10,
        max_postings_per_scan=10,
        max_metadata_entries=100,
        max_metadata_depth=4,
        max_metadata_bytes=10000,
        max_raw_description_chars=1_000_000,
        max_description_chars=20000,
    )

    def cancel():
        raise scans.ScanCancelledError("cancelled")

    with pytest.raises(scans.ScanCancelledError):
        guard_connector_postings(
            [make_posting()],
            source_id="source-a",
            per_source_limit=10,
            scan_remaining=10,
            limits=limits,
            should_stop=cancel,
        )

    app = _app(tmp_path)
    company = seed_company(app)
    source = seed_source(app, company)
    with app.state.session_factory() as session:
        source_row = session.get(CompanyCareerSource, source.id)
        calls = {"n": 0}

        def stop_after_first():
            calls["n"] += 1
            if calls["n"] > 1:
                raise scans.ScanCancelledError("cancelled")

        with pytest.raises(scans.ScanCancelledError):
            with session.begin_nested():
                ingest_postings(
                    session,
                    source=source_row,
                    postings=[
                        make_posting(external_posting_id="a"),
                        make_posting(external_posting_id="b"),
                    ],
                    scan_started_at=datetime.now(timezone.utc),
                    max_description_chars=20000,
                    should_stop=stop_after_first,
                )
        session.rollback()
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 0


def test_failed_terminal_reason_and_no_persistence(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    company = seed_company(app)
    seed_source(app, company)
    register_connector(
        FakeConnector(postings=[make_posting(title="x" * 301)])
    )
    client = TestClient(app)

    response = _scan(client)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["terminal_reason"] == "failed"
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 0


def test_scan_terminal_check_reads_persisted_state(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    scan_id = _create_running_scan(app)
    with app.state.session_factory() as session:
        row = session.get(JobScan, scan_id)
        assert scans._scan_is_terminal(session, scan_id) is False
        row.status = "failed"
        row.error_summary = "Scan cancelled."
        session.commit()
        assert scans._scan_is_terminal(session, scan_id) is True
    scans._clear_cancel_event(scan_id)
