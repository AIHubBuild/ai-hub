# Job Discovery — Phase 1 Architecture Decisions

## Status

**Formally approved by the product owner for Phase 1 preparation.**

This record authorises documentation updates and Phase 1 planning only. It
does not authorise production changes or implementation of Phase 1 or Phase 2.

No application code, migration, role, grant, deployment or production change
is implemented by this document.

## Approved decisions

The product owner has approved:

- the dedicated Job Discovery persistence service;
- separate `jd_api`, `jd_persistence`, `jd_migration_owner`, `anon` and
  `authenticated` roles;
- read-only API access initially, with service-mediated scan reads reviewed
  separately as the architecture matures;
- write-time deadline enforcement as the initial guarantee;
- PostgreSQL 14 compatibility during initial development, with PostgreSQL 17+
  timeout capabilities evaluated separately;
- fail-closed service unavailability with recoverable scan state and
  idempotent retries; no durable queue in the initial implementation;
- configurable 30-day idempotency retention;
- configurable 12-month audit retention, subject to GDPR and legal review;
- authoritative persistence-service cancellation decisions;
- drained cutover with rollback and removal of legacy direct writes only after
  all protected operations are proven on the new path;
- preservation of ATS, IT Support Copilot, user profile and billing
  functionality.

Stage 3E remains on hold.

## 1. Decisions

### 1.1 Company and source administration

All shared Job Discovery company and source mutations go through the
dedicated persistence service.

The persistence service owns:

- company creation and updates;
- career-source creation and updates;
- source approval, rejection and deactivation;
- source identity changes;
- stale-marking of postings when a source is disabled or rejected;
- audit records for those mutations.

The FastAPI API verifies the Supabase user JWT and administrator status before
calling the service. The service is a trusted internal caller but re-checks the
actor against `admin_users` and records the action in the admin audit ledger.

Administrative operations are soft state changes:

- companies use `is_active=false` rather than deletion;
- sources use `status='disabled'` or `status='rejected'` rather than deletion;
- historical scan/source records retain their foreign keys and snapshots;
- no hard delete of companies, sources, scans, source results or postings is
  allowed through the service API.

Existing direct API writes that must be removed:

- `POST /job-discovery/companies`
- `PATCH /job-discovery/companies/{id}`
- `POST /job-discovery/companies/{id}/sources`
- `PATCH /job-discovery/sources/{id}`
- `POST /job-discovery/sources/{id}/approve`
- `POST /job-discovery/sources/{id}/reject`
- `POST /job-discovery/sources/{id}/disable`
- direct `mark_source_postings_stale()` writes from those routes
- direct scan creation/result/cancel/finalization writes in
  `scans.py`
- direct ingestion and stale-marking writes in `ingestion.py`

### 1.2 Deadlines and guarantee

The initial Phase 2 contract is **write-time deadline enforcement**, not strict
commit-time enforcement.

- `job_scans` owns the scan deadline.
- `job_scan_source_attempts` owns each source attempt and its source deadline.
- The persistence service creates and modifies deadline records. FastAPI
  cannot create or modify them.
- Deadlines are bound by foreign keys to scan and source IDs.
- The service validates the attempt/scan under a row lock using
  `clock_timestamp()`.
- A result arriving after the attempt or scan deadline is rejected before any
  protected write.
- A service outage returns a retryable or fail-closed API response; FastAPI
  must not fall back to direct protected writes.
- Commit-time enforcement is not claimed. PostgreSQL 17 `transaction_timeout`
  may be evaluated later as defence-in-depth, but only after independent
  testing. Physical WAL durability-time enforcement is not claimed.
- PostgreSQL 14 remains supported during initial development. No immediate
  production database upgrade is required.
- Service unavailability fails closed; recoverable scan state remains in the
  database. The API uses safe idempotent retries. A durable queue is not part
  of the initial implementation and requires a separate operational review.
- Idempotency retention defaults to 30 configurable days.
- Audit retention defaults to 12 configurable months, subject to GDPR and
  legal review.

### 1.3 Cancellation and persistence

The authoritative cancellation state is stored in the database, not in an
in-process event.

The persistence service serializes attempt creation, result persistence,
cancellation and finalization with a scan-row lock.

- If cancellation acquires the lock first and no results are committed, the
  scan is cancelled and pending attempts are rejected.
- If a source result commits first, cancellation returns a conflict and cannot
  relabel the scan as cancelled.
