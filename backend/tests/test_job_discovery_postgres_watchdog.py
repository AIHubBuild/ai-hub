"""PostgreSQL runtime checks for deadline termination and row locking.

These tests require a disposable PostgreSQL database supplied through
``JOB_DISCOVERY_PG_TEST_URL`` and are skipped in the normal SQLite suite.
They must never point at a shared, staging, or production database.
"""

import os
from pathlib import Path
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from alembic import command
from alembic.config import Config
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.domains.job_discovery import scans
from app.domains.job_discovery.connectors import (
    ConnectorError,
    clear_connectors,
    register_connector,
)
from app.domains.job_discovery.transaction_guards import (
    DEADLINE_CONTEXT_MISSING_TOKEN,
    EXPECTED_TRIGGERS,
    DeadlineGuardUnavailableError,
    verify_deadline_guards,
)
from app.main import create_app
from app.models import Base
from app.models.admin import AdminUser
from app.models.job_discovery import (
    CompanyCareerSource,
    JobPosting,
    JobScan,
    JobScanSource,
)
from tests.job_discovery_helpers import (
    ADMIN_ID,
    TEST_SECRET,
    FakeConnector,
    auth_headers,
    make_posting,
    seed_company,
    seed_source,
)

PG_URL = os.getenv("JOB_DISCOVERY_PG_TEST_URL")

pytestmark = pytest.mark.skipif(
    not PG_URL,
    reason="JOB_DISCOVERY_PG_TEST_URL is not configured",
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _alembic_config():
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option(
        "script_location", str(BACKEND_DIR / "alembic")
    )
    config.set_main_option("sqlalchemy.url", PG_URL.replace("%", "%%"))
    return config


def _reset_schema(app):
    with app.state.engine.begin() as connection:
        connection.exec_driver_sql(
            "DROP TABLE IF EXISTS alembic_version CASCADE"
        )
    Base.metadata.drop_all(app.state.engine)


def _upgrade_to_head(app):
    command.upgrade(_alembic_config(), "head")


def _restore_guards(app):
    command.downgrade(_alembic_config(), "0013")
    command.upgrade(_alembic_config(), "head")


def _drop_all_guards(app):
    command.downgrade(_alembic_config(), "0012")


def _assert_guard_verification_fails(app):
    with pytest.raises(DeadlineGuardUnavailableError):
        with app.state.engine.connect() as connection:
            verify_deadline_guards(connection)


@pytest.fixture
def pg_app():
    assert PG_URL is not None
    clear_connectors()
    app = create_app(
        Settings(
            _env_file=None,
            database_url=PG_URL,
            supabase_jwt_secret=TEST_SECRET,
            environment="test",
            job_discovery_manual_scan_cooldown_seconds=0,
            job_discovery_scan_budget_seconds=1.0,
        )
    )
    try:
        _reset_schema(app)
        _upgrade_to_head(app)
        with app.state.session_factory() as session:
            session.add(AdminUser(user_id=ADMIN_ID))
            session.commit()
        yield app
    finally:
        try:
            command.downgrade(_alembic_config(), "base")
        except Exception:
            _reset_schema(app)
        app.state.engine.dispose()
        clear_connectors()


def _seed_scan_for_direct_writes(app):
    company = seed_company(app)
    source = seed_source(app, company)
    with app.state.session_factory() as session:
        scan = JobScan(
            initiated_by_user_id=ADMIN_ID,
            status="running",
            scope_company_id=company.id,
            scope_career_source_id=source.id,
        )
        session.add(scan)
        session.commit()
        scan_id = scan.id
    return company, source, scan_id


def test_postgres_alembic_migration_and_downgrade(pg_app):
    with pg_app.state.engine.connect() as connection:
        verify_deadline_guards(connection)
        trigger_count = connection.execute(
            text(
                "SELECT count(*) FROM pg_trigger "
                "WHERE tgname LIKE 'jd_deadline_guard_%'"
            )
        ).scalar_one()
        version = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
    assert trigger_count == len(EXPECTED_TRIGGERS)
    assert version == "0014"

    command.downgrade(_alembic_config(), "0013")
    _assert_guard_verification_fails(pg_app)
    company = seed_company(pg_app)
    seed_source(pg_app, company)
    response = TestClient(pg_app).post(
        "/api/v1/job-discovery/scans",
        headers=auth_headers(),
        json={},
    )
    assert response.status_code == 503
    with pg_app.state.session_factory() as session:
        assert session.query(JobScan).count() == 0

    _upgrade_to_head(pg_app)
    with pg_app.state.engine.connect() as connection:
        verify_deadline_guards(connection)


def test_postgres_guard_verification_rejects_missing_function(pg_app):
    with pg_app.state.engine.begin() as connection:
        connection.exec_driver_sql(
            "DROP FUNCTION job_discovery_enforce_source_deadline() CASCADE"
        )
    try:
        _assert_guard_verification_fails(pg_app)
    finally:
        _restore_guards(pg_app)


@pytest.mark.parametrize(
    ("table", "trigger"),
    [
        (table, trigger)
        for trigger, (table, _function) in EXPECTED_TRIGGERS.items()
    ],
)
def test_postgres_guard_verification_rejects_missing_trigger(
    pg_app, table, trigger
):
    with pg_app.state.engine.begin() as connection:
        connection.exec_driver_sql(
            f"DROP TRIGGER {trigger} ON {table}"
        )
    try:
        _assert_guard_verification_fails(pg_app)
    finally:
        _restore_guards(pg_app)


def test_postgres_guard_verification_rejects_disabled_trigger(pg_app):
    with pg_app.state.engine.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE job_postings DISABLE TRIGGER "
            "jd_deadline_guard_job_postings"
        )
    try:
        _assert_guard_verification_fails(pg_app)
    finally:
        _restore_guards(pg_app)


