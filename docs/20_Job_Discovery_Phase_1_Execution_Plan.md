# Job Discovery — Phase 1 Execution Plan

## Status

Planning only. No application code, migration, role, grant, deployment or
production change is implemented by this document.

This plan incorporates the approved service-mediated scan-read decision. Where
`docs/19_Job_Discovery_Phase_1_Detailed_Design.md` describes direct `jd_api`
scan reads, this document supersedes that portion.

## 1. Phase 1 goal

Build and prove the Job Discovery persistence boundary foundations without
moving live protected writes or reads out of the existing FastAPI path.

At Phase 1 completion:

- isolated roles exist and are tested in disposable PostgreSQL;
- `jd_api` has no protected scan-table access;
- the persistence service skeleton starts and authenticates callers;
- service-mediated scan reads exist and are tested against verified user JWT
  identity;
- deadline/attempt/idempotency/audit foundations exist;
- JWKS caching, key rotation and clock-skew handling work;
- read pagination/rate limits/admin audit work;
- migrations `0015`–`0017` upgrade/downgrade safely;
- the legacy FastAPI path remains operational;
- no production, Phase 2 or Stage 3E work begins.

## 2. Stage overview

| Stage | Name | Independently testable outcome |
|---|---|---|
| 0 | Freeze and harness | Approved design frozen; disposable PG harness ready |
| 1 | Roles and ownership | Isolated roles and `SET ROLE` migration control proven |
| 2 | Schema `0015` | Deadline/attempt/idempotency/audit schema applies additively |
| 3 | RLS/grants `0016`–`0017` | Direct writes denied; service access proven |
| 4 | Service skeleton | Service starts, authenticates, health-checks |
| 5 | User identity/JWKS | User JWT identity and admin verification proven |
| 6 | Service read API | Scan reads isolated, paginated, rate-limited, audited |
| 7 | Idempotency/audit foundations | Contracts/schema tested without protected writes |
| 8 | Legacy/rollback gate | Existing path and migration rollback proven |

---

## Stage 0 — Freeze architecture and test harness

### Objective

Freeze the approved read-isolation and role decisions and prepare a repeatable
disposable PostgreSQL test environment.

### Scope

- No production connection.
- No application behavior change.
- No migration execution outside disposable PostgreSQL.

### Files/modules expected

```text
docs/20_Job_Discovery_Phase_1_Execution_Plan.md
docs/19_Job_Discovery_Phase_1_Detailed_Design.md       # link/supersession note
backend/ops/job_discovery_phase1_roles.sql             # operational SQL
backend/tests/job_discovery_pg_harness.py              # planned harness
```

### Database changes

None in production. The disposable harness creates a database and the required
roles from the approved SQL.

### Security controls

- No production credentials.
- Roles created only in disposable PostgreSQL.
- Migration login is `NOINHERIT` and uses `SET ROLE`.
- Test harness must not use the application owner for role tests.

### Tests and acceptance

- Disposable PostgreSQL 14 starts.
- Role SQL applies cleanly.
- `jd_migrator_login` cannot inherit owner rights without `SET ROLE`.
- `SET ROLE jd_migration_owner` works for migrations.
- `jd_api`, `jd_persistence`, `anon`, `authenticated` exist/behave as
  intended.
- No test is counted as passed if skipped due missing environment.

### Rollback

Drop the disposable database and roles; no application state changes.

### Dependencies and risks

- Depends on approval of this execution plan.
- Risk: operational role provisioning needs database-admin access outside the
  application.

---

## Stage 1 — Role separation and ownership preparation

### Objective

Provision runtime roles and prove least-privilege boundaries before any
migration or service code.

### Files/modules expected

```text
backend/ops/job_discovery_phase1_roles.sql
backend/tests/test_job_discovery_roles.py
```

### Database changes

- Create `jd_migration_owner`, `jd_migrator_login`, `jd_persistence`,
  `jd_api`.
