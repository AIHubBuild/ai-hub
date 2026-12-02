"""Manual, bounded job discovery scan orchestration."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import logging
import math
import threading

from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.core.security import AuthUser
from app.domains.job_discovery.budget import ExecutionBudgetAuthority
from app.domains.job_discovery.connectors import (
    CareerSourceRef,
    ConnectorError,
    get_connector,
)
from app.domains.job_discovery.http_errors import redact_error_message
from app.domains.job_discovery.http_runtime import (
    ProviderRuntimePolicy,
    get_provider_runtime,
)
from app.domains.job_discovery.http_safety import (
    Deadline,
    FetchPolicyAuthority,
    UnsafeUrlError,
    build_safe_http_client,
)
from app.domains.job_discovery.ingestion import (
    IngestionStats,
    ingest_postings,
    mark_missing_postings_stale,
)
from app.domains.job_discovery.ingestion_limits import (
    IngestionLimits,
    InvalidIngestionResultError,
    guard_connector_postings,
)
from app.domains.job_discovery.transaction_guards import (
    DEADLINE_ERROR_TOKEN,
    DEADLINE_SETTING,
    DeadlineGuardUnavailableError,
    verify_deadline_guards,
)
from app.models.job_discovery import (
    Company,
    CompanyCareerSource,
    JobScan,
    JobScanSource,
)

logger = logging.getLogger(__name__)


class NoApprovedSourcesError(ValueError):
    """No approved, active source matched the requested scope."""


class ScanLimitError(ValueError):
    """The requested scope exceeds the configured source cap."""


class ConnectorsUnavailableError(RuntimeError):
    """No selected source has a registered connector."""


class SourceBudgetExhaustedError(RuntimeError):
    """The per-source time budget is exhausted."""


class ScanCooldownError(RuntimeError):
    """The user's previous manual scan is still inside the cooldown."""

    def __init__(self, retry_after_seconds: int):
        super().__init__("A manual scan is already in progress or too recent.")
        self.retry_after_seconds = retry_after_seconds


class ScanCancelledError(RuntimeError):
    """The scan was cancelled by its owner."""


class ScanTimedOutError(RuntimeError):
    """The scan-wide time budget was exhausted."""


class ScanNotFoundError(KeyError):
    """No owned scan exists under the requested id."""


class ScanTerminalError(RuntimeError):
    """The scan is already in a terminal state."""


class ScanPersistenceCommittedError(ScanTerminalError):
    """Committed results make cancellation unsafe or misleading."""


_CANCEL_EVENTS: dict[str, threading.Event] = {}
_CANCEL_LOCK = threading.Lock()
_SCAN_STATE_LOCKS: dict[str, threading.RLock] = {}
_SCAN_STATE_LOCKS_LOCK = threading.Lock()
_SQLITE_WRITE_LOCK = threading.RLock()


def _scan_state_lock(scan_id: str) -> threading.RLock:
    with _SCAN_STATE_LOCKS_LOCK:
        return _SCAN_STATE_LOCKS.setdefault(scan_id, threading.RLock())


@contextmanager
def _serialized_scan_write(session: Session):
    """Serialize scan writes for SQLite, which has no PostgreSQL row locks."""
    bind = session.get_bind()
    dialect = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect == "sqlite":
        with _SQLITE_WRITE_LOCK:
            yield
    else:
        yield


def _safe_rollback(session: Session) -> None:
    try:
        session.rollback()
    except Exception:
        pass


def _is_postgresql(session: Session) -> bool:
    bind = session.get_bind()
    return getattr(getattr(bind, "dialect", None), "name", "") == (
        "postgresql"
    )


def _scan_has_persisted_results(scan: JobScan | None) -> bool:
    if scan is None:
        return False
    return bool(
        scan.sources_succeeded
        or scan.postings_created
        or scan.postings_updated
        or scan.postings_unchanged
    )


def _deadline_guard_rejected(exc: BaseException) -> bool:
    original = getattr(exc, "orig", exc)
    return DEADLINE_ERROR_TOKEN in str(original)


def _database_source_deadline(
    session: Session, deadline: Deadline
) -> datetime | None:
    """Anchor a source deadline to database time at source start."""
    if not _is_postgresql(session):
        return None
    verify_deadline_guards(session)
    remaining = max(0.0, deadline.remaining())
    return session.execute(
        text(
            "SELECT clock_timestamp() "
            "+ make_interval(secs => :remaining)"
        ),
        {"remaining": remaining},
    ).scalar_one()


