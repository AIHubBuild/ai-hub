# Job Discovery — Persistence Boundary Architecture

## Status

Approved architecture direction for Phase 1/2 planning. Formal product-owner
approval is recorded in
`docs/17_Job_Discovery_Phase_1_Architecture_Decisions.md`.

**Phase 0 only.** No persistence service, role change, migration, or
application behavior is implemented by this document. The existing
`0013`/`0014` guards, mandatory deadline context, catalog verification,
watchdog and cancellation/persistence winner semantics remain in place.

Canonical Phase 1 decisions, role/privilege matrices and implementation
checklists are recorded in
`docs/17_Job_Discovery_Phase_1_Architecture_Decisions.md`.

## Approved Phase 0 decisions

1. Retain the existing Stage 1, H-01, H-02 and Stage 3A–3C security work.
2. Narrow the Stage 3D claim to write-time enforcement and deadline
   defence-in-depth under a trusted application/database boundary.
3. Do not claim strict commit-time enforcement from migrations `0013` and
   `0014`.
4. Do not allow the FastAPI API role unrestricted direct writes to protected
   Job Discovery tables in the target architecture.
5. Introduce a dedicated persistence service that owns protected database
   credentials and transaction decisions.
6. Preserve explicit cancellation-versus-persistence winner semantics.
7. Keep SQLite as a development/test option only; PostgreSQL remains the
   intended production database.
8. Do not begin Stage 3E yet.

## 1. Decision

The target architecture introduces a dedicated Job Discovery persistence
service that owns protected database credentials and protected-table
transaction decisions.

The FastAPI application will not have unrestricted direct write access to:

- `job_postings`
- `job_scans`
- `job_scan_sources`

The existing control-plane and read APIs remain in the API service. The
persistence service owns scan creation, source-result persistence,
finalization, cancellation state transitions, deadline decisions, and
audit records for those operations.

The approved goals are:

- least-privilege runtime roles;
- no direct API-role writes to protected tables;
- no application-supplied deadline authority;
- one authoritative owner of scan/source transactions;
- explicit cancellation-versus-persistence winner semantics;
- a secure migration path from the current application/owner role model;
- compatibility with the existing FastAPI and SQLAlchemy stack.

## 2. Current and target boundaries

### Current

```text
FastAPI process
  DATABASE_URL = database owner role
        |
        +--> direct ORM/SQL writes to all protected tables
        +--> reset session timeouts
        +--> forge job_discovery.source_deadline_at
        +--> SET CONSTRAINTS
        +--> alter/disable triggers and functions
        |
        v
PostgreSQL (owner bypasses RLS)
  +--> user-data RLS protects anon/authenticated only
  +--> 0013/0014 write-time guards are defence-in-depth
```

Current consequence: the application process is the trust boundary. Strict
commit-time enforcement is not claimed.

### Target

```text
FastAPI API process
  API DB role: no protected-table DML
        |
        +--> authenticated internal persistence RPC/queue
        |
        v
Job Discovery persistence service
  Persistence DB role: limited DML, no DDL
  Trusted service owns:
    - scan/source transactions
    - deadline validation and commit decision
    - cancellation winner
    - audit records
        |
        v
PostgreSQL
  Migrator/owner role: schema, functions, triggers, grants
  API role: read-only/read-model access
  Persistence role: required DML only
  anon/authenticated: revoked, RLS-denied
```

## 3. Guarantees

### Write-time deadline

The persistence service rejects a protected write when the database clock has
reached the source or scan deadline, or when the scan is no longer running.
This is enforceable in the service transaction and is independent of the
FastAPI process's session settings.

### Commit-time deadline

Strict commit-time enforcement is provided only when the persistence service
owns the transaction and the database can enforce a total transaction deadline.

- PostgreSQL 17+ `transaction_timeout` may be used on service connections
  after independent testing.
- PostgreSQL 14 fallback timeouts remain best-effort unless replaced by a
  verified total-deadline mechanism.
- The service must not rely on FastAPI-supplied timeouts, elapsed time, or
  deadline fields.
- Physical WAL durability time is not claimed. The guarantee is at the
  database commit decision/validation boundary, not the final fsync instant.

If strict commit-time enforcement is required on PostgreSQL 14, the service
must use a proxy/connection boundary that can terminate or reject the
transaction at the deadline, or the Stage 3D scope must remain narrowed to
write-time enforcement.

## 4. Database roles and grants

Roles are provisioned by trusted database operations, not by the FastAPI
runtime.

| Role | Purpose | Allowed | Prohibited |
|---|---|---|---|
| `jd_migration_owner` | Schema owner and migration executor | DDL on Job Discovery schema, functions, triggers, policies, grants | Application login; routine runtime use |
| `jd_persistence` | Persistence service runtime | Required DML on protected tables; sequence use; execute approved persistence functions | DDL, role/grant changes, trigger/function alteration |
| `jd_api` | FastAPI runtime | Read-only read-model access; approved service calls; no protected-table DML | INSERT/UPDATE/DELETE on protected tables; DDL; trigger disablement |
| `anon`, `authenticated` | Supabase Data API | No access to protected tables | All protected-table access |