- Grant `CONNECT` and `USAGE`.
- Do not transfer existing table ownership in Phase 1.
- Do not revoke legacy application access.
- Add scoped revokes for `anon`/`authenticated` on Job Discovery objects only.

### Security controls

- `jd_migrator_login NOINHERIT`; migrations require explicit `SET ROLE`.
- Runtime roles have no DDL, ownership or `BYPASSRLS`.
- `jd_api` has no scan-table ownership or grants yet.
- Credentials are secret-manager values, never repository content.

### Tests and acceptance

- Catalog assertions for role attributes and memberships.
- `jd_api` cannot DDL, create roles, or manage grants.
- `jd_migration_owner` is `NOLOGIN`.
- `jd_migrator_login` can `SET ROLE` but does not auto-inherit owner rights.
- Existing FastAPI owner path remains untouched.
- All tests execute; no skipped PG tests counted.

### Rollback

Drop new roles only after revoking their objects; preserve the current owner
role and application path. Do not remove the current owner credentials.

### Dependencies and risks

- Depends on Stage 0 harness.
- Risk: `ALTER DEFAULT PRIVILEGES` and existing objects may need explicit
  review.
- Risk: current application role identity may vary by environment; record it
  before any future ownership transfer.

---

## Stage 2 — Migration `0015` additive schema

### Objective

Add persistence-service schema without changing any existing application
behavior.

### Files/modules expected

```text
backend/alembic/versions/0015_job_discovery_persistence_schema.py
backend/app/models/job_discovery.py                   # new model mappings
backend/tests/test_job_discovery_persistence_schema.py
```

### Database changes

- `job_scans`: `deadline_at`, `cancel_requested_at`, `cancelled_at`.
- `job_scan_source_attempts`.
- `job_scan_idempotency`.
- `job_discovery_audit_events`.
- Indexes and constraints from the detailed design.
- No ownership transfer, no RLS changes, no legacy grant revocation.

### Security controls

- Tables are additive-only.
- No service writes yet.
- New objects remain owned by the existing migration owner in Phase 1.
- Existing `0013`/`0014` guards remain unchanged.

### Tests and acceptance

- Upgrade from `0014` creates exactly the expected columns/tables/indexes.
- Inserting into new tables works under the disposable owner.
- Existing Job Discovery tables and legacy direct writes still work.
- Downgrade removes only new objects and does not touch existing business
  columns/tables.
- Migration graph remains a single head; no unrelated migration changes.
- Tests execute against disposable PostgreSQL 14.

### Rollback

- Downgrade `0015` in disposable DB.
- For any non-disposable environment, restore pre-migration backup; do not
  manually drop partial tables.
- No application rollback required because behavior did not change.

### Dependencies and risks

- Depends on Stage 1 roles.
- Risk: dropping the new tables on downgrade loses audit/idempotency history;
  acceptable only in disposable environments or backup restore.
- Risk: existing owner must be able to create new tables; verify before
  migration.

---

## Stage 3 — RLS and runtime grants `0016`–`0017`

### Objective

Enforce least-privilege reads/writes for new roles while preserving the
legacy FastAPI write path.

### Files/modules expected

```text
backend/alembic/versions/0016_job_discovery_persistence_rls.py
backend/alembic/versions/0017_job_discovery_runtime_grants.py
backend/tests/test_job_discovery_rls.py
backend/tests/test_job_discovery_migration_grants.py
```

### Database changes

- Enable RLS on new tables.
- Add persistence-service policies.
- Add `jd_api` public-read policies only:
  - `companies`
  - `company_career_sources`
  - `job_postings`
- **No `jd_api` policies or grants for `job_scans` or `job_scan_sources`.**
- Grant `jd_persistence` required DML and trigger function execute.
- Grant `jd_persistence` SELECT `admin_users` and INSERT
  `admin_audit_events` for service-only admin verification/audit.
- No ownership transfer.
- No legacy DML revocation.

### Security controls