def _install_source_deadline_guard(
    session: Session, database_deadline: datetime | None
) -> None:
    """Bind the database-clock deadline to the current transaction.

    This must run before the guarded writes. The deferred trigger validates
    the transaction-local deadline during COMMIT, after PostgreSQL has
    accepted every final row write.
    """
    if not _is_postgresql(session) or database_deadline is None:
        return
    verify_deadline_guards(session)
    session.execute(
        text("SELECT set_config(:name, :value, true)"),
        {
            "name": DEADLINE_SETTING,
            "value": database_deadline.isoformat(),
        },
    )


_WATCHDOG_ENGINES: dict[str, Engine] = {}
_WATCHDOG_ENGINE_LOCK = threading.Lock()


def _watchdog_engine(bind) -> Engine:
    url = bind.url.render_as_string(hide_password=False)
    with _WATCHDOG_ENGINE_LOCK:
        engine = _WATCHDOG_ENGINES.get(url)
        if engine is None:
            engine = create_engine(bind.url, poolclass=NullPool)
            _WATCHDOG_ENGINES[url] = engine
        return engine


class _DeadlineWatchdog:
    """Terminate a PostgreSQL source transaction at the scan/source deadline.

    SQLite has no equivalent transaction termination; its test mode remains
    cooperative and is documented separately. This watchdog is an early
    abort mechanism. The deferred PostgreSQL deadline guard remains the
    correctness boundary for commits.
    """

    def __init__(
        self,
        session: Session,
        *,
        scan_deadline: Deadline,
        source_deadline: Deadline,
    ):
        self._session = session
        self._scan_deadline = scan_deadline
        self._source_deadline = source_deadline
        self._stop = threading.Event()
        self._fired = threading.Event()
        self._thread: threading.Thread | None = None
        self._pid: int | None = None
        self._datname: str | None = None
        self._usename: str | None = None
        self._backend_start = None
        self._engine: Engine | None = None
        self.reason = "scan_timeout"

    @property
    def fired(self) -> bool:
        return self._fired.is_set()

    def start(self) -> None:
        bind = self._session.get_bind()
        if getattr(getattr(bind, "dialect", None), "name", "") != (
            "postgresql"
        ):
            return
        try:
            row = self._session.execute(
                text(
                    "SELECT pid, datname, usename, backend_start "
                    "FROM pg_stat_activity "
                    "WHERE pid = pg_backend_pid()"
                )
            ).mappings().one()
            self._pid = int(row["pid"])
            self._datname = row["datname"]
            self._usename = row["usename"]
            self._backend_start = row["backend_start"]
        except Exception:
            return
        self._engine = _watchdog_engine(bind)
        remaining = min(
            self._scan_deadline.remaining(),
            self._source_deadline.remaining(),
        )
        self._thread = threading.Thread(
            target=self._run,
            args=(max(0.0, remaining),),
            daemon=True,
            name=f"jd-deadline-{self._pid}",
        )
        self._thread.start()

    def _run(self, remaining: float) -> None:
        if self._stop.wait(remaining):
            return
        if self._stop.is_set():
            return
        if self._scan_deadline.expired():
            self.reason = "scan_timeout"
        elif self._source_deadline.expired():
            self.reason = "source_timeout"
        else:
            return
        assert self._engine is not None
        try:
            with self._engine.connect() as connection:
                terminated = connection.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) "
                        "FROM pg_stat_activity "
                        "WHERE pid = :pid "
                        "AND datname IS NOT DISTINCT FROM :datname "
                        "AND usename IS NOT DISTINCT FROM :usename "
                        "AND backend_start = :backend_start "
                        "AND xact_start IS NOT NULL"
                    ),
                    {
                        "pid": self._pid,
                        "datname": self._datname,
                        "usename": self._usename,
                        "backend_start": self._backend_start,
                    },
                ).scalar()
                connection.commit()
            if terminated:
                self._fired.set()
            else:
                logger.warning(
                    "job_discovery_deadline_watchdog_not_terminated pid=%s",
                    self._pid,
                )
        except Exception:
            logger.warning(
                "job_discovery_deadline_watchdog_failed pid=%s",
                self._pid,
            )

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            if self._thread.is_alive():
                logger.warning(
                    "job_discovery_deadline_watchdog_cleanup_timeout pid=%s",
                    self._pid,
                )


@contextmanager
def _deadline_watchdog(
    session: Session,
    *,
    scan_deadline: Deadline,
    source_deadline: Deadline,
):
    watchdog = _DeadlineWatchdog(
        session,
        scan_deadline=scan_deadline,
        source_deadline=source_deadline,
    )
    watchdog.start()
    try:
        yield watchdog
    except Exception as exc:
        reason = None
        if watchdog.fired:
            reason = watchdog.reason
        elif _deadline_guard_rejected(exc):
            if scan_deadline.expired():
                reason = "scan_timeout"
            elif source_deadline.expired():
                reason = "source_timeout"
            elif (
                source_deadline.remaining()
                < scan_deadline.remaining()
            ):
                reason = "source_timeout"
            else:
                reason = "scan_timeout"
        if reason == "source_timeout":
            raise SourceBudgetExhaustedError() from exc
        if reason is not None:
            raise ScanTimedOutError("scan_timeout") from exc
        raise
    finally:
        watchdog.stop()