- The API never writes protected terminal state directly.
- The in-process cancellation event may remain as a fast local hint during the
  transition, but it is not authoritative.

## 2. Final role and privilege matrix

Canonical runtime roles:

- `jd_api`
- `jd_persistence`
- `jd_migration_owner`
- `jd_migrator_login` (operational migration login; member of
  `jd_migration_owner`; not an application runtime role)
- `anon`
- `authenticated`

### 2.1 Role summary

| Role | SELECT | INSERT | UPDATE | DELETE | EXECUTE | DDL | RLS |
|---|---|---|---|---|---|---|---|
| `jd_api` | Authorised read tables/views, including own scan history | No | No | No | No direct protected-table functions | No | SELECT policies only |
| `jd_persistence` | Protected tables and auth dependencies | Protected tables and audit/service tables | Protected tables and service tables | No business deletes | Service procedures only, if any | No | Explicit persistence policies |
| `jd_migration_owner` | All Job Discovery objects | All | All | All | All | Yes | Owner bypass |
| `jd_migrator_login` | Only what its member role permits | Only migration DDL | Only migration DDL | Only migration DDL | Migration functions | Through `SET ROLE jd_migration_owner` | Owner semantics |
| `anon` | No | No | No | No | No | No | No policies |
| `authenticated` | No | No | No | No | No | No | No policies |

No runtime role may be the table owner. `jd_migration_owner` is `NOLOGIN`.
Migration code uses `jd_migrator_login` with `SET ROLE jd_migration_owner`.

### 2.2 Table ownership matrix

| Table | Owner | `jd_api` | `jd_persistence` | `anon` / `authenticated` |
|---|---|---|---|---|
| `companies` | `jd_migration_owner` | SELECT | SELECT/INSERT/UPDATE | No |
| `company_career_sources` | `jd_migration_owner` | SELECT | SELECT/INSERT/UPDATE | No |
| `job_postings` | `jd_migration_owner` | SELECT | SELECT/INSERT/UPDATE | No |
| `job_scans` | `jd_migration_owner` | SELECT own scans only | SELECT/INSERT/UPDATE | No |
| `job_scan_sources` | `jd_migration_owner` | SELECT own scan sources only | SELECT/INSERT/UPDATE | No |
| `job_scan_source_attempts` | `jd_migration_owner` | No | SELECT/INSERT/UPDATE | No |
| `job_scan_idempotency` | `jd_migration_owner` | No | SELECT/INSERT/UPDATE | No |
| `job_discovery_audit_events` | `jd_migration_owner` | No direct access | SELECT/INSERT | No |
| `admin_users` | existing owner | SELECT only | SELECT only | No |
| `admin_audit_events` | existing owner | No direct write | INSERT only | No |

No `DELETE` grant is given on Job Discovery business tables. Retention cleanup
is performed by an approved migration/maintenance role or a controlled
service operation, not by general runtime DML.

`jd_api` uses read-only views or base-table SELECT policies for companies,
sources and postings. It may initially read its own `job_scans` and
`job_scan_sources` history under ownership-scoped RLS policies. It does not
directly read attempt, idempotency or audit tables. Service-mediated scan reads
will be reviewed separately as the architecture matures.

### 2.3 Required RLS policies

- `jd_api`: SELECT policies on `companies`, `company_career_sources`,
  `job_postings`; ownership-scoped SELECT policies on `job_scans` and
  `job_scan_sources`; no policies on attempt, idempotency or audit tables.
- `jd_persistence`: explicit `USING (true)` and `WITH CHECK (true)` policies
  on tables it must read/write, scoped only to `jd_persistence`.
- `jd_migration_owner`: owner semantics; no runtime login.
- `anon`, `authenticated`: no policies; RLS denies.

The exact policy SQL is a Phase 1 deliverable. The persistence role must not
be the owner and must not receive blanket `BYPASSRLS`.

### 2.4 Legacy direct-write paths

The following are legacy and must be removed or rerouted in Phase 2:

- company/source service mutations in `backend/app/domains/job_discovery/service.py`;
- `mark_source_postings_stale()` and direct posting updates;
- `create_manual_scan()`, `_create_scan_with_sources()` and scan/source
  persistence in `backend/app/domains/job_discovery/scans.py`;
- ingestion and stale-marking in `backend/app/domains/job_discovery/ingestion.py`;
- `cancel_scan()` and finalization writes;
- direct API-role SQL/ORM access to any protected table.

## 3. Deadline state model

