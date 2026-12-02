# Job Discovery — Dedicated Schema Migration Design

## Status

**Design only. Proposed. Corrected after independent review. Not approved for implementation.**

This document defines a production-conscious, reversible migration design for
moving the five protected Job Discovery tables from `public` to
`job_discovery` in the existing AI Hub Assist PostgreSQL database.

No executable migration SQL, application code, role change, database change,
Supabase change, deployment or commit is included. All operation descriptions
are design-level; they are not a migration artifact.

The design now preserves the previously approved service-mediated read/write
architecture. FastAPI has **no direct database access** to the five protected
Job Discovery tables.

## 1. Architecture Decision Record

### ADR-022: Dedicated schema with service-mediated access and hardened roles

**Status:** Proposed

**Date:** 2026-11-30

**Context**

- Job Discovery currently uses five tables in `public`, created by migrations
  `0012`–`0014`.
- The current FastAPI application uses the database owner role and no explicit
  Job Discovery search path.
- Stage 1 role provisioning already removes runtime public-schema CREATE.
- The independent POC review found that the POC used ad-hoc roles, not the
  Stage 1 hardened roles, and that direct FastAPI access to protected tables is
  inconsistent with the approved persistence-service architecture.
- The POC proved schema movement, rollback, RLS and search-path resolution are
  technically feasible, but it did not prove the intended production roles,
  service boundary, ACL restoration, Supabase compatibility or real
  application behavior.

**Decision**

1. Use the existing database and a dedicated `job_discovery` schema.
2. Treat the Stage 1 role SQL as the role authority. Do not create or weaken
   roles in the migration.
3. Use one reversible Alembic revision, `0015`, from `0014` for the five-table
   schema move. The migration does not implement the persistence service or
   its future tables.
4. Preserve the approved persistence-service boundary:
   - FastAPI has no JD database credential for protected tables.
   - FastAPI calls the persistence service over an authenticated internal
     boundary.
   - The persistence service owns all reads and writes of the five protected
     tables through `jd_persistence`.
   - `jd_api` has no direct protected-table access in this stage. It is
     reserved for a separately approved read-model/view design.
5. Do not change global public-schema ACLs in the migration. Public CREATE
   hardening is a Stage 1 precondition.
6. Do not expose `job_discovery` through Supabase's Data API.
7. Require trusted-DBA bootstrap, complete ownership/ACL inventory, a
   separate implementation approval gate, and tested rollback before any
   implementation.

**Consequences**

- ATS Resume Assistant, IT Support Copilot, authentication, user profiles and
  billing/entitlement tables remain in `public`.
- All Job Discovery API routes use the persistence service for protected
  reads/writes; no FastAPI code receives a protected JD database role.
- The schema move is stop-the-world for the five tables.
- The persistence service is a production prerequisite. Schema migration
  alone cannot authorize cutover.
- Supabase custom-schema ownership and pooling must be proven before production.

**Alternatives rejected**

- **Direct FastAPI `jd_api`/`jd_persistence` database access:** rejected; it
  would bypass the approved service boundary.
- **Keep `public`:** fails the isolation objective.
- **Separate database:** stronger isolation but greater operational,
  authorization, audit and backup complexity; not selected now.
- **POC ad-hoc roles:** invalid production evidence.
- **Model-level `schema=` on shared models:** deferred because it would affect
  shared SQLite tests and unrelated metadata; the service engine enforces the
  schema boundary.

## 2. Correction Matrix

| Review finding | Resolution in this document |
|---|---|
| Persistence-service integration missing | Sections 6, 9 and 10 define service identity, mTLS/JWT, internal RPC, idempotency, cancellation, deadlines and audit ownership. |
| FastAPI direct access conflict | Section 9 permanently removes direct FastAPI access to protected tables; all JD routes are service-owned. |
| Trusted DBA bootstrap undefined | Section 8 defines actor, least privilege, authentication, audit, idempotency, transaction, partial failure and reversal. |
| Ownership/ACL inventory incomplete | Section 11 defines schema/table/function/policy/trigger/function-privilege/default-privilege inventory and restoration. |
| Reversibility not conditional | Sections 11 and 14 make downgrade fail closed when inventory is incomplete or unverifiable. |
| Supabase role/ownership unresolved | Section 18 separates verified facts from assumptions and blocks production if the ownership model is unsupported. |
| Default privileges unspecified | Section 11.5 defines the future-object policy. |
| Locking/timeouts/abort thresholds absent | Section 13 defines lock keys, timeouts, abort rules and maintenance approval. |
| Separate implementation gate missing | Section 19 adds G-IMPLEMENT; no implementation may begin without it. |
| Regression ownership/test scope incomplete | Section 17 assigns exact suites and owners for ATS, support, auth, profiles and Stripe/entitlements. |
| Route ownership ambiguous | Section 9.3 maps every Job Discovery route group to the persistence service. |
| Recovery runbook missing | Section 16 covers failure before bootstrap, during bootstrap, during `0015`, after cutover and during downgrade. |
| Approved architecture/POC findings not reconciled | Sections 3, 6, 8 and 18 explicitly reconcile Stage 1, service architecture and POC findings. |