@contextmanager
def _locked_scan_row(session: Session, scan_id: str):
    """Serialize scan-state work and lock the scan row where supported.

    Lock order is always process lock first, then the database row lock.
    PostgreSQL honours ``FOR UPDATE``; SQLite ignores it, so the process
    lock plus conditional updates provide same-process serialization in
    tests. The session is expired/rolled back before the authoritative read
    to avoid stale identity-map state.
    """
    lock = _scan_state_lock(scan_id)
    with lock, _serialized_scan_write(session):
        _safe_rollback(session)
        session.expire_all()
        scan = session.execute(
            select(JobScan)
            .where(JobScan.id == scan_id)
            .with_for_update()
        ).scalar_one_or_none()
        try:
            yield scan
        except Exception:
            _safe_rollback(session)
            raise


def _register_cancel_event(scan_id: str) -> threading.Event:
    with _CANCEL_LOCK:
        return _CANCEL_EVENTS.setdefault(scan_id, threading.Event())


def _signal_cancel(scan_id: str) -> None:
    with _CANCEL_LOCK:
        event = _CANCEL_EVENTS.get(scan_id)
        if event is not None:
            event.set()


def _cancel_requested(scan_id: str) -> bool:
    with _CANCEL_LOCK:
        event = _CANCEL_EVENTS.get(scan_id)
        return bool(event is not None and event.is_set())


def _clear_cancel_event(scan_id: str) -> None:
    with _CANCEL_LOCK:
        _CANCEL_EVENTS.pop(scan_id, None)


def _scan_is_terminal(session: Session, scan_id: str) -> bool:
    """Return True when the scan is cancelled, failed or otherwise final.

    The in-process event is checked first for prompt same-process
    cancellation. A column query then catches a terminal state written by
    another process/worker.
    """
    if _cancel_requested(scan_id):
        return True
    row = session.execute(
        select(JobScan.status).where(JobScan.id == scan_id)
    ).one_or_none()
    return row is None or row[0] != "running"


def _record_unprocessed_sources(
    session: Session,
    *,
    scan_id: str,
    source_ids: list[str],
    error_code: str,
    error_message: str,
) -> None:
    """Record skipped source rows for sources not yet processed."""
    now = datetime.now(timezone.utc)
    scan = session.get(JobScan, scan_id)
    if scan is None:
        return
    existing = {
        row.career_source_id
        for row in session.query(JobScanSource)
        .filter(JobScanSource.scan_id == scan_id)
        .all()
    }
    for source_id in source_ids:
        if source_id in existing:
            continue
        source = session.get(CompanyCareerSource, source_id)
        if source is None:
            continue
        company = session.get(Company, source.company_id)
        _create_scan_source(
            session,
            scan_id=scan_id,
            source=source,
            company_name=company.name if company is not None else None,
            started_at=now,
            status="skipped",
            http_status=None,
            stats=None,
            error_code=error_code,
            error_message=error_message,
        )
        scan.sources_failed += 1
        source.last_scanned_at = now
        source.last_scan_status = "skipped"
    session.flush()


def _make_interrupt_probe(
    session: Session,
    *,
    scan_id: str,
    source_deadline: Deadline,
    scan_deadline: Deadline,
):
    """Build a cooperative cancellation/deadline check for guard/ingest."""
    state = {"calls": 0}

    def check() -> None:
        state["calls"] += 1
        if _cancel_requested(scan_id):
            raise ScanCancelledError("cancelled")
        if scan_deadline.expired():
            raise ScanTimedOutError("scan_timeout")
        if source_deadline.expired():
            raise SourceBudgetExhaustedError()
        if state["calls"] % 50 == 0 and _scan_is_terminal(
            session, scan_id
        ):
            raise ScanCancelledError("cancelled")

    return check


def _ensure_source_persistable(
    *,
    scan_id: str,
    locked_scan: JobScan | None,
    source_deadline: Deadline,
    scan_deadline: Deadline,
) -> None:
    """Fail closed before any source result is committed."""
    if (
        locked_scan is None
        or _cancel_requested(scan_id)
        or locked_scan.status != "running"
    ):
        raise ScanCancelledError("cancelled")
    if scan_deadline.expired():
        raise ScanTimedOutError("scan_timeout")
    if source_deadline.expired():
        raise SourceBudgetExhaustedError()