def test_postgres_guard_verification_rejects_wrong_trigger_table(pg_app):
    with pg_app.state.engine.begin() as connection:
        connection.exec_driver_sql(
            "DROP TRIGGER jd_deadline_guard_job_postings "
            "ON job_postings"
        )
        connection.exec_driver_sql(
            "CREATE CONSTRAINT TRIGGER jd_deadline_guard_job_postings "
            "AFTER UPDATE ON companies "
            "DEFERRABLE INITIALLY DEFERRED "
            "FOR EACH ROW EXECUTE FUNCTION "
            "job_discovery_enforce_source_deadline()"
        )
    try:
        _assert_guard_verification_fails(pg_app)
    finally:
        with pg_app.state.engine.begin() as connection:
            connection.exec_driver_sql(
                "DROP TRIGGER IF EXISTS jd_deadline_guard_job_postings "
                "ON companies"
            )
        _restore_guards(pg_app)


def test_postgres_guard_verification_rejects_wrong_events(pg_app):
    with pg_app.state.engine.begin() as connection:
        connection.exec_driver_sql(
            "DROP TRIGGER jd_deadline_guard_job_postings "
            "ON job_postings"
        )
        connection.exec_driver_sql(
            "CREATE CONSTRAINT TRIGGER jd_deadline_guard_job_postings "
            "AFTER DELETE ON job_postings "
            "DEFERRABLE INITIALLY DEFERRED "
            "FOR EACH ROW EXECUTE FUNCTION "
            "job_discovery_enforce_source_deadline()"
        )
    try:
        _assert_guard_verification_fails(pg_app)
    finally:
        with pg_app.state.engine.begin() as connection:
            connection.exec_driver_sql(
                "DROP TRIGGER IF EXISTS jd_deadline_guard_job_postings "
                "ON job_postings"
            )
        _restore_guards(pg_app)


def test_postgres_missing_guards_block_scan_creation(pg_app):
    _drop_all_guards(pg_app)
    try:
        company = seed_company(pg_app)
        seed_source(pg_app, company)
        response = TestClient(pg_app).post(
            "/api/v1/job-discovery/scans",
            headers=auth_headers(),
            json={},
        )
        assert response.status_code == 503
        with pg_app.state.session_factory() as session:
            assert session.query(JobScan).count() == 0
    finally:
        _upgrade_to_head(pg_app)


