# Job Discovery — Phase 1 Implementation Plan

## Status

Planning and investigation only.

The complete technical design, exact role SQL, schema, API contracts, auth,
idempotency, audit/GDPR, PostgreSQL compatibility, migration tests and
remaining recommendations are in
`docs/19_Job_Discovery_Phase_1_Detailed_Design.md`.

No application code, migration, role, grant, deployment or production change
is implemented by this document. Existing Stage 1, H-01, H-02, Stage 3A–3C,
Stage 3D guards and cancellation semantics remain in place.

## 1. Existing architecture facts

### Database and connection model

- One SQLAlchemy engine/session factory is created from `DATABASE_URL` in
  `backend/app/db/session.py`.
- The current FastAPI process uses the database owner role.
- Migration `0011` documents that the backend owner bypasses RLS.
- Migration `0012` enables RLS and revokes `PUBLIC`, `anon`, and
  `authenticated` access to the five Job Discovery tables, but does not
  constrain the application owner role.
- There is currently no separate Job Discovery API connection or runtime role.

### Existing Job Discovery tables

- `companies`
- `company_career_sources`
- `job_postings`
- `job_scans`
- `job_scan_sources`

Migration `0013` installs write-time deadline guards. Migration `0014` is the
forward recovery revision for the mandatory/timeout guard definitions.

### Existing protected write paths

Direct application writes currently exist in:

- `backend/app/domains/job_discovery/service.py`
  - company and source creation/update;
  - approval, rejection and deactivation;
  - `mark_source_postings_stale`.
- `backend/app/domains/job_discovery/scans.py`
  - scan creation and source selection;
  - scan/source persistence;
  - cancellation and finalization;
  - failure/skip bookkeeping.
- `backend/app/domains/job_discovery/ingestion.py`
  - posting upsert;
  - stale marking.

Existing API endpoints that directly mutate protected records:

- `POST /job-discovery/companies`
- `PATCH /job-discovery/companies/{id}`
- `POST /job-discovery/companies/{id}/sources`
- `PATCH /job-discovery/sources/{id}`
- `POST /job-discovery/sources/{id}/approve`
- `POST /job-discovery/sources/{id}/reject`
- `POST /job-discovery/sources/{id}/disable`
- `POST /job-discovery/scans`
- `POST /job-discovery/scans/{id}/cancel`

These paths remain operational in Phase 1 behind migration controls.

### Existing non-Job-Discovery domains

ATS, IT Support Copilot, profiles, billing-adjacent and admin services use the
same current application engine. Phase 1 must not change their database role
or route behavior. A separate Job Discovery API engine/session is required
before the Job Discovery role can be cut over.

## 2. Phase 1 target

Phase 1 builds the security and service foundation without cutting over
protected writes.

Deliverables:

1. Isolated PostgreSQL roles.
2. Exact grants and RLS policies.
3. Persistence-service skeleton.
4. Internal authentication and secret handling.
5. Deadline, idempotency and audit schema foundations.
6. Disposable PostgreSQL role and migration tests.
7. Feature-flagged transition; legacy writes remain operational.

No protected write is moved to the new service in Phase 1.

## 3. Proposed file structure

```text
backend/
  app/
    domains/job_discovery/
      persistence_client.py        # FastAPI -> persistence-service client
      service.py                   # legacy path retained in Phase 1
      scans.py                     # legacy path retained in Phase 1
      ...
    db/
      session.py                   # existing shared engine
      job_discovery_session.py     # new separate JD read engine (Phase 2)
    core/
      config.py                    # service URLs and auth config
  job_discovery_persistence/
    __init__.py
    app.py                         # internal FastAPI service
    config.py                      # service-only settings
    auth.py                        # mTLS/service-JWT validation
    api.py                         # internal endpoints
    schemas.py                     # request/response validation
    service.py                     # scan/company/source operations
    repository.py                  # SQLAlchemy persistence
    deadlines.py                   # DB-time deadline checks
    idempotency.py                 # keys, hashes, replay
    audit.py                       # service audit events
    errors.py                      # stable service errors
    health.py                      # live/ready checks
    Dockerfile
    requirements-service.txt       # or shared backend dependencies
```

The persistence service may import shared models and ingestion helpers, but it
must use its own database credentials and must not import the FastAPI app
singleton.

Proposed Phase 1-only test layout:

```text
backend/tests/
  test_job_discovery_roles.py
  test_job_discovery_rls.py
  test_job_discovery_persistence_auth.py
  test_job_discovery_persistence_schema.py
  test_job_discovery_idempotency.py
  test_job_discovery_audit.py
  test_job_discovery_migration_grants.py
```

## 4. Database roles

Canonical roles:

- `jd_migration_owner` — object owner; `NOLOGIN`.
- `jd_migrator_login` — migration-only login; member of
  `jd_migration_owner`.
- `jd_persistence` — persistence-service login; protected DML only.
- `jd_api` — Job Discovery API login; read-only access only.
- `anon`, `authenticated` — existing Supabase Data API roles; no access.

### 4.1 Role creation SQL

Passwords are provisioned through a secret manager; they are not stored in
migrations or documentation.

```sql
CREATE ROLE jd_migration_owner
  NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;

CREATE ROLE jd_migrator_login
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;

GRANT jd_migration_owner TO jd_migrator_login;

CREATE ROLE jd_persistence
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;

CREATE ROLE jd_api
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
```

`anon` and `authenticated` already exist in the Supabase database. They must
not be recreated or granted access.

### 4.2 Schema and ownership

```sql
GRANT CONNECT ON DATABASE <database_name>
  TO jd_migrator_login, jd_persistence, jd_api;

GRANT USAGE ON SCHEMA public
  TO jd_persistence, jd_api;

ALTER TABLE companies OWNER TO jd_migration_owner;
ALTER TABLE company_career_sources OWNER TO jd_migration_owner;
ALTER TABLE job_postings OWNER TO jd_migration_owner;
ALTER TABLE job_scans OWNER TO jd_migration_owner;
ALTER TABLE job_scan_sources OWNER TO jd_migration_owner;
ALTER TABLE job_scan_source_attempts OWNER TO jd_migration_owner;
ALTER TABLE job_scan_idempotency OWNER TO jd_migration_owner;
ALTER TABLE job_discovery_audit_events OWNER TO jd_migration_owner;

ALTER FUNCTION job_discovery_enforce_source_deadline()
  OWNER TO jd_migration_owner;
```

Existing tables remain owned by the migration owner after a controlled
ownership transfer. `jd_persistence` and `jd_api` are never owners.

### 4.3 Grants

```sql
-- API read-only access
GRANT SELECT ON companies TO jd_api;
GRANT SELECT ON company_career_sources TO jd_api;
GRANT SELECT ON job_postings TO jd_api;
GRANT SELECT ON job_scans TO jd_api;
GRANT SELECT ON job_scan_sources TO jd_api;
GRANT SELECT ON admin_users TO jd_api;
GRANT SELECT ON admin_audit_events TO jd_api;

-- Persistence-service protected access
GRANT SELECT, INSERT, UPDATE ON companies TO jd_persistence;
GRANT SELECT, INSERT, UPDATE ON company_career_sources TO jd_persistence;
GRANT SELECT, INSERT, UPDATE ON job_postings TO jd_persistence;
GRANT SELECT, INSERT, UPDATE ON job_scans TO jd_persistence;
GRANT SELECT, INSERT, UPDATE ON job_scan_sources TO jd_persistence;
GRANT SELECT, INSERT, UPDATE ON job_scan_source_attempts TO jd_persistence;
GRANT SELECT, INSERT, UPDATE ON job_scan_idempotency TO jd_persistence;
GRANT SELECT, INSERT ON job_discovery_audit_events TO jd_persistence;
GRANT SELECT ON admin_users TO jd_persistence;
GRANT INSERT ON admin_audit_events TO jd_persistence;

-- The trigger function is invoked by protected DML.
GRANT EXECUTE ON FUNCTION job_discovery_enforce_source_deadline()
  TO jd_persistence;

-- No business-table deletes
-- No DDL for runtime roles
-- No broad schema/function execute grants
```

No `INSERT/UPDATE/DELETE` is granted to `jd_api`. No `TRUNCATE` or DDL is
granted to either runtime role. Idempotency/audit retention cleanup is owned
by the migration owner or a separately approved maintenance job, not by
general runtime DML.

### 4.4 RLS policies