- `jd_api` cannot read scan tables.
- No user identity GUC for direct scan reads.
- Service-mediated scan reads are the only user scan path in the target.
- RLS policies for persistence are role-scoped and no `BYPASSRLS`.
- `anon`/`authenticated` remain denied.
- Scoped revokes only; no global public schema revoke.

### Tests and acceptance

- `jd_api` can read companies/sources/postings.
- `jd_api` cannot SELECT/INSERT/UPDATE/DELETE any scan/source/attempt/
  idempotency/audit table.
- `jd_api` cannot DDL or alter triggers/functions.
- `jd_persistence` can perform required DML; cannot DDL/delete business rows.
- `anon`/`authenticated` are denied.
- Legacy owner path still reads/writes Job Discovery.
- RLS policy catalog assertions match exact names/tables/roles.
- No skipped PG tests counted.

### Rollback

- `0017` downgrade revokes only new role grants.
- `0016` downgrade drops new policies but does not disable existing RLS or
  restore broad access.
- Legacy owner path remains functional.
- No down-migration restores `PUBLIC`/anon/authenticated access.

### Dependencies and risks

- Depends on `0015`.
- Risk: policy SQL must be reviewed for PostgreSQL 14 behavior and recursion.
- Risk: ownership/RLS changes could affect legacy reads if not left additive;
  test legacy path explicitly.

---

## Stage 4 — Persistence-service skeleton, authentication and health

### Objective

Start a separately deployable service with service authentication and health
checks, without moving protected writes or reads into production routes.

### Files/modules expected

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
backend/tests/test_job_discovery_persistence_auth.py
backend/tests/test_job_discovery_persistence_health.py
```

### Database changes

None beyond Stages 2–3. Service connects as `jd_persistence`; no DDL.

### Security controls

- mTLS required.
- Exact certificate URI/DNS identity allowlist.
- Short-lived service JWT with issuer, audience, expiry, scope and `jti`.
- JWKS/user-token validation is implemented in Stage 5.
- Secrets from a secret manager.
- Health fails if DB role, guard catalogs, migration head or auth keys are
  invalid.

### Tests and acceptance

- Service starts with valid mTLS/JWT config.
- Missing/invalid certificate rejected.
- Missing/expired/wrong-audience/wrong-issuer JWT rejected.
- Replayed `jti` rejected.
- Health live/ready correct.
- Service cannot connect as the migration owner.
- No route behavior changes in FastAPI.
- Tests execute against disposable PG.

### Rollback

Remove service deployment/configuration; FastAPI remains unchanged. No DB
rollback needed.

### Dependencies and risks

- Depends on Stages 1–3.
- Risk: certificate/JWT operation complexity; document local certificate
  generation without production credentials.
- Risk: readiness checks must not expose secrets.

---

## Stage 5 — User identity, JWKS and admin authorisation

### Objective

Prove independent user identity validation, JWKS caching/rotation, clock-skew
handling and admin authorization for service reads.

### Files/modules expected

```text
backend/job_discovery_persistence/auth.py
backend/job_discovery_persistence/config.py
backend/tests/test_job_discovery_persistence_user_identity.py
backend/tests/test_job_discovery_persistence_jwks.py
```

### Database changes

None.

### Security controls

- Service validates the original Supabase user JWT against JWKS.
- Issuer, audience, signature, expiry and `email_verified` checked.
- `user_id` is derived from token `sub`; no caller-supplied actor ID is trusted.
- Admin status is checked in `admin_users`.
- JWKS cache has TTL, bounded refresh and rotation support.
- Clock skew is bounded (recommended 30 seconds).
- No direct DB fallback if JWKS validation fails.

### Tests and acceptance

- Valid user token yields only that user's identity.
- Expired, wrong-audience, wrong-issuer, invalid-signature tokens rejected.
- Unknown `kid` triggers JWKS refresh within bounds; refresh failure fails
  closed.
- Clock-skew window accepts normal skew, rejects beyond limit.
- Admin token is checked against active `admin_users`; inactive admin denied.
- Service JWT alone cannot impersonate a user for scan reads.
- No scanner table access via `jd_api`.
- Tests execute with local JWKS fixtures, not production Supabase.

### Rollback

No database changes; disable service read endpoints/return to legacy read
path only if the service is not yet cut over.

### Dependencies and risks

- Depends on Stage 4.
- Risk: local JWKS setup and key rotation tests must not contact live Supabase.
- Risk: JWKS provider availability affects read path; fail-closed behavior
  required.

---

## Stage 6 — Service-mediated scan read API

### Objective

Implement authenticated, user-isolated, admin-audited scan reads in the
service without switching FastAPI routes.

### Files/modules expected

```text
backend/job_discovery_persistence/api.py
backend/job_discovery_persistence/schemas.py
backend/job_discovery_persistence/service.py
backend/job_discovery_persistence/repository.py
backend/job_discovery_persistence/audit.py
backend/job_discovery_persistence/errors.py
backend/tests/test_job_discovery_persistence_reads.py
backend/tests/test_job_discovery_persistence_read_isolation.py
backend/tests/test_job_discovery_persistence_read_admin.py
backend/tests/test_job_discovery_persistence_pagination.py
backend/tests/test_job_discovery_persistence_rate_limit.py
```

### Database changes

No new tables. Add read indexes only if approved, such as:

```sql
CREATE INDEX ix_job_scans_user_created_id
  ON job_scans (initiated_by_user_id, created_at DESC, id DESC);