## 3. Reconciliation With Approved Architecture

The design follows these prior decisions:

- The FastAPI API process has no protected-table DML and no protected-table
  database credential.
- The persistence service owns protected credentials and transaction
  decisions.
- The persistence service owns scan creation, source results, finalization,
  cancellation decisions, deadlines and audit records.
- `jd_api` is a read-only role for an approved read-model/view design only; it
  is not a FastAPI protected-table credential.
- `anon` and `authenticated` have no Job Discovery access.
- The `0013`/`0014` deadline guards remain defense-in-depth. They do not
  replace service-owned deadline decisions.
- The POC’s ad-hoc public-CREATE behavior is treated as a fixture defect, not
  production evidence.
- The POC’s evidence is accepted only for the disposable schema/rollback
  mechanics it actually tested.

## 4. Current State and Constraints

### Protected objects

The five protected tables currently live in `public`:

- `companies`
- `company_career_sources`
- `job_postings`
- `job_scans`
- `job_scan_sources`

All foreign keys are internal to these five tables. There are no database
foreign keys to `admin_users`, `admin_audit_events`, or other AI Hub tables.

### Current dependencies

- The deadline guard function is `job_discovery_enforce_source_deadline()`.
- Three deadline triggers are attached to `job_scans`, `job_postings` and
  `job_scan_sources`.
- The POC observed 25 indexes, 31 constraints/foreign keys, 3 triggers and no
  sequences for these tables.
- RLS is enabled by `0012`; runtime policies must be installed deliberately.
- IDs are application UUIDs; there are no sequences in this scope.
- Current SQLAlchemy models are unqualified.
- Current FastAPI uses the shared engine and no JD-specific role.
- Stage 1 role SQL is the role authority and rejects runtime public CREATE.

### Stage 1 facts

`backend/ops/job_discovery_phase1_roles.sql`:

- creates and hardens the managed roles;
- removes unintended memberships;
- captures the public ACL;
- revokes public CREATE from `PUBLIC`;
- grants public CREATE only to selected non-runtime roles and the database
  owner;
- revokes public CREATE from `jd_api` and `jd_persistence`;
- revokes protected-table access from runtime roles;
- cannot restore original grantor identity on PostgreSQL 14.

The POC’s direct role creation is not an acceptable substitute for this SQL.

## 5. Target Database Architecture

```text
FastAPI API process
  |  no protected JD database credential
  |  mTLS + short-lived service JWT
  v
Job Discovery persistence service
  |  service identity validation
  |  user JWT/JWKS validation and admin recheck
  |  transaction, idempotency, cancellation and deadline ownership
  |  JD audit ownership
  v
PostgreSQL
  job_discovery schema
    owner: jd_migration_owner
    tables/functions/policies
  jd_persistence: service-only DML role
  jd_api: dormant read-only role for a future approved read model
  anon/authenticated: no access
  public: all unrelated AI Hub tables unchanged

Migration path:
  trusted DBA bootstrap
    -> 0015 schema/ownership/ACL move
    -> persistence-service schema additions in separate future revisions
    -> persistence-service cutover
```

## 6. Persistence-Service Integration Architecture

### 6.1 Service identity and authentication

- FastAPI calls the persistence service only over a private network or Unix
  socket.
- Mutual TLS is mandatory. The service validates the FastAPI client
  certificate against a dedicated internal CA.
- A short-lived, audience-restricted service JWT is also required. The
  service verifies issuer, audience, expiry and replay protections.
- The service independently validates the user JWT against the configured
  JWKS/issuer.
- The service derives user identity from the user-token `sub`, not from a
  caller-supplied user ID.
- Admin status is rechecked against the authoritative admin store. An
  `app.is_admin` database setting is not sufficient authority.
- Request IDs and idempotency keys are mandatory and logged without secrets.
- The FastAPI process never receives the protected JD database password or
  certificate.

### 6.2 Internal API surface

The service owns these internal operations:

- create scan;
- start/source-attempt;
- persist source result;
- persist source failure;
- cancel scan;
- finalize scan;
- read own scan and scan sources;
- admin scan read;
- company/source administration;
- public directory/posting read models, if retained.

The API contract must return deterministic terminal states and must not fall
back to direct database access.

### 6.3 Idempotency

- Every mutation requires an idempotency key scoped to user, operation and
  resource.
- Replay returns the original result or a defined conflict.
- Idempotency records are service-owned and transactionally committed with
  the protected write.
- The idempotency table is not part of `0015`; it requires a separately
  approved persistence-schema revision.

### 6.4 Cancellation

