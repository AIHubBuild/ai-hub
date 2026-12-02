"""PostgreSQL transaction guards for job-discovery source persistence.

The application-level watchdog is an early termination mechanism. The
database guard below is the correctness boundary: a source transaction
installs a database-clock deadline inside the scan lock, and deferred
constraint triggers validate every protected write against that deadline
during COMMIT. Protected writes are rejected if no deadline context is
installed, so an unguarded ORM/SQL/bulk path cannot silently bypass the
guard. Failure and skip bookkeeping writes remain allowed.

Physical WAL durability can occur after the deferred validation point. The
semantic is therefore "validated before the database deadline during COMMIT",
not "physically durable before the wall-clock deadline".
"""

from sqlalchemy import text

DEADLINE_SETTING = "job_discovery.source_deadline_at"
DEADLINE_ERROR_TOKEN = "job_discovery_deadline_expired"
DEADLINE_CONTEXT_MISSING_TOKEN = "job_discovery_deadline_context_missing"
DEADLINE_FUNCTION = "job_discovery_enforce_source_deadline"

EXPECTED_TRIGGERS = {
    "jd_deadline_guard_job_scans": (
        "job_scans",
        DEADLINE_FUNCTION,
    ),
    "jd_deadline_guard_job_postings": (
        "job_postings",
        DEADLINE_FUNCTION,
    ),
    "jd_deadline_guard_job_scan_sources": (
        "job_scan_sources",
        DEADLINE_FUNCTION,
    ),
}

# PostgreSQL trigger type masks: ROW (1), INSERT (4), UPDATE (16).
# job_scans: AFTER ROW UPDATE = 17.
# job_postings/job_scan_sources: AFTER ROW INSERT OR UPDATE = 21.
EXPECTED_TRIGGER_TYPES = {
    "jd_deadline_guard_job_scans": 17,
    "jd_deadline_guard_job_postings": 21,
    "jd_deadline_guard_job_scan_sources": 21,
}


class DeadlineGuardUnavailableError(RuntimeError):
    """The PostgreSQL deadline-enforcement schema is missing or invalid."""


DEADLINE_GUARD_FUNCTION_SQL = f"""
CREATE OR REPLACE FUNCTION {DEADLINE_FUNCTION}()
RETURNS trigger
LANGUAGE plpgsql
AS $job_discovery_guard$
DECLARE
    configured text;
    deadline_at timestamptz;
    remaining_ms integer;
    requires_guard boolean := true;
BEGIN
    IF TG_TABLE_NAME = 'job_scan_sources' THEN
        requires_guard := (NEW.status = 'success');
    ELSIF TG_TABLE_NAME = 'job_scans' THEN
        requires_guard := (
            NEW.sources_succeeded > OLD.sources_succeeded
            OR NEW.postings_seen > OLD.postings_seen
            OR NEW.postings_created > OLD.postings_created
            OR NEW.postings_updated > OLD.postings_updated
            OR NEW.postings_unchanged > OLD.postings_unchanged
            OR NEW.duplicates_detected > OLD.duplicates_detected
        );
    END IF;

    IF NOT requires_guard THEN
        RETURN NEW;
    END IF;

    configured := current_setting('{DEADLINE_SETTING}', true);
    IF configured IS NULL OR configured = '' THEN
        RAISE EXCEPTION '{DEADLINE_CONTEXT_MISSING_TOKEN}'
            USING ERRCODE = 'P0001',
                  HINT = 'A protected write requires a trusted deadline '
                         'context installed by the scan transaction.';
    END IF;

    deadline_at := configured::timestamptz;
    IF clock_timestamp() > deadline_at THEN
        RAISE EXCEPTION '{DEADLINE_ERROR_TOKEN}'
            USING ERRCODE = 'P0001',
                  HINT = 'The source transaction exceeded its database '
                         'deadline and must be retried.';
    END IF;

    -- The deferred trigger can be moved earlier with SET CONSTRAINTS.
    -- These database-enforced timeouts are independent of constraint
    -- timing and survive an immediate/deferred validation choice.
    remaining_ms := GREATEST(
        1,
        FLOOR(
            EXTRACT(EPOCH FROM (deadline_at - clock_timestamp())) * 1000
        )::integer
    );
    PERFORM set_config(
        'idle_in_transaction_session_timeout',
        remaining_ms::text,
        true
    );
    PERFORM set_config('statement_timeout', remaining_ms::text, true);
    IF current_setting('server_version_num')::integer >= 170000 THEN
        PERFORM set_config(
            'transaction_timeout',
            remaining_ms::text,
            true
        );
    END IF;
    RETURN NEW;
END;
$job_discovery_guard$;
"""

_DEADLINE_GUARD_TRIGGERS = (
    ("job_scans", "jd_deadline_guard_job_scans", "UPDATE"),
    (
        "job_postings",
        "jd_deadline_guard_job_postings",
        "INSERT OR UPDATE",
    ),
    (
        "job_scan_sources",
        "jd_deadline_guard_job_scan_sources",
        "INSERT OR UPDATE",
    ),
)