def test_postgres_protected_orm_write_requires_context(pg_app):
    company, source, _scan_id = _seed_scan_for_direct_writes(pg_app)
    with pg_app.state.session_factory() as session:
        session.add(
            JobPosting(
                company_id=company.id,
                career_source_id=source.id,
                provider=source.provider,
                external_posting_id="unguarded-orm",
                title="Unguarded",
                description="unguarded",
                description_truncated=False,
                workplace_type="unknown",
                source_url="https://example.com/unguarded",
                content_hash="c" * 64,
                status="active",
            )
        )
        with pytest.raises(ProgrammingError) as exc:
            session.commit()
        assert DEADLINE_CONTEXT_MISSING_TOKEN in str(exc.value)
        session.rollback()
    with pg_app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 0


def test_postgres_protected_source_success_requires_context(pg_app):
    company, source, scan_id = _seed_scan_for_direct_writes(pg_app)
    with pg_app.state.session_factory() as session:
        session.add(
            JobScanSource(
                scan_id=scan_id,
                career_source_id=source.id,
                company_id=company.id,
                company_name=company.name,
                provider=source.provider,
                identifier=source.identifier,
                region=source.region,
                status="success",
            )
        )
        with pytest.raises(ProgrammingError) as exc:
            session.commit()
        assert DEADLINE_CONTEXT_MISSING_TOKEN in str(exc.value)
        session.rollback()
    with pg_app.state.session_factory() as session:
        assert session.query(JobScanSource).count() == 0


def test_postgres_protected_scan_counter_requires_context(pg_app):
    _company, _source, scan_id = _seed_scan_for_direct_writes(pg_app)
    with pg_app.state.session_factory() as session:
        with pytest.raises(ProgrammingError) as exc:
            session.execute(
                text(
                    "UPDATE job_scans SET sources_succeeded = 1 "
                    "WHERE id = :scan_id"
                ),
                {"scan_id": scan_id},
            )
            session.commit()
        assert DEADLINE_CONTEXT_MISSING_TOKEN in str(exc.value)
        session.rollback()
    with pg_app.state.session_factory() as session:
        scan = session.get(JobScan, scan_id)
        assert scan.sources_succeeded == 0


def test_postgres_constraint_timing_cannot_bypass_deadline(pg_app):
    company, source, _scan_id = _seed_scan_for_direct_writes(pg_app)
    try:
        with pg_app.state.session_factory() as session:
            session.execute(
                text(
                    "SELECT set_config("
                    "'job_discovery.source_deadline_at', "
                    "(clock_timestamp() + interval '0.5 seconds')::text, "
                    "true)"
                )
            )
            session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            session.add(
                JobPosting(
                    company_id=company.id,
                    career_source_id=source.id,
                    provider=source.provider,
                    external_posting_id="constraint-timing",
                    title="Constraint Timing",
                    description="probe",
                    description_truncated=False,
                    workplace_type="unknown",
                    source_url="https://example.com/constraint-timing",
                    content_hash="e" * 64,
                    status="active",
                )
            )
            session.flush()
            time.sleep(1.2)
            session.commit()
    except Exception:
        pass
    with pg_app.state.session_factory() as session:
        assert (
            session.query(JobPosting)
            .filter(JobPosting.external_posting_id == "constraint-timing")
            .count()
            == 0
        )


def test_postgres_watchdog_prevents_commit_after_deadline(
    pg_app, monkeypatch
):
    company = seed_company(pg_app)
    seed_source(pg_app, company)
    register_connector(FakeConnector(postings=[make_posting()]))

    original_create = scans._create_scan_source
    original_commit = Session.commit
    state = {"armed": False, "slept": False}

    def create_source_wrapper(*args, **kwargs):
        result = original_create(*args, **kwargs)
        if kwargs.get("status") == "success":
            state["armed"] = True
        return result

    def commit_wrapper(session):
        if state["armed"] and not state["slept"]:
            state["slept"] = True
            time.sleep(1.5)
        return original_commit(session)

    monkeypatch.setattr(scans, "_create_scan_source", create_source_wrapper)
    monkeypatch.setattr(Session, "commit", commit_wrapper)

    response = TestClient(pg_app).post(
        "/api/v1/job-discovery/scans", headers=auth_headers(), json={}
    )

    assert state["armed"] is True
    assert state["slept"] is True
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["terminal_reason"] == "timed_out"
    with pg_app.state.session_factory() as session:
        scan = session.query(JobScan).one()
        assert scan.status == "failed"
        assert scan.error_summary == "Scan timed out."
        assert session.query(JobPosting).count() == 0
        source = session.query(JobScanSource).one()
        assert source.status == "failed"
        assert source.error_code == "scan_budget_exhausted"
        assert source.postings_created == 0
    assert not [
        thread
        for thread in threading.enumerate()
        if thread.name.startswith("jd-deadline")
    ]