- The service serializes cancellation and persistence against the scan row.
- Cancellation before source persistence wins; persistence after cancellation
  returns a conflict.
- Persistence before cancellation wins; cancellation cannot relabel a
  committed result.
- The FastAPI process may signal cancellation but does not decide the winner.
- In-process cancellation events are hints only.

### 6.5 Deadlines

- The service calculates scan/source deadlines from database time and server
  policy.
- Callers cannot supply or widen deadlines.
- The service installs the trusted deadline context for its transaction.
- The service rejects expired writes and missing scan/source state.
- The `0013`/`0014` triggers remain defense-in-depth, not the sole guarantee.
- Strict commit-time enforcement remains scoped as previously approved; no
  stronger guarantee is claimed.

### 6.6 Audit ownership

- The service owns Job Discovery audit events and admin audit writes for
  service operations.
- Audit rows must be redacted and retention-controlled.
- Audit tables are not part of `0015`; their schema and grants require separate
  approved revisions.
- The migration does not claim that audit is implemented.

### 6.7 Production prerequisite

The persistence service and its future idempotency/audit schema are required
before Job Discovery writes can be cut over. A schema-only `0015` deployment
does not authorize production use of the service boundary.

## 7. Role and Privilege Design

### 7.1 Canonical roles

| Role | Login | Purpose | Public schema | `job_discovery` schema | Protected tables | DDL/ownership | RLS |
|---|---|---|---|---|---|---|---|
| `jd_migration_owner` | No | Schema/object owner | Stage 1 migration-owner privileges only; no runtime use | Owner | Owner | Yes | Owner semantics |
| `jd_migrator_login` | Yes | Controlled migration login | No direct CREATE; `SET ROLE` only | Through owner after `SET ROLE` only | Through owner only | Only while acting as owner | Owner semantics |
| `jd_persistence` | Yes | Persistence-service database role | `USAGE`; no `CREATE` | `USAGE` | SELECT/INSERT/UPDATE for service operations | No DDL/ownership/GRANT | Persistence policies |
| `jd_api` | Yes | Reserved read-model role | `USAGE`; no `CREATE` | No usage in this stage | No direct grants in this stage | No | No policies in this stage |
| `anon` | Existing | Supabase Data API | No JD access | No | No | No | No |
| `authenticated` | Existing | Supabase Data API | No JD access | No | No | No | No |

Runtime roles never receive `DELETE`, `TRUNCATE`, `BYPASSRLS`, `CREATEROLE`,
`CREATEDB`, `SUPERUSER`, schema CREATE or object ownership.

Database-level grants: login roles receive only `CONNECT`; no runtime role
receives database CREATE. The bootstrap principal is the only role allowed to
create/verify `job_discovery` and transfer current ownership under Section 8.

### 7.2 Exact protected-table privileges

| Table | `jd_persistence` | `jd_api` | `jd_migration_owner` | `anon` / `authenticated` |
|---|---|---|---|---|
| `companies` | SELECT, INSERT, UPDATE | None in this stage | ALL + ownership | None |
| `company_career_sources` | SELECT, INSERT, UPDATE | None | ALL + ownership | None |
| `job_postings` | SELECT, INSERT, UPDATE | None | ALL + ownership | None |
| `job_scans` | SELECT, INSERT, UPDATE | None | ALL + ownership | None |
| `job_scan_sources` | SELECT, INSERT, UPDATE | None | ALL + ownership | None |
| guard function | EXECUTE | None | Owner | None |

`jd_api` is intentionally dormant. It must not receive raw protected-table
SELECT until a separately approved read-model/view design and its RLS tests
exist. This removes the earlier direct-read ambiguity.

### 7.3 Public schema CREATE

1. Apply Stage 1 role SQL before bootstrap or migration.
2. Verify `PUBLIC` has no CREATE on `public`.
3. Verify `jd_api` and `jd_persistence` have no CREATE on `public`.
4. Verify unrelated non-runtime roles retain their approved replacement
   grants.
5. The migration grants no public privileges.
6. Any failure stops the migration before object movement.

The POC’s public-CREATE success is an ad-hoc fixture result, not the target
state. The POC must be rerun under Stage 1 roles and must show denial.

## 8. Trusted DBA Bootstrap

### 8.1 Necessity

The bootstrap is required because:

- Stage 1 roles do not own the current tables/function;
- `jd_migrator_login` cannot transfer objects owned by the database owner;
- Stage 1 roles lack database-level CREATE;
- `job_discovery` may not exist;
- the DBA operation must be audited independently of the application.

### 8.2 Actor and least privilege

- Proposed actor: `jd_bootstrap_operator`, an approved DBA/database-owner
  principal, not a runtime application role and not an AI Hub service account.
- The exact credential/role is an unresolved approval item; no substitute is
  implied.
- Use the least privilege that can create the schema and transfer ownership of
  the five tables and guard function.
- If the database owner is insufficient, the existing owner of the objects
  performs the transfer; do not grant SUPERUSER merely for convenience.
