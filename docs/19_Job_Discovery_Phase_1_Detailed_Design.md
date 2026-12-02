# Job Discovery — Phase 1 Detailed Technical Design

## Status

Planning and design only. This document does not implement code, roles,
migrations, deployments or production changes.

It expands `docs/18_Job_Discovery_Phase_1_Implementation_Plan.md`.

Formal approval and phase boundaries remain as recorded in
`docs/17_Job_Discovery_Phase_1_Architecture_Decisions.md`.

## 1. Scope and non-goals

### In scope for Phase 1

- Isolated PostgreSQL roles and exact grants.
- RLS policies and direct-write restrictions.
- Persistence-service skeleton and internal contract.
- Service authentication, secrets, credential rotation and replay defence.
- Deadline, attempt, idempotency and audit schema foundations.
- Disposable PostgreSQL tests.
- Legacy direct-write paths retained and feature-flagged.
- Forward schema/RLS/grant migrations `0015`–`0017`.

### Not in scope

- Moving protected writes to the service (Phase 2).
- Revoking legacy protected DML (Phase 2 cutover).
- Production migration/deployment.
- A durable queue.
- Strict commit-time deadline enforcement.
- Stage 3E.

## 2. Role and ownership model

### 2.1 Canonical roles

| Role | Login | Purpose |
|---|---|---|
| `jd_migration_owner` | No | Owns Job Discovery tables, functions, triggers, policies |
| `jd_migrator_login` | Yes | Migration-only login; member of `jd_migration_owner` |
| `jd_persistence` | Yes | Persistence-service runtime; protected DML only |
| `jd_api` | Yes | Job Discovery API read-only runtime |
| `anon` | Existing | No Job Discovery access |
| `authenticated` | Existing | No Job Discovery access |

`jd_migration_owner` is `NOLOGIN`. `jd_migrator_login` is used only by
controlled Alembic runs and must not be loaded by FastAPI or the persistence
service.

### 2.2 Role creation

Passwords and certificates are provisioned through the secret manager. They
must not appear in Alembic files or repository documentation.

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

`anon` and `authenticated` already exist in Supabase. Do not create, replace or
grant them.

### 2.3 Database connect and schema

```sql
GRANT CONNECT ON DATABASE <database_name>
  TO jd_migrator_login, jd_persistence, jd_api;

GRANT USAGE ON SCHEMA public
  TO jd_persistence, jd_api;
```

`jd_migrator_login` obtains schema access through its membership in
`jd_migration_owner`; it must not have direct runtime use.

### 2.4 Ownership

```sql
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

Existing `admin_users` and `admin_audit_events` ownership remains with the
current migration owner; runtime roles receive only the required grants.

### 2.5 Exact grant matrix

| Object | `jd_api` | `jd_persistence` | `jd_migration_owner` |
|---|---|---|---|
| `companies` | SELECT | SELECT, INSERT, UPDATE | ALL + DDL |
| `company_career_sources` | SELECT | SELECT, INSERT, UPDATE | ALL + DDL |
| `job_postings` | SELECT | SELECT, INSERT, UPDATE | ALL + DDL |
| `job_scans` | SELECT (RLS own/admin) | SELECT, INSERT, UPDATE | ALL + DDL |
| `job_scan_sources` | SELECT (RLS own/admin) | SELECT, INSERT, UPDATE | ALL + DDL |
| `job_scan_source_attempts` | None | SELECT, INSERT, UPDATE | ALL + DDL |
| `job_scan_idempotency` | None | SELECT, INSERT, UPDATE | ALL + DDL |
| `job_discovery_audit_events` | None | SELECT, INSERT | ALL + DDL |
| `admin_users` | SELECT | SELECT | ALL + DDL |
| `admin_audit_events` | SELECT | INSERT | ALL + DDL |
| `job_discovery_enforce_source_deadline()` | None | EXECUTE | ALL + DDL |

No runtime role receives:

- business-table `DELETE`;
- `TRUNCATE`;
- schema `CREATE`;
- table/function ownership;
- `ALTER`, `DROP` or `GRANT` privileges;
- `BYPASSRLS`.

### 2.6 Scoped revokes

Do not globally revoke all objects in `public`; that would affect ATS, support,
profiles, billing-adjacent or other domains.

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

REVOKE ALL ON TABLE admin_users, admin_audit_events
FROM anon, authenticated;

REVOKE ALL ON FUNCTION job_discovery_enforce_source_deadline()
FROM PUBLIC, anon, authenticated;

REVOKE CREATE ON SCHEMA public
FROM jd_api, jd_persistence;
```

