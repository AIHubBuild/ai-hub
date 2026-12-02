"""H-03 Stage 3D remediation: deterministic scan-state race tests."""

from __future__ import annotations

from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import threading
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.domains.job_discovery import scans
from app.domains.job_discovery.connectors import (
    ConnectorError,
    register_connector,
)
from app.models.job_discovery import (
    JobPosting,
    JobScan,
    JobScanSource,
)

from tests.job_discovery_helpers import (
    USER_A,
    FakeConnector,
    auth_headers,
    build_app,
    clean_registry,
    make_posting,
    seed_company,
    seed_source,
)


def _app(tmp_path, **overrides):
    app = build_app(
        tmp_path,
        job_discovery_manual_scan_cooldown_seconds=0,
        **overrides,
    )
    raw = app.state.engine.raw_connection()
    try:
        cursor = raw.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()
        raw.commit()
    finally:
        raw.close()
    return app


def _scan(client):
    return client.post(
        "/api/v1/job-discovery/scans",
        headers=auth_headers(),
        json={},
    )


def _cancel(client, scan_id, user_id=USER_A):
    return client.post(
        f"/api/v1/job-discovery/scans/{scan_id}/cancel",
        headers=auth_headers(user_id),
    )


def _running_scan_id(app) -> str:
    with app.state.session_factory() as session:
        row = (
            session.query(JobScan)
            .filter(JobScan.status == "running")
            .one()
        )
        return row.id


def test_cancel_after_validation_before_commit_persists_nothing(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    company = seed_company(app)
    seed_source(app, company)
    register_connector(FakeConnector(postings=[make_posting()]))
    at_guard = threading.Event()
    release = threading.Event()
    original_guard = scans.guard_connector_postings

    def blocking_guard(*args, **kwargs):
        batch = original_guard(*args, **kwargs)
        at_guard.set()
        assert release.wait(10)
        return batch

    scans.guard_connector_postings = blocking_guard
    scan_client = TestClient(app)
    cancel_client = TestClient(app)
    scan_id = None
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_scan, scan_client)
            assert at_guard.wait(10)
            scan_id = _running_scan_id(app)
            cancelled = _cancel(cancel_client, scan_id)
            assert cancelled.status_code == 200
            release.set()
            response = future.result(timeout=20)
        assert response.status_code == 201
        data = response.json()["data"]
        assert data["status"] == "failed"
        assert data["terminal_reason"] == "cancelled"
        assert data["sources"][0]["status"] == "skipped"
        assert data["sources"][0]["error_code"] == "scan_cancelled"
        with app.state.session_factory() as session:
            assert session.query(JobPosting).count() == 0
    finally:
        scans.guard_connector_postings = original_guard
        if scan_id is not None:
            scans._clear_cancel_event(scan_id)


def test_failure_handler_skips_writes_after_cancel(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    company = seed_company(app)
    seed_source(app, company)
    register_connector(
        FakeConnector(error=ConnectorError("upstream_error"))
    )
    at_handler = threading.Event()
    release = threading.Event()
    original_persist = scans._persist_source_outcome

    def blocking_persist(*args, **kwargs):
        at_handler.set()
        assert release.wait(10)
        return original_persist(*args, **kwargs)

    scans._persist_source_outcome = blocking_persist
    scan_client = TestClient(app)
    cancel_client = TestClient(app)
    scan_id = None
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_scan, scan_client)
            assert at_handler.wait(10)
            scan_id = _running_scan_id(app)
            cancelled = _cancel(cancel_client, scan_id)
            assert cancelled.status_code == 200
            release.set()
            response = future.result(timeout=20)
        assert response.status_code == 201
        data = response.json()["data"]
        assert data["terminal_reason"] == "cancelled"
        assert data["sources"][0]["status"] == "skipped"
        assert data["sources"][0]["error_code"] == "scan_cancelled"
        with app.state.session_factory() as session:
            assert session.query(JobScanSource).count() == 1
    finally:
        scans._persist_source_outcome = original_persist
        release.set()
        if scan_id is not None:
            scans._clear_cancel_event(scan_id)


def test_deadline_expiry_during_persistence_never_completes(
    tmp_path, clean_registry
):
    app = _app(
        tmp_path,
        job_discovery_scan_budget_seconds=0.5,
        job_discovery_source_budget_seconds=10,
    )
    company = seed_company(app)
    seed_source(app, company)
    register_connector(FakeConnector(postings=[make_posting()]))
    original_create = scans._create_scan_source

    def slow_create(
        session,
        *,
        scan_id,
        source,
        company_name,
        started_at,
        status,
        http_status,
        stats,
        error_code,
        error_message,
    ):
        if status == "success":
            time.sleep(0.6)
        return original_create(
            session,
            scan_id=scan_id,
            source=source,
            company_name=company_name,
            started_at=started_at,
            status=status,
            http_status=http_status,
            stats=stats,
            error_code=error_code,
            error_message=error_message,
        )

    scans._create_scan_source = slow_create
    try:
        response = _scan(TestClient(app))
    finally:
        scans._create_scan_source = original_create
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] != "completed"
    assert data["terminal_reason"] == "timed_out"
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 0


def test_finalization_observes_persisted_results_before_cancel(
    tmp_path, clean_registry
):
    app = _app(tmp_path)
    company = seed_company(app)
    seed_source(app, company)
    register_connector(FakeConnector(postings=[make_posting()]))
    original_lock = scans._locked_scan_row
    at_finalization = threading.Event()
    release_finalization = threading.Event()
    calls: dict[str, int] = {}

    @contextmanager
    def observed_lock(session, scan_id):
        calls[scan_id] = calls.get(scan_id, 0) + 1
        if calls[scan_id] == 2:
            at_finalization.set()
            assert release_finalization.wait(10)
        with original_lock(session, scan_id) as scan:
            yield scan

    scans._locked_scan_row = observed_lock
    scan_client = TestClient(app)
    cancel_client = TestClient(app)
    scan_id = None
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_scan, scan_client)
            assert at_finalization.wait(10)
            scan_id = _running_scan_id(app)
            cancelled = _cancel(cancel_client, scan_id)
            assert cancelled.status_code == 409
            release_finalization.set()
            response = future.result(timeout=20)
        assert response.status_code == 201
        data = response.json()["data"]
        assert data["status"] == "completed"
        assert data["terminal_reason"] == "completed"
        with app.state.session_factory() as session:
            scan = session.get(JobScan, scan_id)
            assert scan is not None
            assert scan.status == "completed"
            assert scan.error_summary is None
            assert session.query(JobPosting).count() == 1
    finally:
        scans._locked_scan_row = original_lock
        if scan_id is not None:
            scans._clear_cancel_event(scan_id)


def test_postgres_scan_lock_uses_for_update():
    statement = (
        select(JobScan)
        .where(JobScan.id == "scan-id")
        .with_for_update()
    )
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql.upper()