- The actor may not:
  - read or write business-table data;
  - alter public ACLs, non-JD tables, roles, memberships or default privileges;
  - create unrelated schemas or objects;
  - change the application schema;
  - access Supabase's Data API or production application credentials.
- The actor receives a time-bound JIT privilege, not a durable runtime role.

### 8.3 Authentication and authorization

- JIT privileged access through the approved bastion/identity provider.
- MFA/SSO and short-lived credentials; no shared long-lived DBA password.
- Private network/session recording and command logging.
- A named human approver and a named operator.
- The action is authorized by a change ticket and implementation approval.

### 8.4 Audit

The bootstrap must produce:

- operator identity, approver, change ID and timestamp;
- database, cluster and session identifiers;
- object ownership before/after;
- schema creation and ownership-transfer outcomes;
- verification hashes;
- failure/rollback outcome;
- immutable external audit record and a database audit record in the private
  operations store.

Audit records are append-only and retained according to the security policy.
Application logs are not the audit source.

### 8.5 Idempotency and repeatability

Bootstrap uses a state machine:

1. verify expected revision and objects;
2. verify no conflicting schema;
3. verify inventory;
4. create schema if absent;
5. transfer only expected objects;
6. verify exact ownership;
7. commit and audit.

If already in the fully bootstrapped state, it is a no-op with a new audit
record. If partially applied, it fails closed and requires recovery; it must
not blindly retry.

### 8.6 Transaction and partial failure

- All bootstrap DDL and owner changes occur in one transaction.
- Acquire the migration advisory lock and bounded lock timeout.
- Capture original ownership and ACL inventory in the same transaction.
- If anything fails before commit, roll back.
- If commit outcome is ambiguous, verify the inventory and ownership before
  retrying.
- If a partial committed state exists, restore the inventory or PITR backup
  and do not run `0015`.

### 8.7 Reversal

Before `0015`:

- stop the migration process;
- restore original owners from inventory;
- drop the empty `job_discovery` schema only if it contains no protected
  objects;
- restore schema ownership and ACLs;
- verify no object remains in the schema;
- record the reversal audit.

After `0015`, bootstrap reversal is not performed independently; the `0015`
downgrade/recovery runbook owns the reversal.

## 9. FastAPI and Persistence-Service Boundaries

### 9.1 No direct FastAPI protected access

FastAPI must not have:

- a JD database URL/password for protected tables;
- `get_jd_read_session` or `get_jd_write_session` against protected tables;
- raw SQL/ORM queries to `companies`, `company_career_sources`, `job_postings`,
  `job_scans`, or `job_scan_sources`;
- `jd_api` raw table access in this stage.

FastAPI’s existing `get_db` remains for non-JD domains only. Job Discovery
service calls replace direct JD access.

### 9.2 Authentication and identity flow

1. FastAPI authenticates the user and performs coarse authorization.
2. FastAPI calls the internal persistence service using mTLS and a
   short-lived service JWT.
3. The service validates service identity and independently validates the user
   JWT/JWKS.
4. The service derives user identity from `sub`.
5. The service rechecks admin authorization against the authoritative store.
6. The service performs the operation under `jd_persistence`.
7. The transaction commits/rolls back; no identity setting is left in a pooled
   connection.

### 9.3 Route-level service ownership

| Route group | Owner | Database access |
|---|---|---|
| `POST/PATCH /job-discovery/companies` | Persistence service | `jd_persistence` |
| `POST /job-discovery/companies/{id}/sources` | Persistence service | `jd_persistence` |
| Source approve/reject/disable | Persistence service | `jd_persistence` |
| `GET /job-discovery/companies` and company detail | Persistence service read model | `jd_persistence` service-owned read |
| `GET /job-discovery/sources` and source detail | Persistence service | `jd_persistence` |
| `GET /job-discovery/jobs` and detail | Persistence service read model | `jd_persistence` service-owned read |
| `POST /job-discovery/scans` | Persistence service | `jd_persistence` |
| `GET /job-discovery/scans` and detail | Persistence service | `jd_persistence` |
| `POST /job-discovery/scans/{id}/cancel` | Persistence service | `jd_persistence` |
| `GET /job-discovery/admin/scans` and detail | Persistence service admin read | `jd_persistence` |
| ATS, support, auth, profiles, billing | Existing FastAPI engine | Existing non-JD roles/tables |

No Job Discovery route may fall back to the shared engine.

### 9.4 Service client configuration

- `JOB_DISCOVERY_SERVICE_URL` points to the internal service.
- `JOB_DISCOVERY_SERVICE_JWT_ISSUER`, audience and key material are configured
  through the secret manager.
- mTLS client certificate/key are mounted read-only.
- No JD database credential is present in FastAPI configuration.
- Service unavailability returns a controlled retry/fail-closed response; no
  direct DB fallback.