Existing `0011`/`0012` protections remain in force.

## 3. RLS policies and direct-write restrictions

### 3.1 API read policies

```sql
ALTER TABLE companies ENABLE ROW LEVEL SECURITY;
ALTER TABLE company_career_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_postings ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_scans ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_scan_sources ENABLE ROW LEVEL SECURITY;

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
      SELECT 1
      FROM job_scans s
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
```

The Job Discovery API engine must set `app.user_id` and `app.is_admin` with
`SET LOCAL` per request and clear them before returning the connection to the
pool. The values are trusted only from the authenticated FastAPI request
context. This is a read convenience, not a substitute for API authorization.

### 3.2 Persistence policies

```sql
ALTER TABLE job_scan_source_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_scan_idempotency ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_discovery_audit_events ENABLE ROW LEVEL SECURITY;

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

`jd_persistence` has no DELETE grant despite the `FOR ALL` policy. The
migration owner owns the objects and therefore bypasses RLS for maintenance.

### 3.3 Direct-write restrictions

`jd_api`:

- cannot INSERT/UPDATE/DELETE protected tables;
- cannot alter/drop tables, functions, triggers or policies;
- cannot access attempts, idempotency or Job Discovery audit tables directly;
- cannot call the deadline trigger function directly;
- can only perform read queries under the RLS policies above.

`jd_persistence`:

- can only use granted DML;
- cannot DDL, grant, revoke or change ownership;
- cannot delete business rows;
- can execute only the trigger function required by protected DML.

## 4. Deadline, attempt and audit schema

### 4.1 Scan deadline and cancellation columns

```sql
ALTER TABLE job_scans
  ADD COLUMN deadline_at timestamptz,
  ADD COLUMN cancel_requested_at timestamptz,
  ADD COLUMN cancelled_at timestamptz;

CREATE INDEX ix_job_scans_deadline_at
  ON job_scans (deadline_at);