### Protected tables

- `companies`
- `company_career_sources`
- `job_postings`
- `job_scans`
- `job_scan_sources`

### Prohibited direct-write paths

For `jd_api`:

- no direct `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, or `COPY` into protected
  tables;
- no `ALTER TABLE` or trigger/function changes;
- no deadline-context or timeout manipulation that can affect persistence;
- no direct calls to persistence SQL that are not explicitly allowlisted.

For `jd_persistence`:

- no DDL;
- no schema ownership;
- no unrestricted access to unrelated domains;
- no ability to alter triggers, functions, or role memberships.

RLS remains enabled. Explicit policies are required for the read-only API
role and for the persistence role where direct DML is used. The migrator role
remains the only schema owner.

## 5. Persistence-service API

The internal API is private and versioned. Suggested surface:

```text
POST /internal/v1/scans
POST /internal/v1/scans/{scan_id}/sources/{source_id}/result
POST /internal/v1/scans/{scan_id}/sources/{source_id}/failure
POST /internal/v1/scans/{scan_id}/cancel
POST /internal/v1/scans/{scan_id}/finalize
GET  /internal/v1/scans/{scan_id}
```

Requirements:

- All mutating calls require an idempotency key.
- The service derives deadlines from database timestamps and server
  configuration. It never trusts an application-supplied deadline.
- Source result payloads are schema-validated and bounded before persistence.
- The service rechecks scan ownership and status under a row lock.
- The service returns terminal state and the winning persistence/cancellation
  outcome.
- The API never receives protected database credentials.

## 6. Authentication between FastAPI and the service

- Private network or Unix socket only.
- Mutual TLS, or a short-lived service JWT signed by a dedicated key.
- The API identity is distinct from user identity.
- User identity and verified-email status are carried in a signed request
  payload; the service validates the service identity and user assertion.
- Request IDs and idempotency keys are mandatory.
- No user access token is forwarded to the database.
- Service credentials for PostgreSQL are loaded from a secret manager and
  are unavailable to the FastAPI runtime.

## 7. Deadline ownership

The persistence service owns:

- scan start time and source start time;
- scan/source deadline calculation;
- database-clock checks;
- transaction timeout configuration;
- commit or rollback;
- timeout classification and terminal state.

The FastAPI process may request a scan but cannot provide or widen the
deadline. The service reads policy from server configuration and database
state.

## 8. Transaction and cancellation semantics

The service uses one serialized scan-row lock for state transitions.

- **Cancellation wins:** if the service acquires the scan lock before source
  persistence, it marks the scan cancelled and rejects pending source writes.
- **Persistence wins:** if a source result commits first, cancellation returns
  a conflict and cannot relabel the scan as cancelled. The final state reports
  completed or partial.
- **No mixed state:** successful postings/source-success records cannot exist
  under a cancelled terminal outcome.
- **Idempotency:** repeated source result/cancel requests return the same
  outcome rather than creating duplicate rows.
- **Deadline:** a source result arriving after the database deadline is
  rejected before any protected write.
- **Finalization:** terminal writes are owned by the service and are
  serialized with cancellation.

## 9. Audit logging

The service records, in the same transaction where practical:

- scan creation;
- source result accepted/rejected;
- deadline rejection;
- cancellation request and winner;
- finalization and terminal status;
- idempotency replay;
- service authentication failure;
- database/transaction failure.

Audit records contain identifiers, outcome codes, timestamps, request IDs and
safe duration/budget fields. They must not contain job descriptions, provider
payloads, tokens, credentials or raw error bodies.

Service logs use structured events and redact error text. Audit retention and
access follow the existing admin audit policy.

## 10. Failure handling and retries

- The service commits each source result atomically; partial postings and
  source-success rows cannot survive a rejected transaction.
- Idempotency keys prevent duplicate source persistence on retries.
- Ambiguous commit outcomes are resolved by reading the idempotency/outcome
  record before retrying.
- Transient database failures return a retryable service response; validation
  and deadline failures are terminal.
- A dead-letter path records repeated failures without exposing payloads.
- The API must not retry a source result indefinitely; it follows the
  service's retry classification.
- Health checks distinguish service availability from database readiness.

## 11. Migration strategy

### Preserve history

- Keep migrations `0013` and `0014` as defence-in-depth.
- Do not remove the mandatory context or catalog verification before the new
  persistence boundary is proven.
- `0014` remains the forward recovery path for environments that applied an
  earlier `0013` draft.

### Proposed phases

1. **Role provisioning**
   - Provision `jd_migration_owner`, `jd_persistence`, and `jd_api` out-of-band with
     trusted database operations.
   - Create explicit RLS policies and grants.
   - Do not revoke legacy access yet.
2. **Persistence service foundation**
   - Deploy the service with separate credentials.
   - Implement idempotent scan/source/cancel/finalize operations.
   - Exercise a shadow/feature-flagged path in non-production.
3. **Write-path cutover**
   - Route protected writes through the service.
   - Verify no API-role protected DML remains.
   - Keep a rollback path and backups.
4. **Privilege contraction**
   - Revoke API-role protected-table DML and DDL.
   - Revoke legacy persistence credentials.
   - Verify the service-only path under load and failure injection.
5. **Forward migrations**
   - Add role/policy/service schema migrations as needed.
   - Keep downgrade behavior fail-closed: removal of service/guard objects
     must prevent scan creation rather than silently restoring unguarded
     direct writes.

Environments with an earlier `0013` apply `0014` before the role/service
migrations. A rebuilt environment starts from the current migration head.

## 12. Testing strategy

### Role tests

- `jd_api` cannot INSERT/UPDATE/DELETE protected tables.
- `jd_api` cannot ALTER/DROP triggers/functions.
- `jd_api` cannot forge a deadline context that reaches protected tables.
- `jd_persistence` cannot DDL or alter guards.
- `jd_migration_owner` owns schema objects.
- anon/authenticated remain denied.

### Service tests

- Normal source persistence.
- Deadline rejection at source and scan boundaries.
- Commit-time enforcement on the supported PostgreSQL version.
- Timeout reset attempts, `SET CONSTRAINTS`, savepoints and repeated short
  statements against the service boundary.
- Cancellation before persistence.
- Persistence before cancellation; conflict response.
- Idempotent retries and ambiguous commit recovery.
- Concurrent scans with independent rows/deadlines.
- Missing/disabled guards fail closed.
- Audit records and redaction.
- Service authentication failures.
- Failure injection: database unavailable, service unavailable, duplicate
  result, late result, cancellation during persistence.

### Migration tests

- Fresh upgrade through roles, policies and `0013`/`0014`.
- Existing earlier `0013` recovery through `0014`.
- Downgrade fails closed.
- No API-role write ability after cutover.
- Full migration graph and offline SQL checks.

### Regression tests

- Stage 1 DNS/IP pinning.
- H-01 FetchPolicy authority.
- H-02 per-hop rate limiting.
- Stage 3A budgets.
- Stage 3B network enforcement.
- Stage 3C ingestion limits.
- Stage 3D write-time deadline and cancellation semantics.
- SQLite default-off configuration.
- W-02 static guard.
- Support, ATS and billing-adjacent backend tests.
- Full backend suite.

## 13. Local development and deployment

### Local

- Docker Compose PostgreSQL with separate migrator, persister and API roles.
- Persistence service container with its own credentials.
- API container with no protected-table write grants.
- SQLite remains a development/test convenience only. It cannot demonstrate
  strict commit-time enforcement and must not be used for production
  persistence acceptance.

### Deployment

- Persistence service on a private network, no public ingress.
- Secrets from a secret manager, never from the API environment.
- Database connection pools separated by role.
- Feature flag and rollback plan during cutover.
- Health/readiness checks for service and database.
- Metrics for deadline rejections, cancellation conflicts, idempotency
  replays, commit latency and service errors.

## 14. Implementation phases and complexity

| Phase | Scope | Complexity |
|---|---|---|
| Phase 0 | Documentation, scope narrowing, architecture approval | Complete |
| Phase 1 | Role model, RLS policies, service skeleton, internal authentication, migration design | Medium–high |
| Phase 2 | Persistence operations, deadline ownership, cancellation winner, audit, retries, cutover | High |
| Phase 3 | Privilege contraction, rollback validation, production readiness review | High |
| Phase 4 | Optional PostgreSQL 17 `transaction_timeout` adoption after independent testing | Medium |

## 15. Security properties and limitations

### Provided by the target architecture

- API role cannot directly write protected tables.
- API cannot reset persistence timeouts or forge deadline context.
- Persistence has one transaction/commit owner.
- Cancellation and persistence have one winner.
- Audit and retry behavior are centralized.
- Database schema ownership is separate from runtime credentials.

### Remaining limitations

- A compromised persistence service or its credentials remains critical.
- A database owner can alter schema, functions or triggers.
- PostgreSQL 14 lacks a total transaction timeout; strict commit-time
  enforcement requires PostgreSQL 17+ or a proxy/transaction boundary.
- Physical WAL durability-time enforcement is not claimed.
- Service availability becomes part of the persistence and deadline path.
- SQLite remains a weaker development/test mode.
- Admin maintenance writes require a trusted path and bounded context.
- Worker-process isolation and hard connector termination remain future
  Stage 3E work.

## 16. Phase 0 closeout

This document records the approved architecture and Phase 1/2 design only.
No persistence service, role change, migration or application behavior is
implemented by Phase 0.

The existing database guards remain in place. The current Stage 3D claim is
narrowed to write-time enforcement and defence-in-depth under the current
trusted application/database boundary.

Stage 3E is not started.