```sql
ALTER TABLE companies ENABLE ROW LEVEL SECURITY;
ALTER TABLE company_career_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_postings ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_scans ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_scan_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_scan_source_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_scan_idempotency ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_discovery_audit_events ENABLE ROW LEVEL SECURITY;

CREATE POLICY jd_api_companies_select ON companies
  FOR SELECT TO jd_api USING (true);
CREATE POLICY jd_api_sources_select ON company_career_sources
  FOR SELECT TO jd_api USING (true);
CREATE POLICY jd_api_postings_select ON job_postings
  FOR SELECT TO jd_api USING (true);

CREATE POLICY jd_api_scans_select ON job_scans
  FOR SELECT TO jd_api
  USING (
    initiated_by_user_id =
      NULLIF(current_setting('app.user_id', true), '')::uuid
    OR current_setting('app.is_admin', true) = 'true'
  );

CREATE POLICY jd_api_scan_sources_select ON job_scan_sources
  FOR SELECT TO jd_api
  USING (
    EXISTS (
      SELECT 1 FROM job_scans s
      WHERE s.id = job_scan_sources.scan_id
        AND (
          s.initiated_by_user_id =
            NULLIF(current_setting('app.user_id', true), '')::uuid
          OR current_setting('app.is_admin', true) = 'true'
        )
    )
  );

CREATE POLICY jd_api_admin_users_select ON admin_users
  FOR SELECT TO jd_api USING (true);
CREATE POLICY jd_api_admin_audit_select ON admin_audit_events
  FOR SELECT TO jd_api USING (true);

-- Persistence policies are role-scoped and do not use BYPASSRLS.
CREATE POLICY jd_persistence_companies_all ON companies
  FOR ALL TO jd_persistence USING (true) WITH CHECK (true);
CREATE POLICY jd_persistence_sources_all ON company_career_sources
  FOR ALL TO jd_persistence USING (true) WITH CHECK (true);
CREATE POLICY jd_persistence_postings_all ON job_postings
  FOR ALL TO jd_persistence USING (true) WITH CHECK (true);
CREATE POLICY jd_persistence_scans_all ON job_scans
  FOR ALL TO jd_persistence USING (true) WITH CHECK (true);
CREATE POLICY jd_persistence_scan_sources_all ON job_scan_sources
  FOR ALL TO jd_persistence USING (true) WITH CHECK (true);
CREATE POLICY jd_persistence_attempts_all ON job_scan_source_attempts
  FOR ALL TO jd_persistence USING (true) WITH CHECK (true);
CREATE POLICY jd_persistence_idempotency_all ON job_scan_idempotency
  FOR ALL TO jd_persistence USING (true) WITH CHECK (true);
CREATE POLICY jd_persistence_audit_all ON job_discovery_audit_events
  FOR ALL TO jd_persistence USING (true) WITH CHECK (true);
CREATE POLICY jd_persistence_admin_users_select ON admin_users
  FOR SELECT TO jd_persistence USING (true);
CREATE POLICY jd_persistence_admin_audit_insert ON admin_audit_events
  FOR INSERT TO jd_persistence WITH CHECK (true);
```

`jd_persistence` receives no DELETE grant even though its RLS `FOR ALL`
policy exists; grants remain the primary restriction. The final policy set
must be reviewed for PostgreSQL 14 compatibility and policy recursion.

### 4.5 Revokes

Scoped revokes only. Do not revoke all objects in `public`; that would affect
ATS, support, profiles, billing-adjacent or other domains.

```sql
REVOKE ALL ON TABLE
  companies,
  company_career_sources,
  job_postings,
  job_scans,
  job_scan_sources,
  job_scan_source_attempts,
  job_scan_idempotency,
  job_discovery_audit_events
FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION job_discovery_enforce_source_deadline()
  FROM PUBLIC, anon, authenticated;

REVOKE CREATE ON SCHEMA public FROM jd_api, jd_persistence;
```

The existing `0011`/`0012` revocations remain in force. Existing unrelated
objects and roles are not to be globally revoked or altered.

## 5. Database foundations

### 5.1 Deadline and cancellation columns

Proposed additive migration:

```sql
ALTER TABLE job_scans
  ADD COLUMN deadline_at timestamptz,
  ADD COLUMN cancel_requested_at timestamptz,
  ADD COLUMN cancelled_at timestamptz;

CREATE INDEX ix_job_scans_deadline_at ON job_scans (deadline_at);
```

Existing rows may have null deadlines. New service-created scans must have a
non-null database deadline.

### 5.2 Source attempts