### Existing data

`job_scans` already has `started_at` and `finished_at`. Phase 1 adds, by
migration:

- `deadline_at timestamptz` — scan-level database deadline;
- `cancel_requested_at timestamptz` — request timestamp;
- `cancelled_at timestamptz` — winning cancellation timestamp.

Existing rows may have `deadline_at` null during migration; new service-created
scans require it.

### New attempt table

```text
job_scan_source_attempts
  id                    uuid primary key
  scan_id               uuid not null -> job_scans.id
  career_source_id      uuid not null -> company_career_sources.id
  attempt_no             integer not null
  status                text check:
                          running, succeeded, failed, skipped, cancelled
  started_at            timestamptz not null
  deadline_at           timestamptz not null
  finished_at           timestamptz null
  created_at            timestamptz not null
  unique (scan_id, career_source_id, attempt_no)
```

Only `jd_persistence` creates or changes attempts. An attempt is the binding
of a scan, source, start time and source deadline. FastAPI receives the
attempt ID and deadline from the service but cannot create or widen either.

### New idempotency table

```text
job_scan_idempotency
  id                    uuid primary key
  operation             text not null
  idempotency_key       text not null
  scan_id               uuid null
  attempt_id            uuid null
  request_hash          text not null
  response_status       integer null
  response_body         jsonb null
  created_at            timestamptz not null
  expires_at            timestamptz not null
  unique (operation, idempotency_key)
```

The key scope, payload-hash conflict behavior and replay policy are Phase 1
technical decisions. The approved retention default is 30 configurable days.
A reused key with a different payload hash is rejected by default.

### New audit table

```text
job_discovery_audit_events
  id                    uuid primary key
  actor_user_id         uuid null
  actor_kind            text not null
  action                text not null
  target_type           text not null
  target_id             uuid null
  scan_id               uuid null
  source_id             uuid null
  attempt_id            uuid null
  request_id            text not null
  outcome               text not null
  metadata              jsonb null
  created_at            timestamptz not null
```

Metadata must not contain postings, descriptions, tokens, credentials or raw
provider payloads. The approved audit retention default is 12 configurable
months, subject to GDPR and legal review.

## 4. Persistence-service API contract

All endpoints are private, versioned and authenticated.

### Scan lifecycle

```text
POST /internal/v1/scans
  body: user_id, scope_company_id?, scope_source_id?, idempotency_key, request_id
  response: scan_id, status, deadline_at, selected sources

POST /internal/v1/scans/{scan_id}/sources/{source_id}/attempt
  body: idempotency_key, request_id
  response: attempt_id, started_at, deadline_at, status

POST /internal/v1/scans/{scan_id}/attempts/{attempt_id}/result
  body: normalized postings, complete flag, safe stats, idempotency_key,
        request_id
  response: outcome, source status, committed posting counts

POST /internal/v1/scans/{scan_id}/attempts/{attempt_id}/failure
  body: safe error code/message, http_status?, idempotency_key, request_id
  response: outcome

POST /internal/v1/scans/{scan_id}/cancel
  body: user_id, reason?, idempotency_key, request_id
  response: cancelled | persistence_committed | terminal | not_found

POST /internal/v1/scans/{scan_id}/finalize
  body: idempotency_key, request_id
  response: terminal scan state

GET /internal/v1/scans/{scan_id}
```

### Company/source administration

```text
POST /internal/v1/companies
PATCH /internal/v1/companies/{company_id}
POST /internal/v1/companies/{company_id}/sources
PATCH /internal/v1/sources/{source_id}
POST /internal/v1/sources/{source_id}/approve
POST /internal/v1/sources/{source_id}/reject
POST /internal/v1/sources/{source_id}/disable
```

Each admin mutation carries the signed actor identity and request ID; the
service verifies the actor against `admin_users` and writes the admin audit
entry in the same transaction.

### HTTP responses

- `200/201` — success.
- `400` — malformed request.
- `401/403` — service/auth/admin failure.
- `404` — missing or not-owned resource.
- `409` — terminal, persistence-committed cancellation, duplicate conflict,
  deadline already expired, or incompatible idempotency replay.
- `422` — payload validation failure.
- `503` — persistence service unavailable; no direct DB fallback.

## 5. Authentication and service identity

- FastAPI terminates user auth and verifies the Supabase JWT and admin status.
- FastAPI calls the persistence service over a private network or Unix socket.
- Required authentication is mutual TLS, with a short-lived service JWT as a
  second factor if the deployment supports it.