## 10. Persistence-Service Data Access

The persistence service is the only holder of `jd_persistence`.

- It uses a dedicated engine with `search_path=job_discovery,public`.
- It validates `current_schema()` and search path on every new connection.
- It sets deadline/session settings transaction-locally and resets them before
  returning the connection to the pool.
- It uses bounded transaction and statement timeouts.
- It uses one serialized scan-row lock for state transitions.
- It never exposes a general SQL endpoint to FastAPI.
- It does not use BYPASSRLS.

The service’s database role can SELECT/INSERT/UPDATE the five tables. It does
not have DELETE, TRUNCATE, DDL or ownership.

## 11. Inventory, ACL Restoration and Default Privileges

### 11.1 Required inventory

Before bootstrap and before `0015`, capture a canonical, versioned inventory of:

- schema name, owner and schema ACL;
- each table: OID-independent identity, owner, table ACL, RLS enabled/forced;
- each index: identity, definition, tablespace and validity;
- each constraint/FK: identity, definition, referenced schema/table, deferrability;
- each sequence: owner, ACL and dependencies (none currently);
- each function: schema, name, owner, identity arguments, ACL, security mode;
- each trigger: table, function, event/timing, enabled state, constraint timing;
- each RLS policy: name, table, role set, command, qual and with-check;
- default privileges relevant to the owner and schema;
- row counts and non-secret data integrity digests;
- bootstrap/change/audit identifiers.

Inventory is stored in a private operations schema/table owned by the migration
owner and/or exported to a signed immutable deployment artifact. It is not
exposed to FastAPI or PostgREST. The original pre-bootstrap inventory is
immutable; `0015` verifies it and must not overwrite it with post-bootstrap
state.

### 11.2 Restoration rules

- Restore table, function and schema ACLs with exact grantee/privilege/grant
  option where possible.
- Restore original owners from the inventory.
- Restore policy definitions and trigger metadata.
- Restore default privileges.
- If grantor-exact restoration is impossible on PostgreSQL 14, effective
  privileges may be restored only with explicit approval; the limitation must
  be recorded, not hidden.
- If any inventory item is missing, ambiguous or fails verification, downgrade
  fails closed.
- No broad `PUBLIC` grant is ever restored.

### 11.3 ACL snapshot source

The existing Stage 1 public ACL snapshot remains authoritative for the public
schema. It is not a substitute for the migration’s full object inventory.

### 11.4 Function and trigger privileges

- Preserve `jd_persistence` EXECUTE on the guard function if required by the
  service write path.
- Preserve no direct `jd_api` function execution.
- Restore original function ACLs on downgrade.
- Preserve trigger enabled/disabled state and deferrability; a changed trigger
  must fail migration verification.

### 11.5 Default privileges for future Job Discovery objects

- Future objects in `job_discovery` are owned by `jd_migration_owner`.
- No default grant to `PUBLIC`, `anon` or `authenticated`.
- No default DDL or ownership for runtime roles.
- `jd_persistence` receives only explicitly approved DML grants on future
  service tables.
- `jd_api` receives nothing by default; a future read model requires explicit
  approval.
- Default privileges are scoped to the owning role and `job_discovery` schema.
- Public schema default privileges are not changed by this migration.

## 12. Schema and Object Design

### 12.1 Ownership

- Owner of `job_discovery`: `jd_migration_owner`.
- Owner of all five tables: `jd_migration_owner`.
- Owner of the guard function: `jd_migration_owner`.
- Trigger and policy ownership follows table ownership.
- Indexes and constraints follow table ownership.
- No runtime role owns any object.

### 12.2 RLS policies

- RLS remains enabled on all five tables.
- `jd_persistence`: explicit service policies for required SELECT/INSERT/UPDATE.
- `jd_api`: no policies and no grants in this stage.
- `anon`/`authenticated`: no usage, no privileges, no policies.
- The service uses transaction-local identity/deadline context; no session-global
  setting remains after the request.
- The exact policy predicates are design deliverables and must be tested in a
  disposable database before implementation.

## 13. Migration 0015

### 13.1 Revision

- Revision `0015_job_discovery_dedicated_schema`.
- Down revision `0014`.
- One transactional schema move with explicit upgrade and downgrade.
- No role creation, no role attribute changes, no public ACL changes.
- No new persistence tables in `0015`.
- Bootstrap and ownership transfer follow Section 8; `0015` verifies them.

### 13.2 Upgrade sequence

| Step | Operation | Abort condition |
|---|---|---|
| 0 | Verify G-IMPLEMENT approval, G1/G2 evidence and approved bootstrap | Missing approval |
| 1 | Verify revision `0014`, schema/object state, Stage 1 ACL and the original pre-bootstrap inventory | Any mismatch |
| 2 | Acquire lock keys and bounded timeouts; pause writes | Lock/abort threshold |
| 3 | Verify original inventory and capture current catalog comparison; backup/PITR marker; never overwrite original inventory | Inventory failure |
| 4 | Verify bootstrap schema/owner; move guard function and five tables | Object/owner mismatch |
| 5 | Install RLS policies and exact grants; revoke public access | Policy/grant mismatch |
| 6 | Verify indexes, constraints/FKs, triggers, function, RLS, owners, ACLs, counts | Any mismatch |
| 7 | Commit; retain inventory/audit evidence | Failure |