class _DelayedEngine:
    def __init__(self, engine, delay):
        self._engine = engine
        self._delay = delay

    def connect(self):
        time.sleep(self._delay)
        return self._engine.connect()


class _FailedEngine:
    def connect(self):
        raise RuntimeError("watchdog connection unavailable")


class _ScalarResult:
    def scalar(self):
        return False


class _NoTerminateConnection:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, *args, **kwargs):
        return _ScalarResult()

    def commit(self):
        return None


class _NoTerminateEngine:
    def connect(self):
        return _NoTerminateConnection()


def _running_scan_id(app):
    with app.state.session_factory() as session:
        return (
            session.query(JobScan)
            .filter(JobScan.status == "running")
            .one()
            .id
        )


def _wait_running_scan_id(app, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with app.state.session_factory() as session:
            row = (
                session.query(JobScan.id)
                .filter(JobScan.status == "running")
                .order_by(JobScan.created_at.desc())
                .first()
            )
            if row is not None:
                return row.id
        time.sleep(0.01)
    raise AssertionError("scan did not reach running state")


def _arm_commit_delay(monkeypatch, delay, *, sleep_event=None):
    original_create = scans._create_scan_source
    original_commit = Session.commit
    state = {"armed": False, "slept": False}

    def create_wrapper(*args, **kwargs):
        row = original_create(*args, **kwargs)
        if kwargs.get("status") == "success":
            state["armed"] = True
        return row

    def commit_wrapper(session):
        if state["armed"] and not state["slept"]:
            state["slept"] = True
            if sleep_event is not None:
                sleep_event.set()
            time.sleep(delay)
        return original_commit(session)

    monkeypatch.setattr(scans, "_create_scan_source", create_wrapper)
    monkeypatch.setattr(Session, "commit", commit_wrapper)
    return state


def test_postgres_guard_rejects_delayed_watchdog_query(
    pg_app, monkeypatch
):
    company = seed_company(pg_app)
    seed_source(pg_app, company)
    register_connector(FakeConnector(postings=[make_posting()]))
    real_engine = create_engine(PG_URL, poolclass=NullPool)
    try:
        monkeypatch.setattr(
            scans,
            "_watchdog_engine",
            lambda bind: _DelayedEngine(real_engine, 0.8),
        )
        state = _arm_commit_delay(monkeypatch, 1.5)
        response = TestClient(pg_app).post(
            "/api/v1/job-discovery/scans", headers=auth_headers(), json={}
        )
    finally:
        real_engine.dispose()
    assert state["armed"] is True
    data = response.json()["data"]
    assert data["terminal_reason"] == "timed_out"
    with pg_app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 0
        source = session.query(JobScanSource).one()
        assert source.status == "failed"
        assert source.error_code == "scan_budget_exhausted"


def test_postgres_guard_rejects_watchdog_connection_failure(
    pg_app, monkeypatch
):
    company = seed_company(pg_app)
    seed_source(pg_app, company)
    register_connector(FakeConnector(postings=[make_posting()]))
    monkeypatch.setattr(
        scans, "_watchdog_engine", lambda bind: _FailedEngine()
    )
    state = _arm_commit_delay(monkeypatch, 1.5)
    response = TestClient(pg_app).post(
        "/api/v1/job-discovery/scans", headers=auth_headers(), json={}
    )
    assert state["armed"] is True
    data = response.json()["data"]
    assert data["terminal_reason"] == "timed_out"
    with pg_app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 0
        assert session.query(JobScanSource).one().status == "failed"


def test_postgres_guard_rejects_watchdog_termination_failure(
    pg_app, monkeypatch
):
    company = seed_company(pg_app)
    seed_source(pg_app, company)
    register_connector(FakeConnector(postings=[make_posting()]))
    monkeypatch.setattr(
        scans, "_watchdog_engine", lambda bind: _NoTerminateEngine()
    )
    state = _arm_commit_delay(monkeypatch, 1.5)
    response = TestClient(pg_app).post(
        "/api/v1/job-discovery/scans", headers=auth_headers(), json={}
    )
    assert state["armed"] is True
    data = response.json()["data"]
    assert data["terminal_reason"] == "timed_out"
    with pg_app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 0
        assert session.query(JobScanSource).one().status == "failed"


def test_postgres_cancellation_during_commit_persistence_wins(
    pg_app, monkeypatch
):
    company = seed_company(pg_app)
    seed_source(pg_app, company)
    register_connector(FakeConnector(postings=[make_posting()]))
    in_commit = threading.Event()
    _arm_commit_delay(monkeypatch, 0.4, sleep_event=in_commit)
    scan_client = TestClient(pg_app)
    cancel_client = TestClient(pg_app)
    scan_id = None
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                lambda: scan_client.post(
                    "/api/v1/job-discovery/scans",
                    headers=auth_headers(),
                    json={},
                )
            )
            assert in_commit.wait(10)
            scan_id = _running_scan_id(pg_app)
            cancelled = cancel_client.post(
                f"/api/v1/job-discovery/scans/{scan_id}/cancel",
                headers=auth_headers(),
            )
            response = future.result(timeout=20)
        assert cancelled.status_code == 409
        data = response.json()["data"]
        assert data["status"] == "completed"
        assert data["terminal_reason"] == "completed"
        with pg_app.state.session_factory() as session:
            assert session.query(JobPosting).count() == 1
            assert session.query(JobScanSource).one().status == "success"
    finally:
        if scan_id is not None:
            scans._clear_cancel_event(scan_id)