def cancel_scan(
    session: Session, user: AuthUser, *, scan_id: str
) -> JobScan:
    """Cancel an owned, currently running scan."""
    with _locked_scan_row(session, scan_id) as scan:
        if scan is None or scan.initiated_by_user_id != user.id:
            raise ScanNotFoundError(scan_id)
        if scan.status != "running":
            raise ScanTerminalError(scan_id)
        if _scan_has_persisted_results(scan):
            raise ScanPersistenceCommittedError(scan_id)
        now = datetime.now(timezone.utc)
        scan.status = "failed"
        scan.error_summary = "Scan cancelled."
        scan.finished_at = now
        session.commit()
        _signal_cancel(scan_id)
        session.refresh(scan)
        return scan


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _safe_message(value: str | None, max_chars: int = 500) -> str | None:
    return redact_error_message(value, max_chars=max_chars)


def _ingestion_partial_message(batch, stats) -> str:
    return (
        "ingestion_partial "
        f"inspected={batch.inspected} accepted={batch.accepted} "
        f"rejected={batch.rejected} "
        f"duplicates={batch.duplicates_within_source} "
        f"truncated={batch.truncated} "
        f"ingestion_errors={stats.skipped_errors} "
        f"revalidation_rejected={stats.skipped_invalid - batch.rejected}"
    )


def _check_cooldown(
    session: Session, *, user_id: str, cooldown_seconds: int
) -> None:
    if cooldown_seconds <= 0:
        return
    latest = (
        session.query(JobScan)
        .filter(
            JobScan.initiated_by_user_id == user_id,
            JobScan.trigger == "manual",
        )
        .order_by(JobScan.started_at.desc())
        .first()
    )
    if latest is None:
        return
    now = datetime.now(timezone.utc)
    elapsed = (now - _as_utc(latest.started_at)).total_seconds()
    if elapsed < cooldown_seconds:
        raise ScanCooldownError(
            retry_after_seconds=max(1, math.ceil(cooldown_seconds - elapsed))
        )


def _select_sources(
    session: Session,
    *,
    company_id: str | None,
    career_source_id: str | None,
    max_sources: int,
) -> list[CompanyCareerSource]:
    query = (
        session.query(CompanyCareerSource)
        .join(Company, CompanyCareerSource.company_id == Company.id)
        .filter(
            Company.is_active.is_(True),
            CompanyCareerSource.status == "approved",
        )
    )
    if career_source_id:
        query = query.filter(CompanyCareerSource.id == career_source_id)
    if company_id:
        query = query.filter(CompanyCareerSource.company_id == company_id)
    sources = (
        query.order_by(CompanyCareerSource.id.asc())
        .limit(max_sources + 1)
        .all()
    )
    if len(sources) > max_sources:
        raise ScanLimitError(
            "Approved source count exceeds the per-scan limit."
        )
    if not sources:
        raise NoApprovedSourcesError(
            "No approved job sources are available for this scan."
        )
    return sources


def _create_scan_source(
    session: Session,
    *,
    scan_id: str,
    source: CompanyCareerSource,
    company_name: str | None,
    started_at: datetime,
    status: str,
    http_status: int | None,
    stats: IngestionStats | None,
    error_code: str | None,
    error_message: str | None,
) -> JobScanSource:
    row = JobScanSource(
        scan_id=scan_id,
        career_source_id=source.id,
        company_id=source.company_id,
        company_name=company_name,
        provider=source.provider,
        identifier=source.identifier,
        region=source.region,
        status=status,
        http_status=http_status,
        postings_fetched=stats.seen if stats else 0,
        postings_created=stats.created if stats else 0,
        postings_updated=stats.updated if stats else 0,
        postings_unchanged=stats.unchanged if stats else 0,
        duplicates_detected=stats.duplicates_detected if stats else 0,
        error_code=error_code,
        error_message=_safe_message(error_message),
        started_at=started_at,
        finished_at=datetime.now(timezone.utc),
    )
    session.add(row)
    return row


