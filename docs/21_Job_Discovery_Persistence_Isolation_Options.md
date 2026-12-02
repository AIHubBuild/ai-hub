# Job Discovery — Persistence Isolation Options

## Status

Architecture investigation only. No application code, SQL migration, schema,
role, database, deployment or production configuration was changed.

This document evaluates:

- **Option A:** dedicated schema in the existing AI Hub Assist PostgreSQL
  database.
- **Option B:** separate PostgreSQL database dedicated to Job Discovery
  persistence.
- **Option C:** current shared `public` schema model.

## 1. Current architecture facts

### Current objects

The five protected Job Discovery tables are unqualified and currently live in
`public`:

- `companies`
- `company_career_sources`
- `job_postings`
- `job_scans`
- `job_scan_sources`

Current dependencies:

- FKs are internal to those five tables:
  - source → company;
  - posting → company/source;
  - scan → scoped company/source;
  - scan source → scan/source/company.
- `job_scans.initiated_by_user_id` has no database FK to `admin_users`.
- There are no database sequences for these tables; IDs are application-side
  UUIDs.
- RLS and the current deadline trigger are in `public`.
- `0013`/`0014` guard function and triggers are in `public`.
- SQLAlchemy models have no schema qualifier.
- `Base.metadata.create_all()` and Alembic create unqualified `public` tables.
- The FastAPI engine has no explicit JD-only `search_path` or role.
- The current role SQL uses a global `REVOKE CREATE ON SCHEMA public FROM
  PUBLIC`, which is the issue this investigation addresses.

## 2. Option comparison

| Dimension | C. Current public schema | A. Dedicated schema | B. Separate database |
|---|---|---|---|
| Physical isolation | None | Logical | Strongest |
| Cross-domain accidental access | Highest | Reduced via schema/role/search_path | Reduced via separate connection |
| Reuse of existing DB backup/PITR | Yes | Yes | Separate backup/PITR |
| Cross-schema FK/admin access | N/A | Same DB; possible | Not possible without FDW/duplication |
| Admin verification (`admin_users`) | Same DB | Same DB | Requires separate DB/credential or replicated check |
| Admin/JD audit atomicity | Same DB | Same DB, cross-schema transaction possible | Cross-database; requires outbox/reconciliation |
| Idempotency storage | Public | JD schema | JD database |
| RLS/trigger migration | Current | Move/recreate | Recreate in new DB |
| SQLAlchemy impact | None | Schema metadata/engine search_path | Separate engine, metadata, migrations |
| Alembic impact | Current | Additive schema-move migration | Separate Alembic database/version table |
| Operational complexity | Lowest | Medium | High |
| Failure blast radius | Shared DB | Shared DB failure domain | Separate DB failure domain |
| Rollback | Current | Move objects back; backups | Restore/redirect to old DB |
| Supabase compatibility | Known baseline | Requires verification of custom schema/roles/exposure | Requires separate project/database verification |

## 3. Impact on tables and dependencies

### A. Dedicated schema

Move all five protected tables and their dependent objects to
`job_discovery`.

Required actions:

```sql
CREATE SCHEMA IF NOT EXISTS job_discovery
  AUTHORIZATION jd_migration_owner;

ALTER TABLE public.companies
  SET SCHEMA job_discovery;
ALTER TABLE public.company_career_sources
  SET SCHEMA job_discovery;
ALTER TABLE public.job_postings
  SET SCHEMA job_discovery;
ALTER TABLE public.job_scans
  SET SCHEMA job_discovery;
ALTER TABLE public.job_scan_sources
  SET SCHEMA job_discovery;
```

Indexes, constraints and FKs move with their tables. The deadline function and
any future persistence functions should also move/recreate in the schema:

```sql
ALTER FUNCTION public.job_discovery_enforce_source_deadline()
  SET SCHEMA job_discovery;
```

Existing triggers remain attached to the moved tables but must be inspected
after the function move. RLS policies remain table-bound; grant/policy
references must be reviewed for schema qualification.

Potential migration hazards:

- Existing migrations `0012`–`0014` created objects in `public`; a new
  migration must not rewrite historical migration semantics blindly.
- Fresh installs need a deterministic path: create in `public`, then move, or
  introduce schema-qualified create operations in a later revision.
- SQLAlchemy must use schema-qualified table metadata or a JD engine
  `search_path` of `job_discovery,public`.
- Alembic offline SQL, `Base.metadata.create_all()`, test fixtures and
  read-model queries must be updated.