def test_postgres_cancellation_before_persistence_wins(pg_app):
    company = seed_company(pg_app)
    seed_source(pg_app, company)
    register_connector(
        FakeConnector(
            postings=[make_posting()], delay_seconds=0.5
        )
    )
    scan_client = TestClient(pg_app)
    cancel_client = TestClient(pg_app)
    scan_id = None
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                lambda: scan_client.post(
                    "/api/v1/job-discovery/scans",
                    headers=auth_headers(),
                    json={},
                )
            )
            scan_id = _wait_running_scan_id(pg_app)
            cancelled = cancel_client.post(
                f"/api/v1/job-discovery/scans/{scan_id}/cancel",
                headers=auth_headers(),
            )
            response = future.result(timeout=20)
        assert cancelled.status_code == 200
        data = response.json()["data"]
        assert data["terminal_reason"] == "cancelled"
        with pg_app.state.session_factory() as session:
            assert session.query(JobPosting).count() == 0
            assert session.query(JobScanSource).one().status == "skipped"
    finally:
        if scan_id is not None:
            scans._clear_cancel_event(scan_id)


def test_postgres_failure_handler_after_cancel_is_skipped(pg_app, monkeypatch):
    company = seed_company(pg_app)
    seed_source(pg_app, company)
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

    monkeypatch.setattr(
        scans, "_persist_source_outcome", blocking_persist
    )
    scan_client = TestClient(pg_app)
    cancel_client = TestClient(pg_app)
    scan_id = None
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                lambda: scan_client.post(
                    "/api/v1/job-discovery/scans",
                    headers=auth_headers(),
                    json={},
                )
            )
            assert at_handler.wait(10)
            scan_id = _running_scan_id(pg_app)
            cancelled = cancel_client.post(
                f"/api/v1/job-discovery/scans/{scan_id}/cancel",
                headers=auth_headers(),
            )
            assert cancelled.status_code == 200
            release.set()
            response = future.result(timeout=20)
        data = response.json()["data"]
        assert data["terminal_reason"] == "cancelled"
        assert data["sources"][0]["status"] == "skipped"
        assert data["sources"][0]["error_code"] == "scan_cancelled"
        with pg_app.state.session_factory() as session:
            assert session.query(JobPosting).count() == 0
            assert session.query(JobScanSource).count() == 1
    finally:
        release.set()
        if scan_id is not None:
            scans._clear_cancel_event(scan_id)