```sql
CREATE TABLE job_scan_source_attempts (
  id uuid PRIMARY KEY,
  scan_id uuid NOT NULL REFERENCES job_scans(id) ON DELETE CASCADE,
  career_source_id uuid NOT NULL
    REFERENCES company_career_sources(id) ON DELETE RESTRICT,
  attempt_no integer NOT NULL,
  status text NOT NULL
    CHECK (status IN
      ('running', 'succeeded', 'failed', 'skipped', 'cancelled')),
  started_at timestamptz NOT NULL,
  deadline_at timestamptz NOT NULL,
  finished_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  CONSTRAINT uq_job_scan_source_attempt_no
    UNIQUE (scan_id, career_source_id, attempt_no)
);

CREATE UNIQUE INDEX uq_job_scan_source_attempt_running
  ON job_scan_source_attempts (scan_id, career_source_id)
  WHERE status = 'running';
```

Only `jd_persistence` creates/updates attempts. Attempt IDs are service-issued
UUIDs and are bound to scan/source/start/deadline.

### 5.3 Idempotency

```sql
CREATE TABLE job_scan_idempotency (
  id uuid PRIMARY KEY,
  operation text NOT NULL,
  idempotency_key text NOT NULL,
  scan_id uuid,
  attempt_id uuid,
  request_hash text NOT NULL,
  response_status integer,
  response_body jsonb,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL,
  CONSTRAINT uq_job_scan_idempotency_key
    UNIQUE (operation, idempotency_key)
);

CREATE INDEX ix_job_scan_idempotency_expires_at
  ON job_scan_idempotency (expires_at);
```

Approved retention default: 30 configurable days. Cleanup is performed by an
approved maintenance role/job, not general runtime DELETE.

### 5.4 Audit events

```sql
CREATE TABLE job_discovery_audit_events (
  id uuid PRIMARY KEY,
  actor_user_id uuid,
  actor_kind text NOT NULL,
  action text NOT NULL,
  target_type text NOT NULL,
  target_id uuid,
  scan_id uuid,
  source_id uuid,
  attempt_id uuid,
  request_id text NOT NULL,
  outcome text NOT NULL,
  metadata jsonb,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX ix_job_discovery_audit_created_at
  ON job_discovery_audit_events (created_at);
CREATE INDEX ix_job_discovery_audit_scan_id
  ON job_discovery_audit_events (scan_id);
```

Approved retention default: 12 configurable months, subject to GDPR and legal
review. Metadata must exclude postings, descriptions, tokens, credentials and
raw provider payloads.

## 6. Persistence-service API

Private-only service; FastAPI is the only caller.

### Authentication

- mTLS is required between FastAPI and the service.
- A short-lived service JWT may be layered on mTLS.
- Fixed issuer/audience; key rotation; no user tokens; request ID required.
- User/admin assertions are signed by the API service; the service rechecks
  admin status in `admin_users` for admin operations.
- PostgreSQL credentials are loaded from a secret manager; never from FastAPI
  environment variables.

### Endpoints

```text
GET  /health/live
GET  /health/ready

POST /internal/v1/scans
POST /internal/v1/scans/{scan_id}/sources/{source_id}/attempt
POST /internal/v1/scans/{scan_id}/attempts/{attempt_id}/result
POST /internal/v1/scans/{scan_id}/attempts/{attempt_id}/failure
POST /internal/v1/scans/{scan_id}/cancel
POST /internal/v1/scans/{scan_id}/finalize
GET  /internal/v1/scans/{scan_id}

POST /internal/v1/companies
PATCH /internal/v1/companies/{company_id}
POST /internal/v1/companies/{company_id}/sources
PATCH /internal/v1/sources/{source_id}
POST /internal/v1/sources/{source_id}/approve
POST /internal/v1/sources/{source_id}/reject
POST /internal/v1/sources/{source_id}/disable
```

### Request and response fields

| Endpoint | Required request fields | Response fields |
|---|---|---|
| Create scan | `user_id`, scope IDs, `idempotency_key`, `request_id` | `scan_id`, `status`, `deadline_at`, selected sources |
| Create attempt | `scan_id`, `source_id`, `idempotency_key`, `request_id` | `attempt_id`, `started_at`, `deadline_at`, status |
| Persist result | `attempt_id`, normalized postings, `complete`, safe stats, idempotency/request IDs | outcome, source status, committed counts |
| Record failure | `attempt_id`, safe code/message, `http_status`, idempotency/request IDs | outcome, source status |
| Cancel | `scan_id`, `user_id`, reason, idempotency/request IDs | `cancelled` or `persistence_committed`, terminal state |
| Finalize | `scan_id`, idempotency/request IDs | terminal scan state |
| Admin company/source mutation | signed actor assertion, target identifiers, fields, idempotency/request IDs | safe target summary, audit reference |