- Service JWT requirements: fixed issuer, audience, short TTL, key rotation,
  no user tokens, no credentials in logs.
- The signed request carries user ID, verified-email status, admin status and
  request ID. The service treats the FastAPI service as trusted but re-checks
  admin state in the database for admin mutations.
- Replay protection is based on request IDs, idempotency keys and TTL.
- The service’s PostgreSQL credentials are loaded from a secret manager and
  are not present in FastAPI configuration.

## 6. Deadline transaction semantics

- The service starts an attempt in a database transaction and stores the
  attempt deadline.
- Before each protected write/result commit, it locks the scan/attempt and
  checks `clock_timestamp()` against both deadlines.
- Cancellation, attempt start, result persistence and finalization all use the
  same scan row lock.
- The result transaction is committed only if the scan is running, the attempt
  is running, the deadline has not passed, and cancellation has not won.
- Service outage:
  - API returns `503` and does not write protected tables.
  - Existing scans/attempts remain database state for recovery.
  - The service recovers by reading attempts/idempotency/terminal state; it
  never relies on an in-process event for the final decision.
  - Expired running attempts are failed/skipped by the service recovery path.
- Guarantee: write-time enforcement. Commit-time is not claimed unless a later,
  tested total-transaction mechanism is approved.

## 7. Cancellation and persistence state model

Authoritative fields:

- `job_scans.status`: running/completed/completed_with_errors/failed.
- `job_scans.error_summary`: existing terminal reason text.
- `job_scans.cancel_requested_at`: request recorded.
- `job_scans.cancelled_at`: winning cancellation.
- attempt status: running/succeeded/failed/skipped/cancelled.

Rules:

1. Service locks scan row.
2. If any source success/posting result is already committed, cancellation
   returns `409 persistence_committed`, does not mark cancelled, and records an
   audit outcome.
3. If no result is committed, cancellation sets the terminal cancelled state,
   marks running attempts cancelled and rejects future result writes.
4. Result persistence locks the same scan row; if cancellation won, it is
   rejected before any protected write.
5. Idempotent cancellation replays the prior response for the same key.
6. Restart recovery reads database state; an API process event is never the
   source of truth.

## 8. Migration sequence

Existing:

- `0013` — write-time guards.
- `0014` — forward guard/timeout revision.

Proposed, not implemented:

1. **Operational role provisioning**
   - Create `jd_migration_owner` (NOLOGIN), `jd_migrator_login`,
     `jd_persistence`, `jd_api`.
   - Provision passwords only through the secret manager.
   - Establish role membership and `SET ROLE` policy.
2. **`0015_job_discovery_persistence_schema`**
   - Add scan deadline/cancellation columns.
   - Create attempt, idempotency and audit tables.
   - Add constraints/indexes.
3. **`0016_job_discovery_persistence_rls`**
   - Enable/force RLS on new tables.
   - Create persistence and API policies.
   - Revoke public/anon/authenticated.
4. **`0017_job_discovery_runtime_grants`**
   - Grant API read-only privileges.
   - Grant persistence DML and required audit/admin SELECT/INSERT.
   - No runtime DDL.
5. **`0018_job_discovery_persistence_cutover`**
   - After validated service cutover, revoke legacy API protected DML.
   - Keep `0013`/`0014` guards.
   - Downgrade must fail closed rather than restore broad access.

Role creation and ownership transfer may require a trusted operational
database administrator; they must not be automated by the FastAPI runtime.

## 9. Migration behavior with existing functionality

- Phase 1 keeps the current direct path available behind a feature flag.
- Phase 2 routes new scan/company/source mutations through the service.
- In-flight scans created by the old path are allowed to drain; no new old-path
  scans are created after cutover.
- Company/source historical rows are not deleted; soft deactivation preserves
  references.
- Read APIs continue through the API role/read views or service; no direct API
  protected DML.
- Rollback retains the old path and credentials until the service path is
  verified; after revocation, rollback requires the approved restore runbook.

## 10. Security acceptance criteria

Phase 1 acceptance:

- Formal product-owner approval is recorded.
- Role matrix and RLS policies are installed and tested in disposable
  PostgreSQL.