def test_postgres_concurrent_scans_have_independent_watchdogs(
    pg_app, monkeypatch
):
    slow_company = seed_company(
        pg_app, name="Slow Co", website="https://slow.example"
    )
    slow_source = seed_source(
        pg_app, slow_company, identifier="slow-board"
    )
    fast_company = seed_company(
        pg_app, name="Fast Co", website="https://fast.example"
    )
    fast_source = seed_source(
        pg_app, fast_company, identifier="fast-board"
    )
    register_connector(FakeConnector(postings=[make_posting()]))
    original_create = scans._create_scan_source
    original_commit = Session.commit
    slow_sessions = set()
    slept = set()

    def create_wrapper(session, **kwargs):
        row = original_create(session, **kwargs)
        if (
            kwargs.get("status") == "success"
            and kwargs.get("source").identifier == "slow-board"
        ):
            slow_sessions.add(id(session))
        return row

    def commit_wrapper(session):
        if id(session) in slow_sessions and id(session) not in slept:
            slept.add(id(session))
            time.sleep(1.5)
        return original_commit(session)

    monkeypatch.setattr(scans, "_create_scan_source", create_wrapper)
    monkeypatch.setattr(Session, "commit", commit_wrapper)
    client = TestClient(pg_app)

    def run(source_id):
        return client.post(
            "/api/v1/job-discovery/scans",
            headers=auth_headers(),
            json={"career_source_id": str(source_id)},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        slow_future = pool.submit(run, slow_source.id)
        fast_future = pool.submit(run, fast_source.id)
        slow_response = slow_future.result(timeout=20)
        fast_response = fast_future.result(timeout=20)
    slow_data = slow_response.json()["data"]
    fast_data = fast_response.json()["data"]
    assert slow_data["terminal_reason"] == "timed_out"
    assert fast_data["status"] == "completed"
    with pg_app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 1
        slow_row = (
            session.query(JobScanSource)
            .filter(JobScanSource.identifier == "slow-board")
            .one()
        )
        fast_row = (
            session.query(JobScanSource)
            .filter(JobScanSource.identifier == "fast-board")
            .one()
        )
        assert slow_row.status == "failed"
        assert fast_row.status == "success"


def test_postgres_watchdog_cleanup_after_success(pg_app):
    company = seed_company(pg_app)
    seed_source(pg_app, company)
    register_connector(FakeConnector(postings=[make_posting()]))
    response = TestClient(pg_app).post(
        "/api/v1/job-discovery/scans", headers=auth_headers(), json={}
    )
    assert response.json()["data"]["status"] == "completed"
    assert not [
        thread
        for thread in threading.enumerate()
        if thread.name.startswith("jd-deadline")
    ]


def test_postgres_admin_stale_marking_has_context(pg_app):
    company = seed_company(pg_app)
    source = seed_source(pg_app, company)
    register_connector(FakeConnector(postings=[make_posting()]))
    scan_response = TestClient(pg_app).post(
        "/api/v1/job-discovery/scans",
        headers=auth_headers(),
        json={},
    )
    assert scan_response.json()["data"]["status"] == "completed"
    disabled = TestClient(pg_app).post(
        f"/api/v1/job-discovery/sources/{source.id}/disable",
        headers=auth_headers(ADMIN_ID),
        json={"reason": "Source retired for review."},
    )
    assert disabled.status_code == 200
    with pg_app.state.session_factory() as session:
        posting = session.query(JobPosting).one()
        assert posting.status == "stale"
        assert session.get(CompanyCareerSource, source.id).status == "disabled"


def test_postgres_locked_row_rejects_concurrent_writer(pg_app):
    company = seed_company(pg_app)
    source = seed_source(pg_app, company)
    with pg_app.state.session_factory() as session:
        scan = JobScan(
            initiated_by_user_id=ADMIN_ID,
            status="running",
            scope_company_id=company.id,
            scope_career_source_id=source.id,
        )
        session.add(scan)
        session.commit()
        scan_id = scan.id

    contender_engine = create_engine(
        PG_URL,
        connect_args={"options": "-c statement_timeout=200"},
    )
    try:
        with pg_app.state.session_factory() as holder:
            with scans._locked_scan_row(holder, scan_id):
                with Session(contender_engine) as contender:
                    with pytest.raises(OperationalError):
                        with scans._locked_scan_row(contender, scan_id):
                            pass
    finally:
        contender_engine.dispose()