The five-table movement, function move, ownership and policy changes are one
transaction. A failure rolls back the whole move.

### 13.3 Downgrade

Downgrade is allowed only if:

- the persistence service and FastAPI are stopped/rolled back;
- no post-`0015` schema objects exist;
- inventory is complete and verified;
- the public ACL snapshot is intact;
- a rollback authority has approved.

Downgrade restores function/tables, owners, all table/function ACLs, policies,
triggers, default privileges and the public schema state. It fails closed if
any inventory item cannot be restored.

### 13.4 Fresh install

Fresh installs apply `0012` → `0015`. Historical migrations remain unchanged.
The migration is explicit, not autogenerated. SQLite does not exercise this
PostgreSQL path.

## 14. SQLAlchemy and Migration Configuration

- FastAPI remains on the shared non-JD engine.
- The persistence service uses a dedicated engine and database role.
- The shared `Base` remains unqualified for SQLite compatibility. The service
  enforces schema via its dedicated engine/search path.
- The migration is hand-written and explicit; it does not rely on
  `Base.metadata.create_all()`.
- Alembic version table remains in `public`.
- The bootstrap/audit inventory schema is private and not part of the FastAPI
  model metadata.
- The migration uses a trusted DBA bootstrap or an approved privileged executor;
  runtime credentials are never used.

### 14.1 Persistence-service engine proposal

```python
JOB_DISCOVERY_SCHEMA = "job_discovery"
JOB_DISCOVERY_SEARCH_PATH = "job_discovery,public"

service_engine = create_engine(
    service_database_url,
    connect_args={
        "options": f"-csearch_path={JOB_DISCOVERY_SEARCH_PATH}",
    },
    pool_pre_ping=True,
)
```

The service must verify `current_schema()`, reject fallback to `public`, and
never expose the engine or credentials to FastAPI.

## 15. Concurrency, Locking and Maintenance

### 15.1 Lock keys and timeouts

- Advisory lock namespace/class: fixed integer `7401` (`job_discovery`).
- Migration object lock ID: fixed integer `15` (`0015`).
- Bootstrap object lock ID: fixed integer `1`.
- `lock_timeout`: **5 seconds** for lock acquisition; abort, do not queue
  indefinitely.
- `statement_timeout`: **10 minutes** for the maintenance migration.
- `idle_in_transaction_session_timeout`: **15 minutes**.
- Backup/PITR precheck timeout: **60 seconds**.
- Any timeout aborts the migration; no automatic retry in production.
- The lock keys are design constants and must not be reused by unrelated jobs.

### 15.2 Maintenance approval

Required before lock acquisition:

- approved change ID;
- named operator and approver;
- rollback owner;
- worker/queue pause confirmation;
- no active Job Discovery transactions;
- verified backup/PITR restore point;
- service and FastAPI deployment freeze;
- on-call awareness.

### 15.3 Abort thresholds

Abort if:

- a lock is not acquired within 5 seconds;
- any preflight/inventory check fails;
- any table/index/constraint/trigger/function/policy differs;
- row counts or integrity digests differ;
- application writes remain active;
- backup/PITR verification fails;
- service or FastAPI cannot be stopped or started.

### 15.4 Cutover ordering

1. Freeze deployments.
2. Stop scans and persistence workers.
3. Drain active writes.
4. Verify no active JD transactions.
5. Verify backup/PITR.
6. Run bootstrap/`0015` under approval.
7. Verify catalog and data.
8. Deploy/start service against the new schema.
9. Deploy/start FastAPI service client.
10. Smoke tests.
11. Resume traffic.
12. Monitor.

Old direct FastAPI database behavior is not compatible and must never run
against `job_discovery`.

## 16. Rollback and Recovery Runbook

### 16.1 Failure before bootstrap

- No state change.
- Abort, record audit, fix preconditions.
- No retry until approval.

### 16.2 Failure during bootstrap

- If transaction active: roll back.
- If commit uncertain: verify schema/owner inventory before any action.
- If partial committed state: restore original owners from inventory or use
  PITR; do not run `0015`.
- Record incident and re-verify Stage 1/public ACL.

### 16.3 Failure during `0015`

- If transaction active: roll back; no data loss.
- If commit uncertain: verify `alembic_version`, schema object locations,
  data counts and inventory.
- If committed but invalid: stop service, restore backup/PITR or run
  fail-closed downgrade only with inventory complete.
- Do not manually move individual tables.

### 16.4 Failure after cutover