- Existing `public` grants and RLS policies are not automatically correct for
  the new schema.

### B. Separate database

The five tables can retain their FKs only if all five move together. There are
no external database FKs to `admin_users` or other AI Hub tables, so a
cross-database FK is not required for the five tables.

However:

- Admin verification must read `admin_users` from the main database, or the
  service must receive a verified admin assertion from the API (with its own
  trust implications).
- Existing `admin_audit_events` lives in the main database. JD audit events
  would either move to a new JD audit table/database or require cross-database
  outbox reconciliation.
- A single transaction cannot atomically write JD data and main-database admin
  audit records.
- Migration, backup and restore are separate database operations.
- A separate database needs its own Alembic version table and deployment
  migration process.
- SQLAlchemy cannot use one transaction across the two databases without an
  external coordinator.

## 4. Roles and minimum privileges

### A. Dedicated schema

- `jd_migration_owner`
  - Owns `job_discovery` schema, tables, functions, triggers, policies.
  - `NOLOGIN`; migration through `jd_migrator_login`.
- `jd_migrator_login`
  - Login, `NOINHERIT`, member of `jd_migration_owner`; explicit `SET ROLE`.
- `jd_persistence`
  - `USAGE` on `job_discovery`.
  - Required SELECT/INSERT/UPDATE on the five tables, attempts,
    idempotency and JD audit.
  - No DDL, no ownership, no `BYPASSRLS`.
  - SELECT `admin_users` only if admin verification remains in the main DB.
- `jd_api`
  - `USAGE` on `job_discovery`.
  - Read-only access to non-user-specific public JD reads if retained.
  - No protected scan-table access if reads are service-mediated.
  - No DDL/DML.
- `anon`, `authenticated`
  - No access to the schema or tables.

### B. Separate database

Same logical roles, but:

- `jd_persistence` needs two credentials/connections if it reads
  `admin_users` from the main database.
- Admin audit needs a main-DB credential and cross-database outbox/queue, or
  JD admin audit must be accepted as a separate database record.
- JD API role exists only in the JD database.
- Main-database user/admin tables remain under existing ownership and roles.

## 5. Service and security implications

### Authentication and identity

All options require:

- mTLS plus short-lived service JWT between FastAPI and the service;
- independent user JWT/JWKS validation by the service;
- identity from `sub`;
- admin recheck against an authoritative admin store;
- no direct DB fallback.

For a separate database, admin recheck creates a second credential/connection
and cross-database failure mode. For a dedicated schema, admin lookup and audit
can remain in the same database.

### RLS and cross-user isolation

Both A and B can use RLS in the JD database/schema. The service should query by
verified user ID; API direct scan reads must remain unavailable.

### Audit and idempotency

- A: JD audit and main admin audit can be written in one DB transaction, even
  across schemas; idempotency stays in JD schema.
- B: JD audit and idempotency are in JD DB; admin audit is in main DB. A
  transactional outbox or accepted dual-write/reconciliation model is needed.
- C: current public model; no isolation.

## 6. Operational assessment

### A. Dedicated schema

Advantages:

- No separate database server/project, backup or PITR.
- One DB failure/connection domain.
- Cross-schema admin/audit transaction possible.
- Lower operational cost.
- Easier migration/rollback: move tables back to public.
- Strong practical separation of JD objects and role privileges.

Limits:

- A database owner can still cross schemas.
- Physical failure affects all AI Hub Assist domains.
- Schema/search_path and migration mistakes can affect queries.
- Supabase custom-schema exposure and role behavior require verification.

### B. Separate database

Advantages:

- Strongest physical and privilege isolation.
- Separate backup, restore, PITR, resource limits and failure domain.
- A compromised main database role cannot directly read JD tables.
- Easier to grant one service exclusive access.

Limits:

- Cross-database admin verification and audit complexity.
- Separate operational runbooks, monitoring and incident response.
- Two migration paths and deployment ordering.
- More secrets and connection pools.
- Higher cost and potential consistency lag.
- Supabase project/database support must be verified; do not assume one
  project supports the chosen separate-database topology.

### C. Current public schema

Lowest operational cost, highest policy coupling, and the global public ACL
hack remains. Not recommended as the target isolation boundary.

## 7. PostgreSQL 14 and Supabase compatibility

- PostgreSQL 14 supports custom schemas, schema ownership, role grants, RLS,
  `search_path`, and `ALTER TABLE ... SET SCHEMA`.
- PostgreSQL 14 does not have a portable `GRANTED BY` restoration clause.
  Exact grantor identity cannot be reproduced by a standard grant; effective
  privileges can.