All IDs are UUIDs. All mutating requests require `Idempotency-Key` and
`X-Request-Id`. Deadline fields are response-only; request-provided deadlines
are rejected.

### Request rules

- `Idempotency-Key` required on all mutating endpoints.
- `X-Request-Id` required.
- Service deadline is database-derived; request deadlines are forbidden.
- Normalized posting payloads are bounded and validated.
- Scan ownership and admin status rechecked server-side.
- Unknown fields rejected by Pydantic models.

### Response rules

- `200/201` success.
- `400` malformed request.
- `401/403` authentication/authorization failure.
- `404` missing or not-owned resource.
- `409` terminal, deadline expired, cancellation conflict, idempotency
  payload mismatch.
- `422` validation failure.
- `503` service/database unavailable; no direct-write fallback.

Errors use a stable envelope:

```json
{
  "success": false,
  "code": "deadline_expired",
  "message": "The source attempt deadline has expired.",
  "request_id": "..."
}
```

### Health

- `/health/live`: process/event-loop health.
- `/health/ready`: DB role connectivity, guard catalog verification,
  migration head, service auth configuration and required tables.

### Logging and audit

- Structured logs with request ID, scan/source/attempt IDs, outcome and
  duration.
- No postings, descriptions, tokens, credentials or raw provider errors.
- Service audit events are transactional where practical.
- Administrative changes also write the existing admin audit ledger through
  `jd_persistence` grants.

## 7. Deadline and cancellation state

### Deadline ownership

- Service creates scan deadline and source attempt deadlines.
- FastAPI may request a scan/source attempt but cannot supply or widen a
  deadline.
- Source attempt creation returns the attempt ID and DB deadline.
- Results are accepted only under the scan/attempt row lock, while both are
  running and before the applicable database deadline.
- Service outage fails closed and leaves recoverable DB state.

### Cancellation ownership

- Authoritative state: `job_scans.status`, `cancel_requested_at`,
  `cancelled_at`, attempt statuses.
- Service serializes attempt creation, result, cancellation and finalization
  with the scan row lock.
- Cancellation before persistence wins; after committed results it returns
  `409 persistence_committed`.
- Idempotent cancellation replays the prior result.
- API process cancellation events are hints only and are not authoritative.

## 8. Existing FastAPI compatibility

- Phase 1 adds no route behavior changes.
- The shared application engine and non-Job-Discovery domains remain on the
  current role.
- A separate Job Discovery API engine/session will be introduced for the
  `jd_api` role in Phase 2. Other domains continue on their current role.
- The persistence service is a separate deployable process with separate
  credentials.
- Existing direct Job Discovery writes remain behind a feature flag during
  Phase 1.
- ATS, IT Support Copilot, profiles, admin, support and billing-adjacent code
  are untouched.
- SQLite remains development/test only.

## 9. Migration sequence

Role provisioning is operational, not an Alembic password migration.

1. **Operational preparation**
   - Create roles through trusted DB administration.
   - Store credentials in a secret manager.
   - Validate `SET ROLE jd_migration_owner` for migration login.
2. **`0015_job_discovery_persistence_schema`**
   - Add deadline/cancellation columns.
   - Create attempt, idempotency and audit tables.
   - Add indexes/constraints.
3. **`0016_job_discovery_persistence_rls`**
   - Enable RLS on new tables.
   - Add API and persistence policies.
   - Revoke public/anon/authenticated.
4. **`0017_job_discovery_runtime_grants`**
   - Grant API read-only privileges.
   - Grant persistence DML and required audit/admin access.
   - Revoke runtime DDL.
5. **`0018_job_discovery_persistence_cutover`**
   - After Phase 2 validation, revoke legacy API protected DML.
   - Keep `0013`/`0014` guards.
   - Downgrade must fail closed; do not restore broad access.

Existing `0013`/`0014` remain in place. A database with an earlier `0013`
draft must apply `0014` before the new revisions.

## 10. Testing plan

### Disposable PostgreSQL role tests

- `jd_api` can SELECT only allowed objects; cannot INSERT/UPDATE/DELETE,
  TRUNCATE or DDL.
- `jd_api` cannot disable/alter triggers or functions.
- `jd_persistence` can perform required DML; cannot DDL or access unrelated
  domains.