- `jd_api` cannot INSERT/UPDATE/DELETE protected tables.
- `jd_api` cannot ALTER/DROP triggers or functions.
- `anon`/`authenticated` remain denied.
- `jd_persistence` cannot DDL or access unrelated domains.
- Service auth/key validation works.
- Schema additions apply cleanly from `0014`.
- PostgreSQL 14 compatibility is retained.
- Service skeleton uses fail-closed behavior and no protected-write cutover.
- No behavior cutover yet.

Phase 2 acceptance:

- All protected writes are service-owned.
- `jd_api` has no protected-table DML.
- Deadline/attempt rows are DB-owned and cannot be supplied by FastAPI.
- Cancellation/persistence winner is correct under concurrency.
- Idempotency prevents duplicate postings/source-success rows.
- No direct SQL/ORM/timeout-reset path can modify protected tables through the
  API role.
- Missing/disabled guards fail closed.
- Migration from earlier `0013` via `0014` and new revisions succeeds.
- Full regression suite and disposable PostgreSQL tests pass.
- Audit records are complete and redacted; 30-day idempotency and 12-month
  audit defaults are configurable.
- PostgreSQL 14 compatibility is maintained; no immediate PG17 requirement.
- No durable queue is introduced in the initial implementation.

## 11. Phase 1 implementation checklist

Detailed planning, role SQL, file structure, API contract, migration sequence,
tests and rollback steps are in
`docs/18_Job_Discovery_Phase_1_Implementation_Plan.md`.

- [x] Formal product-owner approval recorded.
- [ ] Provision roles out-of-band and verify `SET ROLE` policy.
- [ ] Write exact grant/RLS DDL for `jd_api`, `jd_persistence`,
  `jd_migration_owner`, `anon`, `authenticated`.
- [ ] Add schema migrations for scan deadlines, attempts, idempotency and
  audit.
- [ ] Add service skeleton, API contract, TLS/JWT auth and secret loading.
- [ ] Add idempotency and audit persistence.
- [ ] Add disposable-PostgreSQL role tests and migration tests.
- [ ] Add direct API-role DML/DDL denial tests.
- [ ] Keep current protected write path behind a feature flag.
- [ ] Confirm no application behavior changes in Phase 1.

## 12. Phase 2 implementation checklist

- [ ] Implement service scan/company/source/cancel/finalize operations.
- [ ] Move all protected writes from FastAPI to the service.
- [ ] Route admin company/source mutations and stale-marking through service.
- [ ] Implement service-owned deadlines and source attempts.
- [ ] Implement idempotency replay/conflict and restart recovery.
- [ ] Implement cancellation/persistence serialization and conflict responses.
- [ ] Add audit events for all state changes and failures.
- [ ] Run shadow/drain cutover and verify no API-role protected DML.
- [ ] Revoke legacy API/owner runtime write access.
- [ ] Run full regression, disposable PG14/PG17, concurrency and failure tests.
- [ ] Document rollback and recovery.

## 13. Remaining technical questions

These are implementation investigations, not unresolved product decisions:

1. Exact RLS policy SQL and ownership-scoped user context for `jd_api` scan
   reads.
2. Exact idempotency key scope, payload canonicalization, TTL cleanup job and
   replay response rules.
3. Admin audit storage choice between `admin_audit_events` and a
   Job Discovery-specific audit table, including retention enforcement.
4. Service authentication implementation choice between mutual TLS and
   short-lived service JWT, including rotation, replay defense and clock skew.
5. Exact source-attempt creation protocol and retry behavior when FastAPI
   crashes between attempt creation and result submission.
6. Concrete DDL and ownership-transfer migration sequencing, including
   operational role provisioning.
7. Service-unavailable API status/retry contract and operational alerting.
8. PostgreSQL 17 `transaction_timeout` evaluation plan; PostgreSQL 14 remains
   the initial compatibility target.
9. Cutover/rollback runbook details for in-flight scans and legacy path
   removal.
10. Service-mediated scan-read evaluation and migration.

## 14. Remaining risks

- Persistence-service compromise remains a high-impact trust boundary.
- A database owner can still alter schema/functions/triggers.
- PostgreSQL 14 cannot provide a total transaction timeout.
- PostgreSQL 17 behavior is untested in the current environment.
- Service availability becomes part of Job Discovery persistence.
- Admin company/source migration is not yet implemented.
- The current direct paths remain until Phase 2 cutover.
- SQLite remains development/test only.
- Audit/idempotency retention requires operational cleanup and legal review.
- Stage 3E is not started.

ARCHITECTURE APPROVED — READY FOR PHASE 1 IMPLEMENTATION PLANNING