```

Existing rows may have a null deadline. Service-created scans require a
database-derived non-null deadline.

### 4.2 Source attempts

```sql
CREATE TABLE job_scan_source_attempts (
  id uuid PRIMARY KEY,
  scan_id uuid NOT NULL
    REFERENCES job_scans(id) ON DELETE CASCADE,
  career_source_id uuid NOT NULL
    REFERENCES company_career_sources(id) ON DELETE RESTRICT,
  attempt_no integer NOT NULL CHECK (attempt_no > 0),
  status text NOT NULL CHECK (
    status IN ('running', 'succeeded', 'failed', 'skipped', 'cancelled')
  ),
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

CREATE INDEX ix_job_scan_source_attempts_scan_status
  ON job_scan_source_attempts (scan_id, status);

CREATE INDEX ix_job_scan_source_attempts_deadline
  ON job_scan_source_attempts (deadline_at);
```

Only `jd_persistence` creates and changes attempts. The service creates the
attempt before handing the attempt ID/deadline to FastAPI. FastAPI cannot
choose or widen either timestamp.

### 4.3 Idempotency records

```sql
CREATE TABLE job_scan_idempotency (
  id uuid PRIMARY KEY,
  operation text NOT NULL,
  idempotency_key text NOT NULL,
  scan_id uuid,
  attempt_id uuid,
  request_hash text NOT NULL,
  state text NOT NULL CHECK (state IN ('in_progress', 'completed')),
  response_status integer,
  response_body jsonb,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  completed_at timestamptz,
  expires_at timestamptz NOT NULL,
  CONSTRAINT uq_job_scan_idempotency_key
    UNIQUE (operation, idempotency_key)
);

CREATE INDEX ix_job_scan_idempotency_expires_at
  ON job_scan_idempotency (expires_at);

CREATE INDEX ix_job_scan_idempotency_scan_id
  ON job_scan_idempotency (scan_id);
```

### 4.4 Audit events

```sql
CREATE TABLE job_discovery_audit_events (
  id uuid PRIMARY KEY,
  actor_user_id uuid,
  actor_kind text NOT NULL CHECK (
    actor_kind IN ('user', 'admin', 'service')
  ),
  action text NOT NULL,
  target_type text NOT NULL,
  target_id uuid,
  scan_id uuid,
  source_id uuid,
  attempt_id uuid,
  request_id text NOT NULL,
  outcome text NOT NULL CHECK (
    outcome IN ('success', 'rejected', 'conflict', 'failed', 'replayed')
  ),
  error_code text,
  metadata jsonb,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX ix_job_discovery_audit_created_at
  ON job_discovery_audit_events (created_at);

CREATE INDEX ix_job_discovery_audit_scan_id
  ON job_discovery_audit_events (scan_id);

CREATE INDEX ix_job_discovery_audit_actor
  ON job_discovery_audit_events (actor_user_id, created_at);
```

Audit rows are append-only. The service has SELECT/INSERT but no UPDATE/DELETE.

## 5. Persistence-service architecture

### 5.1 Location and module structure

```text
backend/job_discovery_persistence/
  __init__.py
  app.py
  config.py
  auth.py
  api.py
  schemas.py
  service.py
  repository.py
  deadlines.py
  idempotency.py
  audit.py
  errors.py
  health.py
  Dockerfile
```

The service is a separate deployable process with its own credentials. It may
import shared SQLAlchemy models and ingestion normalisation, but it must not
import the FastAPI application singleton.

### 5.2 Startup and configuration

Configuration from the service secret store:

- `JD_PERSISTENCE_DATABASE_URL`
- `JD_SERVICE_JWT_ISSUER`
- `JD_SERVICE_JWT_AUDIENCE`
- `JD_SERVICE_JWT_PUBLIC_KEY` / key path
- mTLS certificate/key paths and CA bundle
- idempotency retention days (default 30)
- audit retention months (default 12)
- scan/source budget policy values
- service port/worker settings

Startup fails if required auth, DB role, migration head or guard catalogs are
invalid. There is no fallback to the FastAPI owner role.

### 5.3 Internal API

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

All mutating calls require:

```text
Idempotency-Key: <opaque value>
X-Request-Id: <uuid>
X-Service-Timestamp: <RFC3339 UTC>
Authorization: Bearer <short-lived service JWT>
```

mTLS is mandatory at the transport layer.

### 5.4 Request/response contracts

| Endpoint | Request | Response |
|---|---|---|
| Create scan | user id, scope IDs, idempotency key, request id | scan id, status, deadline, selected sources |
| Create attempt | scan/source IDs, idempotency key, request id | attempt id, started_at, deadline_at, status |
| Persist result | attempt id, normalized postings, complete, safe stats | outcome, source status, committed counts |
| Record failure | attempt id, safe code/message, HTTP status | outcome, source status |
| Cancel | scan id, actor id, reason | cancelled / persistence_committed / terminal |
| Finalize | scan id | terminal scan state |
| Admin mutation | signed actor assertion, target IDs, safe fields | target summary, audit reference |

Data limits:

- postings array bounded by configured maximum;
- descriptions and titles bounded by ingestion limits;
- no HTML/scripts/raw provider payloads;
- metadata JSON bounded and scalar-safe;
- unknown fields rejected.

### 5.5 Error envelope

```json
{
  "success": false,
  "code": "persistence_committed",
  "message": "The scan has committed results and cannot be cancelled.",
  "request_id": "…",
  "retryable": false
}
```

Stable codes include:

- `deadline_expired`
- `scan_terminal`
- `persistence_committed`
- `attempt_not_running`
- `idempotency_conflict`
- `idempotency_in_progress`
- `authentication_failed`
- `authorization_failed`
- `service_unavailable`
- `invalid_request`

### 5.6 Health and logging

- `/health/live`: process alive.
- `/health/ready`: DB connectivity, role, migration head, guard catalogs,
  required service tables, auth key availability.
- Logs: JSON, request ID, operation, safe scan/source/attempt IDs, duration,
  outcome, error code.
- Never log postings, descriptions, tokens, credentials, raw provider errors or
  connection strings.

## 6. Authentication, secrets and replay protection

### 6.1 Recommended model

Use **mutual TLS plus a short-lived service JWT**.

- mTLS establishes a private service channel and service identity.
- JWT provides request-level identity and expiry.
- Both are required for defense in depth.

Trade-offs:

- mTLS only: simpler, but certificate compromise grants broad service access.
- JWT only: simpler key distribution, but no transport identity unless the
  network is already isolated.
- mTLS + JWT: highest assurance, more operational work.

### 6.2 JWT claims

```text
iss: aihub-api
aud: job-discovery-persistence
sub: service:api
iat, exp: <= 60 seconds
jti: unique UUID
scope: job-discovery.persistence
actor_user_id: signed assertion for user operations
actor_is_admin: signed assertion; rechecked in DB for admin operations
```

The service validates issuer, audience, signature, expiry, `jti` replay cache,
clock skew and required scope. It never accepts a Supabase user token directly.

### 6.3 Secrets and rotation

- DB credentials, JWT signing keys and mTLS certificates are stored in a
  secret manager, not repository files or FastAPI environment.
- JWT signing uses asymmetric keys; public key distributed to the service.
- Rotation supports a short dual-key overlap; old keys are rejected after
  overlap.
- mTLS certificates rotate through the deployment platform; CA trust updates
  are staged.
- DB password rotation creates a new credential, updates the secret store,
  opens new pool connections, then retires the old credential.
- Service readiness fails if the active key/cert/DB credential is invalid.

### 6.4 Replay protection

- mTLS connection plus JWT `jti` cache with TTL.
- `X-Request-Id` required and logged.
- Idempotency applies to all mutations.
- Replayed identical requests return the stored response; different payload
  with the same key returns `409 idempotency_conflict`.
- Clock skew limited to a configured small window.

## 7. Idempotency semantics

### 7.1 Key scope

Unique scope:

```text
(operation, idempotency_key)
```

The service is the only caller; if more callers are added, scope becomes
`(caller_service, operation, idempotency_key)`.

Operations include:

- create scan;
- create attempt;
- persist result;
- record failure;
- cancel;
- finalize;
- company/source admin commands.

### 7.2 Canonicalization

- Canonical JSON: sorted object keys, UTF-8, no insignificant whitespace.
- UUIDs lower-case.
- Arrays preserve order. Source result ordering is significant for duplicate
  detection and audit replay.
- Exclude authentication headers, `Idempotency-Key`, `X-Request-Id`, timestamps
  and trace context from the hash.
- Include operation, path resource IDs, actor ID, request body and payload
  version.
- Hash with SHA-256; store hex `request_hash`.

### 7.3 Replay and conflict behavior

1. First request inserts `state='in_progress'` under the unique key.
2. If the row is completed with same hash, return stored status/body.
3. If hash differs, return `409 idempotency_conflict`.
4. If another request is in progress, return `409 idempotency_in_progress` with
   `Retry-After`; do not block a web request indefinitely.
5. On success or deterministic 4xx, store status/body and set `completed`.
6. On transient 5xx, mark retryable and allow a subsequent attempt; do not
   permanently store an infrastructure failure as the operation result.
7. Concurrent requests use the unique constraint/row lock; only one creator
   proceeds.

### 7.4 Retention and cleanup

- Default 30 configurable days from completion.
- Cleanup by `jd_migration_owner` or approved maintenance role, never general
  runtime DELETE.
- Completed rows with payload hash only; no normalized posting payload stored.
- Expired rows are deleted in bounded batches; cleanup is logged/audited.

## 8. Audit retention and GDPR

### 8.1 Events

The service records:

- scan creation;
- attempt creation;
- result accepted/rejected;
- deadline rejection;
- cancellation request/winner;
- finalization;
- idempotency replay/conflict;
- admin company/source mutation;
- authentication failure and service health failures.

### 8.2 Data minimization

Allowed metadata:

- IDs, operation, outcome, duration, source/deadline timestamps, safe error
  codes, request ID, actor kind.

Forbidden metadata:

- job descriptions/postings;
- provider payloads;
- tokens, credentials, cookies, authorization headers;
- raw exception bodies;
- sensitive personal data not required for the audit purpose.

### 8.3 Retention

- Default 12 configurable months.
- Retention cleanup by migration owner/maintenance role in bounded batches.
- Deletion is audited separately without recreating deleted personal data.
- Legal/GDPR review must confirm lawful basis, retention period and erasure
  handling for actor identifiers.
- Erasure requests may anonymize actor IDs while retaining aggregate/internal
  security audit evidence where legally permitted.
- Audit records must not be mutable by runtime roles.

### 8.4 Proposed cleanup SQL

Cleanup is owned by `jd_migration_owner` or a separately approved maintenance
role/job. Runtime roles must not run these statements.

```sql
-- Bounded idempotency cleanup, 30-day default.
WITH expired AS (
  SELECT id
  FROM job_scan_idempotency
  WHERE expires_at < clock_timestamp()
  ORDER BY expires_at
  LIMIT 10000
)
DELETE FROM job_scan_idempotency i
USING expired
WHERE i.id = expired.id;

-- Bounded audit cleanup, 12-month default.
WITH expired AS (
  SELECT id
  FROM job_discovery_audit_events
  WHERE created_at < clock_timestamp() - interval '12 months'
  ORDER BY created_at
  LIMIT 10000
)
DELETE FROM job_discovery_audit_events a
USING expired
WHERE a.id = expired.id;
```

The audit cleanup operation must itself produce a separate operational
security log without recreating deleted personal data. GDPR erasure handling
may require anonymising actor IDs or deleting audit rows under legal review;
the approved policy must define the lawful basis and retention exceptions.
Source-attempt history follows scan retention; it is not deleted by the
idempotency/audit cleanup.

## 9. PostgreSQL compatibility

### 9.1 PostgreSQL 14

Initial target:

- deferred/constraint trigger guards remain;
- no total `transaction_timeout`;
- write-time deadline enforcement is the approved guarantee;
- idle/statement timeouts are best effort, not a strict commit guarantee;
- service deadline checks use database time and row locks;
- no PostgreSQL 17-only syntax in migrations `0015`–`0017`.

### 9.2 PostgreSQL 17 evaluation

Separate, non-blocking evaluation:

- verify `transaction_timeout` on dedicated service connections;
- verify whether service role settings can be reset by callers;
- test long transactions, repeated short statements, savepoints, `SET
  CONSTRAINTS` and direct SQL;
- confirm no physical WAL durability claim;
- no immediate production upgrade requirement.

Recommendation: defer PG17 adoption; keep PG14 compatibility. Strict
commit-time remains out of scope until a separately approved mechanism and
tests exist.

## 10. Migration sequence `0015`–`0018`

Role provisioning is operational and not a password-bearing Alembic migration.

### 0015 — persistence schema

- Add `job_scans.deadline_at`, `cancel_requested_at`, `cancelled_at`.
- Create `job_scan_source_attempts`, `job_scan_idempotency`,
  `job_discovery_audit_events`.
- Add indexes/constraints.
- No route behavior; legacy path remains operational.

Downgrade risk: dropping new tables/columns loses service data and audit
history. Downgrade is intended for disposable environments only; production
rollback requires backup/restore.

### 0016 — RLS and ownership

- Transfer Job Discovery table ownership to `jd_migration_owner`.
- Enable/force appropriate RLS policies.
- Add API/persistence policies.
- Scoped revokes for anon/authenticated.

Downgrade risk: policy removal can silently restore broad reads; downgrade
must fail closed and must not restore public access.

### 0017 — runtime grants

- Grant `jd_api` reads.
- Grant `jd_persistence` DML and required audit/admin access.
- Grant trigger-function execute to persistence.
- Revoke runtime DDL.

Downgrade risk: broad grants must never be restored automatically.

### 0018 — Phase 2 cutover

- Reserved for Phase 2.
- After service validation, revoke legacy API protected DML.
- Keep `0013`/`0014` guards.
- Do not execute in Phase 1.

Existing `0013`/`0014` remain. Earlier `0013` environments must apply `0014`
before new revisions.

### Rollback risks

- Ownership transfer may make rollback require the migration owner.
- RLS/grants rollback must not restore anonymous/authenticated access.
- New schema downgrade can lose audit/idempotency history.
- Service rollback requires legacy path and credentials retained.
- In-flight scans must drain before Phase 2 cutover.
- Backups and migration-head snapshots are mandatory before any approved
  application.

## 11. Testing strategy

### 11.1 Environment

- Fresh disposable PostgreSQL 14 database.
- Create owner/migration/persistence/API roles manually with a trusted
  temporary admin.
- Apply real Alembic history from `0014` through Phase 1 revisions.
- Use separate connections per role; do not reuse the owner connection for
  role tests.
- PostgreSQL 17 evaluation is a separate environment; no skipped tests count.

### 11.2 Role and RLS tests

- `jd_api` SELECT allowed tables; no INSERT/UPDATE/DELETE/TRUNCATE/DDL.
- `jd_api` cannot alter/disable triggers/functions.
- `jd_api` cannot read other users' scans; admin context reads allowed per
  policy.
- `jd_persistence` can write required tables; cannot DDL, delete business rows,
  read unrelated domains, or modify roles.
- `jd_migration_owner` owns objects; `jd_migrator_login` only uses `SET ROLE`.
- `anon`/`authenticated` denied on all protected tables/functions.
- RLS policy recursion and query plans are inspected.

### 11.3 Service tests

- mTLS/JWT missing/expired/wrong issuer/audience/replayed `jti`.
- Secret rotation and connection validation.
- Request schema, bounded payloads, unknown fields.
- Deadline expiry before attempt, during result, at finalization.
- Write-time rejection and DB row assertions.
- Cancellation before persistence; persistence before cancellation; conflict.
- Idempotency in-progress, replay, hash mismatch, retention cleanup.
- Audit success/rejection/redaction and no forbidden metadata.
- Service restart recovery from DB state.
- Service unavailable returns `503`; no direct fallback.
- Concurrent scans and attempts.

### 11.4 Migration tests

- Fresh `0014` → `0015` → `0016` → `0017`.
- Role/ownership catalog assertions.
- Existing earlier `0013` recovery through `0014`.
- Downgrade fail-closed and no public grant restoration.
- No changes to non-Job-Discovery tables.

### 11.5 Regression tests

- Stage 1 DNS/IP pinning.
- H-01 FetchPolicy authority.
- H-02 per-hop rate limiting.
- Stage 3A budgets.
- Stage 3B network enforcement.
- Stage 3C ingestion limits.
- Stage 3D write-time/cancellation semantics.
- SQLite default-off behavior.
- W-02 static guard.
- ATS, support, profiles, admin, billing-adjacent and full backend suite.

## 12. Compatibility with existing domains

- Phase 1 makes no FastAPI route or engine changes.
- The existing shared owner-role engine continues for ATS, IT Support Copilot,
  profiles, admin and billing-adjacent services.
- The Job Discovery service is a separate process with separate credentials.
- A separate Job Discovery API engine/session for `jd_api` is introduced only
  in Phase 2 before cutover.
- No non-Job-Discovery migration, table ownership or grants are changed.
- Existing direct Job Discovery write paths remain behind feature flags and
  are not removed in Phase 1.
- SQLite remains development/test only.

## 13. Rollback plan

Phase 1:

- Keep legacy owner path and credentials.
- Keep service skeleton behind configuration.
- Revert additive schema only in disposable environments; production restore
  uses backup.
- Revert grants/RLS through reviewed migrations; never restore broad
  `PUBLIC`/anon/authenticated access.
- Remove service deployment without changing FastAPI route behavior.
- Preserve current migration head and backups.

Phase 2 (not started):

- Disable feature flag; drain in-flight scans.
- Roll back service deployment and restore legacy path.
- Restore grants only per approved runbook.
- Restore backups if schema/data rollback is required.

## 14. Unresolved decisions and recommendations

| Decision | Recommended option | Trade-off |
|---|---|---|
| Company/source write owner | Persistence service | Centralized audit/security; larger service scope |
| Scan reads | Direct `jd_api` read-only initially | Fewer service calls; separate JD engine/RLS complexity |
| Service auth | mTLS + short-lived JWT | Stronger assurance; certificate/JWT operations |
| Idempotency concurrency | `409 in_progress` with Retry-After | Avoids long blocking; clients must retry |
| Audit storage | New Job Discovery audit table + existing admin audit for admin actions | Clear audit boundary; two tables |
| Admin audit | Existing `admin_audit_events` | Reuses admin reporting; service needs INSERT grant |
| PostgreSQL 17 | Defer evaluation; PG14 write-time only | No immediate upgrade; no strict commit-time |
| Role provisioning | Operational secret-managed provisioning | No secrets in Alembic; extra ops step |
| RLS API context | Separate JD engine with `SET LOCAL app.user_id/app.is_admin` | Least privilege; connection/session discipline |
| Cutover | Feature flag, drain, revoke after proof | Safe but requires coordination |

## 15. Implementation order

1. Approve this detailed design and remaining technical choices.
2. Provision roles in disposable PostgreSQL.
3. Apply `0015` schema, `0016` RLS, `0017` grants.
4. Build service skeleton and health/auth.
5. Implement idempotency/audit foundations.
6. Build role, RLS, service and migration tests.
7. Validate existing FastAPI and all non-Job-Discovery domains unaffected.
8. Phase 1 acceptance review.
9. Only after separate approval: Phase 2 persistence cutover.

## 16. Phase 1 completion definition

Phase 1 is complete only when:

- all roles/grants/RLS are proven in disposable PostgreSQL;
- the service skeleton authenticates and health-checks;
- deadline/attempt/idempotency/audit schema is additive and verified;
- legacy direct paths remain operational;
- ATS, support, profiles, admin and billing-adjacent behavior is unchanged;
- no protected-write cutover has occurred;
- no Phase 2 or Stage 3E work has begun.

PHASE 1 DETAILED DESIGN READY FOR FINAL APPROVAL