- Stop service and FastAPI JD traffic.
- Preserve current schema/data; do not drop.
- Decide: forward fix or downgrade.
- Downgrade requires app rollback, inventory completeness and approval.
- If downgrade is unsafe, restore from verified backup/PITR.
- Verify all original objects, owners, ACLs, policies, triggers, counts and
  public ACL.

### 16.5 Failure during downgrade

- Stop immediately; do not retry partially.
- Inspect partial object locations/owners.
- Restore from backup/PITR if inventory cannot be applied atomically.
- Keep `job_discovery` and public states isolated; never partially revoke
  public grants.
- Record incident and require fresh approval before any retry.

## 17. Test and Regression Ownership

| Area | Owner | Scope | Gate |
|---|---|---|---|
| ATS Resume Assistant | ATS owner | `test_resume_ats_*.py`; uploads, analysis, downloads, user isolation | G3 |
| IT Support Copilot | Support owner | `test_support_*.py`; sessions, tickets, escalation, isolation | G3 |
| Authentication | Auth owner | `test_security_auth.py`, `test_admin_auth.py` | G3 |
| Profiles | Profile owner | `test_profile_api.py` | G3 |
| Stripe/entitlements | Billing/entitlement owner | `test_admin_mutations.py` entitlement coverage. No Stripe SDK/module or Stripe-specific test file was found in this repository; if Stripe is managed elsewhere, the billing owner must declare the external scope and test contract before G4. | G3/G4 |
| Migrations | Backend owner | `test_migrations.py`; 39 focused tests; 866 full suite | G3 |
| PostgreSQL runtime | Backend/DB owner | 24 watchdog/runtime tests with disposable URL | G1/G2 |
| Role hardening | Security/DB owner | 22 Stage 1 role tests | G1 |
| Dedicated schema | JD/DB owner | New schema-mode migration, RLS, trigger, rollback and service tests | G2/G3 |
| Persistence service | Service owner | mTLS/JWT, idempotency, cancellation, deadline, audit tests | G3 |

All suites must pass independently of the new schema tests. No suite may be
counted as passing when skipped.

## 18. Supabase Verification and Decisions

### 18.1 Verified facts

- PostgreSQL 14 behavior was exercised only in the disposable POC.
- No Supabase project, custom schema, role, pooler, PostgREST, backup or PITR
  was accessed.
- No Supabase compatibility is claimed.

### 18.2 Design decisions

- `job_discovery` is not exposed through Supabase's Data API.
- Runtime roles receive no CREATE on `public`.
- `jd_migration_owner` owns Job Discovery objects if Supabase supports custom
  schema ownership.
- The migration executor must be an approved database owner/DBA bootstrap
  principal; `jd_migrator_login` cannot bootstrap.
- If Supabase does not support the ownership/migration model, production
  migration is blocked; no substitute ownership assumption is approved.

### 18.3 Unverified assumptions and tests

| Assumption | Verification |
|---|---|
| Custom schema can be hidden from PostgREST | API schema config, schema cache and anon/auth denial tests |
| Custom schema ownership is supported | Create schema/roles, transfer ownership in non-production |
| Migration roles can `SET ROLE` and migrate | Disposable/staging migration dry run |
| Default privileges do not expose anon/auth | Inventory and denial tests |
| Pooler preserves safe search_path/session reset | Transaction/session pooler tests |
| Backup/PITR includes `job_discovery` | Restore drill |
| Restore preserves owners/ACL/policies | Restore verification |
| Service roles can use required connection limits | Connection test |

## 19. Execution Gates

### G0 — Design approval

Approve this corrected design, the service boundary and Stage 1 precondition.
No implementation.

### G1 — Role/POC and public-ACL gate

Apply Stage 1 roles in disposable PostgreSQL; rerun POC with hardened roles;
verify public CREATE denied; execute 24 PostgreSQL and 22 Stage 1 role tests.

**Stop:** any mismatch.

### G2 — Inventory and bootstrap rehearsal gate

Dry-run the trusted DBA bootstrap and full inventory/restore in disposable
PostgreSQL with realistic owners/ACLs. Verify transaction, partial-failure and
reversal.

**Stop:** no idempotent/audited bootstrap or incomplete inventory.

### G-IMPLEMENT — Mandatory separate implementation approval

Before writing `0015` or any application/service change:

- design correction final review is approved;
- G1 and G2 passed;
- DBA bootstrap actor/audit approved;
- persistence-service architecture and ownership approved;
- route/service ownership approved;
- Supabase plan accepted as a gate, not as a completed verification;
- security and product owners approve.

**No implementation may begin merely because this document exists.**

### G3 — Migration and service integration gate

After G-IMPLEMENT: implement and test `0015`, service engine, service client,
RLS, triggers, ownership/ACL restoration, concurrency and rollback in
disposable PostgreSQL.

### G4 — Application regression gate