- `jd_migration_owner` owns objects; `jd_migrator_login` only migrates through
  `SET ROLE`.
- `anon`/`authenticated` are denied.
- RLS policies permit the intended rows/users and deny others.
- API scan reads enforce own-user/admin policies.
- Service direct role cannot read unrelated ATS/support/profile tables.

### Persistence service tests

- mTLS and service-JWT validation, missing credentials, wrong issuer/audience,
  replay and clock skew.
- Request schema validation and unknown-field rejection.
- Deadline expiry before/after attempt start.
- Idempotent replay and payload-hash conflict.
- Cancellation before persistence; persistence before cancellation; conflict.
- Service restart recovery from DB state.
- Audit event creation and redaction.
- Health readiness with missing tables/guards.
- Service unavailable returns fail-closed `503`; no direct fallback.

### Migration tests

- Fresh upgrade through `0014` → `0015` → `0016` → `0017`.
- Existing earlier `0013` recovery through `0014`.
- Downgrade fail-closed behavior.
- Ownership and grant verification from PostgreSQL catalogs.
- No non-Job-Discovery migration changes.

### Regression tests

- Stage 1 DNS/IP pinning.
- H-01 FetchPolicy authority.
- H-02 per-hop rate limiting.
- Stage 3A budgets.
- Stage 3B network enforcement.
- Stage 3C ingestion limits.
- Stage 3D write-time deadline and cancellation semantics.
- SQLite default-off behavior.
- W-02 static guard.
- ATS, support, profiles, admin, billing-adjacent and full backend suite.

PostgreSQL tests must use a fresh disposable database and must not be counted
as passed when skipped.

## 11. Rollback plan

Phase 1 has no protected-write cutover.

- Keep the current owner path and credentials until tested.
- Keep roles and service code behind configuration.
- Revert grants/RLS via a reviewed rollback migration or operational restore;
  never restore broad `PUBLIC`/anon/authenticated access.
- Remove service skeleton deployment without affecting FastAPI behavior.
- Keep schema additions additive; downgrade only in disposable environments.
- Preserve backups and the current migration head.
- Phase 2 rollback requires feature-flag disable, service rollback, grant
  restoration and in-flight scan draining.
- No production rollback is executed under this plan.

## 12. Dependencies and implementation order

1. Product-owner approval (recorded).
2. Final technical decisions:
   - separate JD API engine/session;
   - Redis/queue decision (none initial);
   - idempotency canonicalization;
   - audit table placement;
   - service auth key management.
3. Role provisioning in disposable PostgreSQL.
4. Schema and RLS migrations.
5. Service skeleton and internal authentication.
6. Idempotency and audit implementation.
7. Disposable-PG role/service/migration tests.
8. Phase 1 acceptance review.
9. Phase 2 persistence operations and cutover.

## 13. Phase 1 acceptance criteria

- Roles exist with correct login/DDL attributes.
- Ownership is held only by `jd_migration_owner`.
- Exact grants and RLS policies are validated.
- `jd_api` is denied protected writes and DDL.
- `jd_persistence` has required DML but no DDL.
- `anon`/`authenticated` have no protected access.
- Service skeleton starts with mTLS/JWT configuration.
- Health/readiness and request validation work.
- Deadline/attempt/idempotency/audit schema is additive and verified.
- Migration path from `0014` succeeds; downgrade fails closed.
- Existing FastAPI direct paths remain operational behind flags.
- ATS/support/profile/billing tests remain unchanged and green.
- No protected-write cutover is performed.
- No production system is touched.

## 14. Open technical questions

- Exact `jd_api` separate engine/session and `SET LOCAL app.user_id`/
  `app.is_admin` handling.
- Service authentication key rotation/replay details.
- Idempotency request canonicalization and conflict response format.
- Audit table placement and retention cleanup job.
- Source-attempt crash recovery between attempt creation and result submission.
- RLS policy recursion/performance for scan source reads.
- Service outage retry/backoff and API response contract.
- PostgreSQL 17 timeout evaluation.
- Cutover/rollback runbook for in-flight scans and legacy path removal.
- Whether future scan reads remain API direct or move to service-mediated.

## 15. Phase 1 completion definition

Phase 1 is complete only when the role model, RLS, service skeleton,
authentication, schema foundations and tests are verified in disposable
PostgreSQL, while existing application behavior and direct-write paths remain
intact.

Phase 2 implementation, production changes and Stage 3E remain out of scope.

PHASE 1 PLAN READY FOR APPROVAL
