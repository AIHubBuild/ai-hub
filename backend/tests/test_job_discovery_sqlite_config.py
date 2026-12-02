"""Regression tests for the opt-in SQLite transaction mode."""

from __future__ import annotations

from datetime import datetime, timezone

from app.core.config import Settings
from app.db.session import create_engine_from_settings
from app.domains.job_discovery.ingestion import ingest_postings
from app.models.job_discovery import CompanyCareerSource, JobPosting

from tests.job_discovery_helpers import (
    build_app,
    make_posting,
    seed_company,
    seed_source,
)


def _raw_isolation_level(engine):
    raw = engine.raw_connection()
    try:
        return raw.isolation_level
    finally:
        raw.close()


def _journal_mode(engine):
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        cursor.execute("PRAGMA journal_mode")
        mode = cursor.fetchone()[0]
        cursor.close()
        return str(mode).lower()
    finally:
        raw.close()


def test_default_sqlite_engine_preserves_existing_behaviour(tmp_path):
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'default.db'}",
    )
    assert settings.sqlite_explicit_transactions is False
    engine = create_engine_from_settings(settings)
    try:
        assert _raw_isolation_level(engine) is not None
        assert _journal_mode(engine) != "wal"
    finally:
        engine.dispose()


def test_job_discovery_tests_opt_into_explicit_sqlite_transactions(
    tmp_path,
):
    app = build_app(tmp_path)
    try:
        assert app.state.settings.sqlite_explicit_transactions is True
        assert _raw_isolation_level(app.state.engine) is None
        assert _journal_mode(app.state.engine) == "wal"
    finally:
        app.state.engine.dispose()


def test_explicit_sqlite_mode_rolls_back_nested_ingestion(tmp_path):
    app = build_app(tmp_path)
    company = seed_company(app)
    source = seed_source(app, company)
    try:
        with app.state.session_factory() as session:
            session.rollback()
            source_row = session.get(CompanyCareerSource, source.id)
            with session.begin_nested():
                ingest_postings(
                    session,
                    source=source_row,
                    postings=[make_posting()],
                    scan_started_at=datetime.now(timezone.utc),
                    max_description_chars=20000,
                )
            session.rollback()
        with app.state.session_factory() as session:
            assert session.query(JobPosting).count() == 0
    finally:
        app.state.engine.dispose()


def test_support_domain_keeps_default_sqlite_behaviour(tmp_path):
    from tests.test_support_l1_behavior import build_client

    client, _provider = build_client(tmp_path, [])
    try:
        assert client.app.state.settings.sqlite_explicit_transactions is False
        assert _raw_isolation_level(client.app.state.engine) is not None
    finally:
        client.close()


def test_postgresql_configuration_ignores_sqlite_flag():
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://user:pass@localhost:5432/db",
        sqlite_explicit_transactions=True,
    )
    engine = create_engine_from_settings(settings)
    try:
        assert engine.dialect.name == "postgresql"
    finally:
        engine.dispose()