Run ATS, support, auth, profiles and billing/entitlement suites; 39 focused and
866 full backend tests; no non-JD regression.

### G5 — Supabase staging gate

Complete every Section 18 verification item. Stop on any unsupported custom
schema, ownership, pooler, PostgREST, backup or PITR behavior.

### G6 — Production readiness

Verify backup/PITR, maintenance approval, lock/abort thresholds, service
deployment, rollback rehearsal and on-call ownership.

### G7 — Production cutover

Execute approved maintenance, migration, service cutover and smoke tests.
Stop on lock timeout, schema/search-path error, RLS error, data mismatch or
service failure.

### G8 — Post-cutover/rollback decision

Monitor errors, locks, query plans, service health and RLS denials. Retain the
rollback window and require explicit close/rollback approval.

Closure criteria:

- no new JD schema, search-path, RLS or service errors;
- all integrity checks pass;
- all non-JD owner suites pass;
- rollback window and incident owner sign off.

**Stop:** any unresolved error, data mismatch or service-boundary failure.

## 20. Risk Register

| Risk | Impact | Mitigation | Gate |
|---|---|---|---|
| DBA bootstrap partial state | Ownership/data risk | Transaction, inventory, fail-closed recovery | G2 |
| Bootstrap audit absent | Untraceable privileged action | JIT/MFA, external immutable audit, DB audit | G2 |
| Service boundary bypass | Direct protected DB access | No FastAPI JD credentials; route audit | G-IMPLEMENT/G3 |
| ACL restoration incomplete | Privilege drift | Full inventory; fail closed | G2/G3 |
| Supabase ownership unsupported | Migration blocked | Non-production verification; no assumptions | G5 |
| Public CREATE residual | DDL abuse | Stage 1 + explicit denial | G1 |
| Search-path fallback | Wrong schema | Service-only engine; runtime catalog checks | G3 |
| Pooler setting leakage | Cross-user/wrong schema | Transaction-local state; pool tests | G5 |
| Mixed versions | Wrong schema writes | Freeze deployments; stop-the-world | G7 |
| Trigger behavior differs | Deadline bypass | Effect tests in schema mode | G3 |
| Backup/PITR omits schema | Data loss | Restore drill | G6 |
| Non-JD regression | ATS/support/auth/billing outage | Owner suites/full suite | G4 |
| DBA credential overbroad | Privilege compromise | Least privilege, JIT, audit | G2 |
| Inventory missing | Irreversible downgrade | Capture before move; fail closed | G2 |
| Unresolved Stripe scope | Billing regression | Name billing owner and exact scope | G4 |

## 21. Assumptions

1. The five tables are the complete protected set for this migration.
2. Stage 1 role SQL is approved/applied and authoritative.
3. Public runtime CREATE is denied by Stage 1.
4. A trusted DBA bootstrap can create the schema and transfer current
   ownership; if not, implementation is blocked.
5. The persistence service is required and will be implemented before
   production cutover.
6. Idempotency/audit tables and service tables require separate approved
   revisions; `0015` does not implement them.
7. All five FKs are internal and no sequences are required.
8. Existing `0012`–`0014` remain the historical baseline.
9. PostgreSQL 14 is the compatibility target; no Supabase compatibility is
   assumed.
10. A maintenance window and rollback owner are available.
11. No production/Supabase access is used for this design.

## 22. Unresolved Decisions

1. Exact approved DBA bootstrap principal, credential, bastion and audit
   retention.
2. Supabase support for custom schema ownership and migration-role `SET ROLE`.
3. Persistence-service implementation date and its idempotency/audit schema
   revisions.
4. Whether `jd_api` is retired, retained dormant, or used for a future
   approved read model.
5. Admin recheck implementation and whether the service needs any
   `admin_users` access; no grant is assumed.
6. Exact internal service API schema and error/idempotency contract.
7. Pooler mode and search-path/session-reset behavior.
8. Backup/PITR custom-schema inclusion and restore procedure.
9. Stripe-specific integration ownership and whether any Stripe code exists
   outside this repository’s current test scope.
10. Whether grantor-exact ACL restoration is mandatory; PostgreSQL 14 cannot
    guarantee it.
11. Exact maintenance timestamps, lock timeout exceptions and rollback
    authority.
12. Whether model-level schema qualification will be introduced in a later
    refactor.
13. Whether the separate database option should be reconsidered if Supabase
    cannot support the ownership/pooler model.

## 23. Approval Boundary

This document does not authorize:

- writing migration `0015`;
- changing roles or ACLs;
- creating or moving schema objects;
- changing application/service code or credentials;
- exposing a Supabase custom schema;
- deploying, cutting over or restoring production.

Implementation may begin only after G-IMPLEMENT approval and all mandatory G0,
G1 and G2 evidence is complete.

JOB DISCOVERY MIGRATION DESIGN REMEDIATION COMPLETE — AWAITING FINAL REVIEW