- Supabase custom schema support is not assumed. The following must be
  verified before approval:
  - whether custom schemas are exposed or should be hidden from PostgREST;
  - role ownership and default privileges;
  - migration-role permissions;
  - connection-pooler/search-path behavior;
  - backup/restore and PITR behavior;
  - whether a separate database/project is available and approved.
- Do not claim production Supabase compatibility without a disposable or
  approved verification environment.

## 8. Recommendation

### Strongest practical isolation without unnecessary risk

Recommend **Option A: a dedicated `job_discovery` schema in the existing
PostgreSQL database**, with:

- schema ownership by `jd_migration_owner`;
- separate `jd_api`, `jd_persistence`, `jd_migrator_login`;
- no direct FastAPI scan-table access;
- JD service as the protected read/write owner;
- JD schema search path isolated on the JD engine;
- admin verification and audit remaining in the same database;
- no global `PUBLIC CREATE` revoke after the move;
- explicit role grants and RLS.

A dedicated schema gives the practical security boundary needed for Stage 1/2
while preserving cross-schema admin and audit integrity and avoiding the
operational complexity of a second database.

Choose **Option B: separate database** only if a formal requirement mandates
physical database isolation, independent backup/failure domains, or separate
data residency. It is not the proportionate first step because it introduces
cross-database admin/audit consistency and operational complexity.

Do not retain Option C as the target. Public schema is acceptable only as the
current transition state.

## 9. Phased migration plan

### Phase 1 — disposable schema proof

1. Create a disposable database.
2. Create `job_discovery` schema and roles.
3. Apply current migrations to public.
4. Add a trial schema-move migration.
5. Verify SQLAlchemy schema/search_path behavior, RLS, triggers and grants.
6. Stop if any JD query, migration or Supabase behavior is unverified.

### Phase 2 — model and migration preparation

1. Add schema configuration to Job Discovery models or a JD metadata/session.
2. Add a schema-qualified JD engine and search_path.
3. Create forward migration `0015` for the schema move.
4. Keep public relations as transition/rollback shadow until cutover.
5. Update tests and offline SQL.

### Phase 3 — non-production cutover rehearsal

1. Back up the disposable database.
2. Apply the schema move.
3. Verify all five tables, FKs, indexes, triggers, RLS, functions and grants.
4. Verify service reads/writes and audit.
5. Verify rollback to public on a copy.

### Phase 4 — approval gate

No production migration until:

- Supabase custom-schema/role behavior is approved;
- app/SQLAlchemy migrations are proven;
- service-mediated reads/writes are proven;
- backup/restore and rollback are proven;
- admin/audit remains atomic or an approved model exists.

## 10. Rollback strategy

### Schema option

- Feature flag legacy path retained.
- Move tables back to `public` in the reverse transaction if cutover is not
  approved.
- Preserve indexes/constraints/triggers and reapply public grants/policies.
- Restore backup if any schema move partially fails.
- Do not drop source tables or role objects without a verified backup.

### Separate database option

- Keep current database as rollback target.
- Redirect service connection only after dual-write/read reconciliation.
- For rollback, disable JD service writes, reconcile, and redirect to the
  original database.
- Backups/PITR for both databases.

## 11. Risks and unresolved decisions

- Supabase custom-schema and separate-database support is unverified.
- Actual FastAPI database role and privileges are unverified.
- Moving existing objects requires a migration plus model/search_path changes;
  it cannot be done safely as a role-only Stage 1 change.
- Cross-database admin verification/audit design for Option B is unresolved.
- Grantor identity cannot be reproduced exactly on PostgreSQL 14.
- Concurrent migration and schema-move behavior needs disposable testing.
- Existing backup/restore and monitoring must be updated for the chosen option.
- No production credentials or production database access are available or
  permitted.

## 12. Exact decision requiring approval

Approve one of:

1. **Dedicated schema** — proceed with Option A as the next architecture step,
   including a schema-move migration, model/search_path changes, separate JD
   roles and service cutover, after disposable PostgreSQL and Supabase
   compatibility gates.
2. **Separate database** — authorise Option B, including a separate database
   provision, migration/backup/monitoring plan, and an explicit
   cross-database admin/audit design.
3. **Retain public schema transition** — explicitly accept the current public
   schema and global ACL hardening until a later architecture phase; this
   leaves the isolation blocker unresolved.

PERSISTENCE ISOLATION ARCHITECTURE INVESTIGATION COMPLETE — AWAITING APPROVAL