def _persist_source_outcome(
    session: Session,
    *,
    scan_id: str,
    source_id: str,
    company_name: str | None,
    started_at: datetime,
    status: str,
    http_status: int | None,
    stats: IngestionStats | None,
    error_code: str | None,
    error_message: str | None,
    source_last_status: str,
) -> bool:
    """Persist a failed/skipped source outcome under the scan lock.

    Returns False when the scan is already terminal or cancelled; in that
    case finalization records any remaining sources as skipped, avoiding a
    late handler write or a duplicate source row.
    """
    _safe_rollback(session)
    with _locked_scan_row(session, scan_id) as scan:
        if (
            scan is None
            or scan.status != "running"
            or _cancel_requested(scan_id)
        ):
            return False
        source = session.get(CompanyCareerSource, source_id)
        if source is None:
            return False
        existing = session.execute(
            select(JobScanSource.id).where(
                JobScanSource.scan_id == scan_id,
                JobScanSource.career_source_id == source_id,
            )
        ).first()
        if existing is not None:
            return False
        _create_scan_source(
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
        scan.sources_failed += 1
        source.last_scanned_at = started_at
        source.last_scan_status = source_last_status
        session.commit()
        return True


def _create_scan_with_sources(
    session: Session,
    user: AuthUser,
    *,
    company_id: str | None,
    career_source_id: str | None,
    settings: Settings,
):
    """Create the scan row and select sources under a serialized write."""
    if _is_postgresql(session):
        verify_deadline_guards(session)
    with _serialized_scan_write(session):
        _safe_rollback(session)
        now = datetime.now(timezone.utc)
        _check_cooldown(
            session,
            user_id=user.id,
            cooldown_seconds=(
                settings.job_discovery_manual_scan_cooldown_seconds
            ),
        )
        sources = _select_sources(
            session,
            company_id=company_id,
            career_source_id=career_source_id,
            max_sources=settings.job_discovery_max_sources_per_scan,
        )
        connectors = {
            source.id: get_connector(source.provider) for source in sources
        }
        if not any(connectors.values()):
            raise ConnectorsUnavailableError(
                "No job source connector is configured for the selected "
                "sources."
            )
        scan = JobScan(
            initiated_by_user_id=user.id,
            trigger="manual",
            status="running",
            scope_company_id=company_id,
            scope_career_source_id=career_source_id,
            started_at=now,
            sources_total=len(sources),
            created_at=now,
        )
        session.add(scan)
        session.flush()
        scan_id = scan.id
        session.commit()
    return sources, connectors, scan_id


def create_manual_scan(
    session: Session,
    user: AuthUser,
    *,
    company_id: str | None,
    career_source_id: str | None,
    settings: Settings,
) -> JobScan:
    sources, connectors, scan_id = _create_scan_with_sources(
        session,
        user,
        company_id=company_id,
        career_source_id=career_source_id,
        settings=settings,
    )
    authority = FetchPolicyAuthority()
    budget_authority = ExecutionBudgetAuthority()
    safe_client = build_safe_http_client(settings)
    ingestion_limits = IngestionLimits.from_settings(settings)
    scan_accepted = 0
    source_ids = [source.id for source in sources]
    _register_cancel_event(scan_id)
    scan_deadline = Deadline(settings.job_discovery_scan_budget_seconds)
    scan_cancelled = False
    scan_timed_out = False

    try:
        for index, source_id in enumerate(source_ids):
            current_scan = session.get(JobScan, scan_id)
            source = session.get(CompanyCareerSource, source_id)
            if current_scan is None or source is None:
                continue

            if _scan_is_terminal(session, scan_id):
                scan_cancelled = True
                break

            if scan_deadline.expired():
                scan_timed_out = True
                for remaining_id in source_ids[index:]:
                    remaining_scan = session.get(JobScan, scan_id)
                    remaining_source = session.get(
                        CompanyCareerSource, remaining_id
                    )
                    if remaining_scan is None or remaining_source is None:
                        continue
                    started = datetime.now(timezone.utc)
                    _create_scan_source(
                        session,
                        scan_id=scan_id,
                        source=remaining_source,
                        company_name=None,
                        started_at=started,
                        status="skipped",
                        http_status=None,
                        stats=None,
                        error_code="scan_budget_exhausted",
                        error_message="Scan time budget exhausted.",
                    )
                    remaining_scan.sources_failed += 1
                    remaining_source.last_scanned_at = started
                    remaining_source.last_scan_status = "skipped"
                session.commit()
                break
            company = session.get(Company, source.company_id)
            company_name = company.name if company is not None else None
            connector = connectors.get(source.id)
            source_started = datetime.now(timezone.utc)
            source_deadline = Deadline(
                min(
                    settings.job_discovery_source_budget_seconds,
                    scan_deadline.remaining(),
                )
            )
            if source_deadline.expires_at > scan_deadline.expires_at:
                source_deadline = Deadline.at(scan_deadline.expires_at)

            if connector is None:
                _create_scan_source(
                    session,
                    scan_id=scan_id,
                    source=source,
                    company_name=company_name,
                    started_at=source_started,
                    status="skipped",
                    http_status=None,
                    stats=None,
                    error_code="connector_unavailable",
                    error_message=(
                        "No connector is registered for this provider."
                    ),
                )
                current_scan.sources_failed += 1
                source.last_scanned_at = source_started
                source.last_scan_status = "skipped"
                session.commit()
                continue

            if _scan_is_terminal(session, scan_id):
                scan_cancelled = True
                break
            if scan_deadline.expired():
                scan_timed_out = True
                break
            if source_deadline.expired():
                _create_scan_source(
                    session,
                    scan_id=scan_id,
                    source=source,
                    company_name=company_name,
                    started_at=source_started,
                    status="skipped",
                    http_status=None,
                    stats=None,
                    error_code="source_budget_exhausted",
                    error_message="Source time budget exhausted.",
                )
                current_scan.sources_failed += 1
                source.last_scanned_at = source_started
                source.last_scan_status = "skipped"
                session.commit()
                continue

            try:
                source_guard_deadline = _database_source_deadline(
                    session, source_deadline
                )
                ref = CareerSourceRef(
                    source_id=source.id,
                    company_name=company_name or "",
                    provider=source.provider,
                    identifier=source.identifier,
                    region=source.region,
                    base_url=source.base_url,
                    config=source.config,
                )
                runtime = get_provider_runtime(
                    source.provider,
                    ProviderRuntimePolicy(
                        requests_per_second=(
                            settings.job_discovery_provider_requests_per_second
                        ),
                        burst=settings.job_discovery_provider_burst,
                        max_retries=settings.job_discovery_provider_max_retries,
                        backoff_base_seconds=(
                            settings.job_discovery_provider_backoff_base_seconds
                        ),
                        backoff_max_seconds=(
                            settings.job_discovery_provider_backoff_max_seconds
                        ),
                        circuit_failure_threshold=(
                            settings.job_discovery_provider_circuit_failure_threshold
                        ),
                        circuit_reset_seconds=(
                            settings.job_discovery_provider_circuit_reset_seconds
                        ),
                    ),
                )
                policy = authority.issue(
                    source_id=source.id,
                    provider=source.provider,
                    base_url=source.base_url,
                    max_encoded_response_bytes=(
                        settings.job_discovery_max_encoded_response_bytes
                    ),
                    max_decoded_response_bytes=(
                        settings.job_discovery_max_decoded_response_bytes
                    ),
                    max_redirects=settings.job_discovery_max_redirects,
                    runtime=runtime,
                )
                budget = budget_authority.issue(
                    scan_id=scan_id,
                    source_id=source.id,
                    scan_deadline=scan_deadline,
                    source_deadline=source_deadline,
                )
                budget_authority.validate(
                    budget, scan_id=scan_id, source_id=source.id
                )
                safe_client._bind_execution_budget(
                    budget, scan_id=scan_id, source_id=source.id
                )
                try:
                    result = connector.fetch_postings(
                        ref,
                        client=safe_client,
                        policy=policy,
                        budget=budget,
                        max_postings=(
                            settings.job_discovery_max_postings_per_source
                        ),
                    )
                finally:
                    safe_client._clear_execution_budget()
                if _scan_is_terminal(session, scan_id):
                    scan_cancelled = True
                    raise ScanCancelledError("cancelled")
                if scan_deadline.expired():
                    scan_timed_out = True
                    raise ScanTimedOutError("scan_timeout")
                if source_deadline.expired():
                    raise SourceBudgetExhaustedError()
                interrupt = _make_interrupt_probe(
                    session,
                    scan_id=scan_id,
                    source_deadline=source_deadline,
                    scan_deadline=scan_deadline,
                )
                remaining_scan = max(
                    0,
                    ingestion_limits.max_postings_per_scan - scan_accepted,
                )
                batch = guard_connector_postings(
                    result.postings,
                    source_id=source.id,
                    per_source_limit=(
                        ingestion_limits.max_postings_per_source
                    ),
                    scan_remaining=remaining_scan,
                    limits=ingestion_limits,
                    should_stop=interrupt,
                )
                with _locked_scan_row(session, scan_id) as locked_scan:
                    _ensure_source_persistable(
                        scan_id=scan_id,
                        locked_scan=locked_scan,
                        source_deadline=source_deadline,
                        scan_deadline=scan_deadline,
                    )
                    _install_source_deadline_guard(
                        session, source_guard_deadline
                    )
                    with _deadline_watchdog(
                        session,
                        scan_deadline=scan_deadline,
                        source_deadline=source_deadline,
                    ):
                        with session.begin_nested():
                            stats = ingest_postings(
                                session,
                                source=source,
                                postings=batch.postings,
                                scan_started_at=source_started,
                                max_description_chars=(
                                    ingestion_limits.max_description_chars
                                ),
                                should_stop=interrupt,
                            )
                            stats.seen = batch.inspected
                            stats.skipped_invalid += batch.rejected
                            stats.duplicates_detected += (
                                batch.duplicates_within_source
                            )
                            ingestion_ok = (
                                batch.complete
                                and stats.skipped_errors == 0
                                and stats.skipped_invalid == batch.rejected
                            )
                            if ingestion_ok and result.complete:
                                mark_missing_postings_stale(
                                    session,
                                    source_id=source.id,
                                    scan_started_at=source_started,
                                )
                            session.flush()

                        _ensure_source_persistable(
                            scan_id=scan_id,
                            locked_scan=locked_scan,
                            source_deadline=source_deadline,
                            scan_deadline=scan_deadline,
                        )

                        if not ingestion_ok:
                            _create_scan_source(
                                session,
                                scan_id=scan_id,
                                source=source,
                                company_name=company_name,
                                started_at=source_started,
                                status="failed",
                                http_status=result.http_status,
                                stats=stats,
                                error_code="ingestion_partial",
                                error_message=_ingestion_partial_message(
                                    batch, stats
                                ),
                            )
                            locked_scan.sources_failed += 1
                            locked_scan.postings_seen += stats.seen
                            locked_scan.postings_created += stats.created
                            locked_scan.postings_updated += stats.updated
                            locked_scan.postings_unchanged += stats.unchanged
                            locked_scan.duplicates_detected += (
                                stats.duplicates_detected
                            )
                            source.last_scanned_at = source_started
                            source.last_scan_status = "failed"
                            _ensure_source_persistable(
                                scan_id=scan_id,
                                locked_scan=locked_scan,
                                source_deadline=source_deadline,
                                scan_deadline=scan_deadline,
                            )
                            session.commit()
                            scan_accepted += batch.accepted
                            continue

                        if not result.complete:
                            _create_scan_source(
                                session,
                                scan_id=scan_id,
                                source=source,
                                company_name=company_name,
                                started_at=source_started,
                                status="failed",
                                http_status=result.http_status,
                                stats=stats,
                                error_code="provider_incomplete",
                                error_message=(
                                    "Provider marked the result incomplete."
                                ),
                            )
                            locked_scan.sources_failed += 1
                            locked_scan.postings_seen += stats.seen
                            locked_scan.postings_created += stats.created
                            locked_scan.postings_updated += stats.updated
                            locked_scan.postings_unchanged += stats.unchanged
                            locked_scan.duplicates_detected += (
                                stats.duplicates_detected
                            )
                            source.last_scanned_at = source_started
                            source.last_scan_status = "failed"
                            _ensure_source_persistable(
                                scan_id=scan_id,
                                locked_scan=locked_scan,
                                source_deadline=source_deadline,
                                scan_deadline=scan_deadline,
                            )
                            session.commit()
                            scan_accepted += batch.accepted
                            continue

                        _create_scan_source(
                            session,
                            scan_id=scan_id,
                            source=source,
                            company_name=company_name,
                            started_at=source_started,
                            status="success",
                            http_status=result.http_status,
                            stats=stats,
                            error_code=None,
                            error_message=None,
                        )
                        locked_scan.sources_succeeded += 1
                        locked_scan.postings_seen += stats.seen
                        locked_scan.postings_created += stats.created
                        locked_scan.postings_updated += stats.updated
                        locked_scan.postings_unchanged += stats.unchanged
                        locked_scan.duplicates_detected += (
                            stats.duplicates_detected
                        )
                        source.last_scanned_at = source_started
                        source.last_scan_status = "success"
                        _ensure_source_persistable(
                            scan_id=scan_id,
                            locked_scan=locked_scan,
                            source_deadline=source_deadline,
                            scan_deadline=scan_deadline,
                        )
                        session.commit()
                        scan_accepted += batch.accepted
            except UnsafeUrlError:
                _persist_source_outcome(
                    session,
                    scan_id=scan_id,
                    source_id=source_id,
                    company_name=company_name,
                    started_at=source_started,
                    status="failed",
                    http_status=None,
                    stats=None,
                    error_code="unsafe_source_policy",
                    error_message="The source policy is not permitted.",
                    source_last_status="failed",
                )
            except SourceBudgetExhaustedError:
                _persist_source_outcome(
                    session,
                    scan_id=scan_id,
                    source_id=source_id,
                    company_name=company_name,
                    started_at=source_started,
                    status="failed",
                    http_status=None,
                    stats=None,
                    error_code="source_budget_exhausted",
                    error_message="Source time budget exhausted.",
                    source_last_status="failed",
                )
            except ScanCancelledError:
                _persist_source_outcome(
                    session,
                    scan_id=scan_id,
                    source_id=source_id,
                    company_name=company_name,
                    started_at=source_started,
                    status="skipped",
                    http_status=None,
                    stats=None,
                    error_code="scan_cancelled",
                    error_message="Scan cancelled.",
                    source_last_status="skipped",
                )
                scan_cancelled = True
                break
            except ScanTimedOutError:
                _persist_source_outcome(
                    session,
                    scan_id=scan_id,
                    source_id=source_id,
                    company_name=company_name,
                    started_at=source_started,
                    status="failed",
                    http_status=None,
                    stats=None,
                    error_code="scan_budget_exhausted",
                    error_message="Scan time budget exhausted.",
                    source_last_status="failed",
                )
                scan_timed_out = True
                break
            except InvalidIngestionResultError as exc:
                logger.warning(
                    "job_discovery_ingestion_result_rejected source_id=%s "
                    "code=%s",
                    source_id,
                    exc.code,
                )
                _persist_source_outcome(
                    session,
                    scan_id=scan_id,
                    source_id=source_id,
                    company_name=company_name,
                    started_at=source_started,
                    status="failed",
                    http_status=None,
                    stats=None,
                    error_code=exc.code,
                    error_message="The connector result was rejected.",
                    source_last_status="failed",
                )
            except ConnectorError as exc:
                _persist_source_outcome(
                    session,
                    scan_id=scan_id,
                    source_id=source_id,
                    company_name=company_name,
                    started_at=source_started,
                    status="failed",
                    http_status=exc.http_status,
                    stats=None,
                    error_code=exc.code,
                    error_message=str(exc),
                    source_last_status="failed",
                )
            except Exception as exc:
                logger.warning(
                    "job_discovery_scan_source_failed source_id=%s "
                    "error_type=%s",
                    source_id,
                    type(exc).__name__,
                )
                _persist_source_outcome(
                    session,
                    scan_id=scan_id,
                    source_id=source_id,
                    company_name=company_name,
                    started_at=source_started,
                    status="failed",
                    http_status=None,
                    stats=None,
                    error_code="source_processing_failed",
                    error_message="The source could not be processed.",
                    source_last_status="failed",
                )
    except Exception as exc:
        _safe_rollback(session)
        logger.warning(
            "job_discovery_scan_failed scan_id=%s error_type=%s",
            scan_id,
            type(exc).__name__,
        )
    finally:
        authority.revoke_all()
        budget_authority.revoke_all()

    with _locked_scan_row(session, scan_id) as scan:
        if scan is None:
            _clear_cancel_event(scan_id)
            raise RuntimeError("Scan disappeared during processing.")
        if _cancel_requested(scan_id) or (
            scan.error_summary or ""
        ).startswith("Scan cancelled."):
            scan_cancelled = True
        if scan.status != "running":
            if scan_cancelled:
                _record_unprocessed_sources(
                    session,
                    scan_id=scan_id,
                    source_ids=source_ids,
                    error_code="scan_cancelled",
                    error_message="Scan cancelled.",
                )
            elif scan_timed_out:
                _record_unprocessed_sources(
                    session,
                    scan_id=scan_id,
                    source_ids=source_ids,
                    error_code="scan_budget_exhausted",
                    error_message="Scan time budget exhausted.",
                )
            session.commit()
            session.refresh(scan)
            _clear_cancel_event(scan_id)
            return scan
        persisted_results = _scan_has_persisted_results(scan)
        if not scan_cancelled and scan_deadline.expired():
            scan_timed_out = True
        if scan_cancelled:
            _record_unprocessed_sources(
                session,
                scan_id=scan_id,
                source_ids=source_ids,
                error_code="scan_cancelled",
                error_message="Scan cancelled.",
            )
        elif scan_timed_out:
            _record_unprocessed_sources(
                session,
                scan_id=scan_id,
                source_ids=source_ids,
                error_code="scan_budget_exhausted",
                error_message="Scan time budget exhausted.",
            )
        if _cancel_requested(scan_id):
            scan_cancelled = True
        if not scan_cancelled and scan_deadline.expired():
            scan_timed_out = True
        if persisted_results:
            scan_cancelled = False
        if scan_cancelled:
            desired_status = "failed"
        elif scan_timed_out and not persisted_results:
            desired_status = (
                "completed_with_errors"
                if scan.sources_succeeded > 0
                else "failed"
            )
        elif scan.sources_total and (
            scan.sources_succeeded == scan.sources_total
        ):
            desired_status = "completed"
        elif scan.sources_succeeded > 0:
            desired_status = "completed_with_errors"
        else:
            desired_status = "failed"
        if scan_cancelled:
            desired_summary = "Scan cancelled."
        elif scan_timed_out and not persisted_results:
            desired_summary = "Scan timed out."
        elif desired_status == "completed":
            desired_summary = None
        elif desired_status == "completed_with_errors":
            desired_summary = "One or more sources could not be scanned."
        elif (
            scan.postings_created
            + scan.postings_updated
            + scan.postings_unchanged
            > 0
        ):
            desired_summary = "Partial results were ingested."
        else:
            desired_summary = "No source could be scanned."
        scan.status = desired_status
        scan.error_summary = desired_summary
        scan.finished_at = datetime.now(timezone.utc)
        session.commit()
        session.refresh(scan)
        _clear_cancel_event(scan_id)
        return scan