CREATE INDEX ix_job_scan_sources_scan_status
  ON job_scan_sources (scan_id, status);
```

Index migration must be additive and reviewed separately.

### Security controls

- Read SQL filters by verified token `sub`.
- Cross-user scan ID returns `404`.
- Admin reads require active admin check and are audited.
- No `app.user_id` or `app.is_admin` scan policies for `jd_api`.
- Pagination is opaque, bounded and deterministic.
- Rate limits per user/admin and aggregate service/IP.
- No sensitive content in logs.
- Service failure returns `503`; no direct fallback.

### Tests and acceptance

- User A sees only User A scans/sources.
- User B sees only User B scans/sources.
- User A requesting User B scan gets `404`.
- Admin sees permitted scans only after DB admin check.
- Pagination cursor is stable; filters validate; max page size enforced.
- Rate limits return `429` with `Retry-After`.
- Invalid/expired user JWT gets `401`; admin mismatch `403`.
- All read attempts produce safe structured logs; admin reads audited.
- No direct scan-table access as `jd_api`.
- Tests execute against disposable PostgreSQL; skipped counts zero.

### Rollback

Disable the service read endpoints; FastAPI remains on legacy read path; no
database rollback.

### Dependencies and risks

- Depends on Stages 4–5.
- Risk: service availability becomes read dependency; no fallback by design.
- Risk: pagination and filters can create query-plan issues; use indexes and
  `EXPLAIN`.
- Risk: audit volume; log user self-reads and persist admin/security events.

---

## Stage 7 — Idempotency and audit foundations

### Objective

Complete the service idempotency and audit contracts without implementing
protected writes.

### Files/modules expected

```text
backend/job_discovery_persistence/idempotency.py
backend/job_discovery_persistence/audit.py
backend/tests/test_job_discovery_idempotency.py
backend/tests/test_job_discovery_audit.py
```

### Database changes

Use tables from `0015`; add indexes if required. No protected writes.

### Security controls

- Key length/character validation.
- Canonical JSON hashing.
- Unique `(operation, idempotency_key)`.
- In-progress/replay/conflict/TTL behavior.
- Audit append-only runtime access.
- No update/delete by service.
- Cleanup by owner/maintenance role only.

### Tests and acceptance

- Canonical hash identical for equivalent payloads.
- Hash changes for material payload changes.
- In-progress duplicate returns `409`; completed replay returns stored result;
  mismatched payload returns `409`.
- 5xx retry behavior is safe.
- 30-day expiry/cleanup behavior tested in disposable DB.
- Audit insert/read works; update/delete denied to service/API.
- Redaction and metadata allowlist verified.
- Tests execute; no skipped PG tests.

### Rollback

Drop new tables only in disposable DB; no application behavior change.

### Dependencies and risks

- Depends on Stage 2 schema.
- Risk: idempotency response-body retention may contain sensitive errors; use
  safe envelope only.
- Risk: retention cleanup requires maintenance access outside runtime.

---

## Stage 8 — Legacy-path regression and rollback gate

### Objective

Prove Phase 1 migrations, roles and service additions do not break the current
FastAPI Job Discovery write path or other domains, and that rollback is safe.

### Files/modules expected

```text
backend/tests/test_job_discovery_legacy_compat.py
backend/tests/test_job_discovery_migration_rollback.py
backend/tests/test_job_discovery_phase1_gate.py
```

### Database changes

No new Phase 1 production changes. Tests exercise:
- `0014` → `0015` → `0016` → `0017`;
- downgrade in disposable DB;
- legacy owner path read/write;
- role denial and no broad-restore assertions.

### Security controls

- Legacy path remains owner-based and operational.
- New roles remain least-privilege.
- Down-migrations do not restore anon/authenticated access.
- No migration runs against production.
- Migration user uses `SET ROLE` only.

### Tests and acceptance

- Existing FastAPI create/update/cancel/scan behavior unchanged.
- Existing owner read/write works after Phase 1 migrations.
- ATS, IT Support Copilot, profiles, admin and billing-adjacent suites pass.
- Upgrade/downgrade catalog assertions pass.
- Partial failure/restart scenario is covered in disposable DB.
- `jd_api` direct protected DML/scan read denied.
- Phase 1 gate fails if PostgreSQL tests are skipped.
- Full existing backend suite passes.

### Rollback

- Phase 1 rollback: downgrade `0017`/`0016`/`0015` in disposable DB; no legacy
  credentials revoked; restore backup for any non-disposable partial failure.
- Keep `0013`/`0014` guards in all cases.
- No production rollback under this task.

### Dependencies and risks

- Depends on all earlier stages.
- Risk: FastAPI owner role depends on environment-specific owner; test the
  actual configured role.
- Risk: downgrade data loss for new audit/idempotency data; backup required.
- Risk: full regression suite duration; run exact commands and preserve output.

## 3. Phase 1 exit criteria

- Roles, ownership and grants validated in disposable PostgreSQL.
- `jd_api` has no scan-table access or user identity GUC.
- `jd_persistence` least-privilege DML validated.
- Service skeleton starts with mTLS/JWT/JWKS/admin checks.
- Service-mediated scan reads are isolated, paginated, rate-limited and
  audited.
- Idempotency/audit foundations tested without protected writes.
- Migration `0014`→`0015`→`0016`→`0017` upgrade/downgrade tested.
- Legacy FastAPI path and all other domains remain behaviorally unchanged.
- No PG test is skipped/counted as passed in the Phase 1 gate.
- No Phase 2, production migration/deployment or Stage 3E work begins.

## 4. Phase 2 boundary

Not started in this plan. Phase 2 will:

- cut FastAPI scan reads and protected writes to the service;
- implement source-result, cancellation and finalization operations;
- move company/source administration;
- revoke legacy protected DML;
- apply `0018` cutover;
- prove direct API writes impossible;
- execute controlled drain/rollback.

## 5. Remaining risks

- Compromised FastAPI can steal user tokens visible to it; independent JWT
  validation prevents forged arbitrary user identity but not token theft.
- Service/JWKS availability becomes a scan-read dependency.
- PostgreSQL 14 has no total transaction timeout; write-time only.
- Migration downgrade can lose new audit/idempotency data; backup required.
- Role ownership transfer and legacy revocation remain Phase 2.
- Rate/pagination thresholds need capacity validation.
- Audit/GDPR retention requires legal/operational approval.
- No Phase 1 code, migrations or tests exist yet; execution evidence must come
  from implementation.

PHASE 1 EXECUTION PLAN READY FOR IMPLEMENTATION AUTHORISATION