DEADLINE_GUARD_INSTALL_SQL = (
    DEADLINE_GUARD_FUNCTION_SQL,
    *(
        f"DROP TRIGGER IF EXISTS {trigger} ON {table};"
        for table, trigger, _events in _DEADLINE_GUARD_TRIGGERS
    ),
    *(
        f"CREATE CONSTRAINT TRIGGER {trigger} "
        f"AFTER {events} ON {table} "
        "DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW "
        f"EXECUTE FUNCTION {DEADLINE_FUNCTION}();"
        for table, trigger, events in _DEADLINE_GUARD_TRIGGERS
    ),
)

DEADLINE_GUARD_DROP_SQL = (
    *(
        f"DROP TRIGGER IF EXISTS {trigger} ON {table};"
        for table, trigger, _events in _DEADLINE_GUARD_TRIGGERS
    ),
    f"DROP FUNCTION IF EXISTS {DEADLINE_FUNCTION}();",
)


def install_deadline_guards(connection) -> None:
    """Install or refresh the PostgreSQL deadline guards."""
    for statement in DEADLINE_GUARD_INSTALL_SQL:
        connection.exec_driver_sql(statement)


def drop_deadline_guards(connection) -> None:
    """Remove the PostgreSQL deadline guards."""
    for statement in DEADLINE_GUARD_DROP_SQL:
        connection.exec_driver_sql(statement)


def verify_deadline_guards(connection) -> None:
    """Fail closed unless the function and all three triggers are valid.

    Verification uses PostgreSQL catalogs, not an application setting or
    migration version table. It checks the function schema/body, each
    trigger's table, function, enabled state, and deferred state.
    """
    functions = connection.execute(
        text(
            "SELECT p.proname, pn.nspname AS function_schema, "
            "p.prorettype::regtype::text AS return_type, p.prosrc "
            "FROM pg_proc p "
            "JOIN pg_namespace pn ON pn.oid = p.pronamespace "
            "WHERE p.proname = :function_name "
            "AND pn.nspname = ANY(current_schemas(false))"
        ),
        {"function_name": DEADLINE_FUNCTION},
    ).mappings().all()
    if len(functions) != 1:
        raise DeadlineGuardUnavailableError(
            "The job discovery deadline guard function is missing."
        )
    function = functions[0]
    if function["return_type"] != "trigger":
        raise DeadlineGuardUnavailableError(
            "The job discovery deadline guard function is not a trigger."
        )
    function_body = function["prosrc"] or ""
    if (
        DEADLINE_ERROR_TOKEN not in function_body
        or DEADLINE_CONTEXT_MISSING_TOKEN not in function_body
        or "idle_in_transaction_session_timeout" not in function_body
        or "statement_timeout" not in function_body
    ):
        raise DeadlineGuardUnavailableError(
            "The job discovery deadline guard function is invalid."
        )

    rows = connection.execute(
        text(
            "SELECT t.tgname, c.relname AS table_name, "
            "p.proname AS function_name, n.nspname AS table_schema, "
            "pn.nspname AS function_schema, t.tgenabled, "
            "t.tgdeferrable, t.tginitdeferred, t.tgtype "
            "FROM pg_trigger t "
            "JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_proc p ON p.oid = t.tgfoid "
            "JOIN pg_namespace pn ON pn.oid = p.pronamespace "
            "WHERE NOT t.tgisinternal "
            "AND t.tgname LIKE 'jd_deadline_guard_%' "
            "AND n.nspname = ANY(current_schemas(false)) "
            "AND pn.nspname = ANY(current_schemas(false))"
        )
    ).mappings().all()
    if len(rows) != len(EXPECTED_TRIGGERS):
        raise DeadlineGuardUnavailableError(
            "One or more job discovery deadline guard triggers are missing."
        )
    by_name = {row["tgname"]: row for row in rows}
    if set(by_name) != set(EXPECTED_TRIGGERS):
        raise DeadlineGuardUnavailableError(
            "The job discovery deadline guard trigger set is invalid."
        )
    for name, (table, function_name) in EXPECTED_TRIGGERS.items():
        row = by_name[name]
        if (
            row["table_name"] != table
            or row["function_name"] != function_name
            or row["table_schema"] != function["function_schema"]
            or row["function_schema"] != function["function_schema"]
            or row["tgenabled"] not in ("O", "A")
            or not row["tgdeferrable"]
            or not row["tginitdeferred"]
            or row["tgtype"] != EXPECTED_TRIGGER_TYPES[name]
        ):
            raise DeadlineGuardUnavailableError(
                f"The job discovery deadline guard trigger {name} is invalid."
            )


def install_maintenance_deadline(connection, seconds: float = 60.0) -> None:
    """Install a short database deadline for non-scan maintenance writes.

    Admin stale-marking is not a scan persistence path but still touches the
    protected posting table. The same database deadline trigger validates it.
    """
    connection.execute(
        text(
            "SELECT set_config(:name, "
            "COALESCE(NULLIF(current_setting(:name, true), ''), "
            "(clock_timestamp() + make_interval(secs => :seconds))::text), "
            "true)"
        ),
        {"name": DEADLINE_SETTING, "seconds": seconds},
    )
