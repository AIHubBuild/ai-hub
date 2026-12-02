"""Ingestion, dedupe, and stale-handling tests."""

from datetime import datetime, timedelta, timezone

from app.domains.job_discovery.ingestion import (
    ingest_postings,
    mark_missing_postings_stale,
)
from app.models.job_discovery import JobPosting

from tests.job_discovery_helpers import (
    app,
    make_posting,
    seed_company,
    seed_source,
)


def _ingest(app, company, source, postings, *, started, max_chars=1000):
    with app.state.session_factory() as session:
        stats = ingest_postings(
            session,
            source=source,
            postings=postings,
            scan_started_at=started,
            max_description_chars=max_chars,
        )
        session.commit()
        return stats


def test_ingestion_creates_updates_and_is_idempotent(app):
    company = seed_company(app)
    source = seed_source(app, company)
    started = datetime.now(timezone.utc)

    first = _ingest(app, company, source, [make_posting()], started=started)
    assert first.seen == 1
    assert first.created == 1
    assert first.updated == 0
    assert first.unchanged == 0

    with app.state.session_factory() as session:
        rows = session.query(JobPosting).all()
        assert len(rows) == 1
        assert rows[0].title == "IT Support Engineer"
        assert rows[0].provider == "greenhouse"
        assert rows[0].status == "active"

    second = _ingest(
        app,
        company,
        source,
        [make_posting()],
        started=started + timedelta(seconds=10),
    )
    assert second.created == 0
    assert second.updated == 0
    assert second.unchanged == 1

    third = _ingest(
        app,
        company,
        source,
        [make_posting(title="Senior IT Support Engineer")],
        started=started + timedelta(seconds=20),
    )
    assert third.updated == 1

    with app.state.session_factory() as session:
        row = session.query(JobPosting).one()
        assert row.title == "Senior IT Support Engineer"


def test_invalid_postings_are_skipped_without_aborting_batch(app):
    company = seed_company(app)
    source = seed_source(app, company)
    started = datetime.now(timezone.utc)
    bad = make_posting(external_posting_id="", title="")
    good = make_posting(external_posting_id="good-1")

    stats = _ingest(app, company, source, [bad, good], started=started)

    assert stats.seen == 2
    assert stats.created == 1
    assert stats.skipped_invalid == 1
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 1


def test_description_is_capped_and_flagged(app):
    company = seed_company(app)
    source = seed_source(app, company)
    started = datetime.now(timezone.utc)

    stats = _ingest(
        app,
        company,
        source,
        [make_posting(description="x" * 5000)],
        started=started,
        max_chars=50,
    )
    assert stats.created == 1

    with app.state.session_factory() as session:
        row = session.query(JobPosting).one()
        assert len(row.description) <= 50
        assert row.description_truncated is True


def test_cross_source_duplicate_fingerprint_is_counted_not_merged(app):
    company = seed_company(app)
    source_a = seed_source(app, company, identifier="board-a")
    source_b = seed_source(app, company, identifier="board-b")
    started = datetime.now(timezone.utc)

    first = _ingest(
        app, company, source_a, [make_posting()], started=started
    )
    second = _ingest(
        app, company, source_b, [make_posting()], started=started
    )

    assert first.created == 1
    assert second.created == 1
    assert second.duplicates_detected == 1
    with app.state.session_factory() as session:
        assert session.query(JobPosting).count() == 2


def test_stale_marking_reactivates_on_next_scan(app):
    company = seed_company(app)
    source = seed_source(app, company)
    started = datetime.now(timezone.utc)
    _ingest(app, company, source, [make_posting()], started=started)

    with app.state.session_factory() as session:
        stale_count = mark_missing_postings_stale(
            session,
            source_id=source.id,
            scan_started_at=started + timedelta(seconds=5),
        )
        session.commit()
        assert stale_count == 1
        assert session.query(JobPosting).one().status == "stale"

    _ingest(
        app,
        company,
        source,
        [make_posting()],
        started=started + timedelta(seconds=10),
    )
    with app.state.session_factory() as session:
        assert session.query(JobPosting).one().status == "active"


def test_refresh_does_not_clear_original_publication_date(app):
    from datetime import datetime, timezone

    company = seed_company(app)
    source = seed_source(app, company)
    posted = datetime(2026, 1, 2, tzinfo=timezone.utc)
    started = datetime.now(timezone.utc)

    _ingest(
        app,
        company,
        source,
        [make_posting(external_posting_id="dated", posted_at=posted)],
        started=started,
    )
    _ingest(
        app,
        company,
        source,
        [
            make_posting(
                external_posting_id="dated",
                title="Updated title",
                posted_at=None,
            )
        ],
        started=started + timedelta(seconds=10),
    )

    with app.state.session_factory() as session:
        row = session.query(JobPosting).filter(JobPosting.external_posting_id == "dated").one()
        assert row.title == "Updated title"
        assert row.posted_at is not None
        assert row.posted_at.replace(tzinfo=timezone.utc) == posted
