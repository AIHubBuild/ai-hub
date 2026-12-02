# Job Discovery — Phase 1

## Scope

Phase 1 provides the discovery foundation only:

- admin-managed company directory;
- approved ATS and career-page source configuration;
- normalised job postings;
- manual scan run and per-source history;
- connector contracts and an in-process registry;
- deduplication and stale handling;
- verified-email read/scan APIs and verified-admin configuration APIs.

Phase 1 does **not** include real Greenhouse, Lever, Ashby, or
SmartRecruiters HTTP connectors, automatic/scheduled scans, job matching,
CV generation, or job applications. Those are later phases.

## Data model

| Table | Purpose |
|---|---|
| `companies` | Shared employer directory; admin-managed |
| `company_career_sources` | Approved ATS/career-page source configuration |
| `job_postings` | Normalised, plain-text postings |
| `job_scans` | One row per scan run; user-owned for manual scans |
| `job_scan_sources` | Per-source scan result and safe error metadata |

All new tables are backend-only. Migration `0012_job_discovery` enables
PostgreSQL RLS with no policies and revokes all privileges from `PUBLIC`,
`anon`, and `authenticated`. The FastAPI backend uses the database owner
role. No direct Supabase Data API access is granted.

## Source approval

- New sources start as `pending`.
- Approval requires `terms_reviewed = true` and a recorded
  `terms_reference`.
- Career pages additionally require `robots_reviewed = true` and an
  explicitly approved `base_url`.
- robots.txt is one input to review, not permission by itself.
  `access_restrictions` records provider terms and access limitations.
- Identity changes to an approved source reset it to `pending`.
- Disabling or rejecting a source marks its active postings `stale`.
- All company and source mutations write transactional admin audit events.

## Security boundaries

- Every non-admin endpoint requires a verified email.
- Company/source configuration requires both a verified email and an
  active administrator.
- Manual scans are user-owned; cross-user scan access returns 404.
- Manual scans are bounded by source count, postings per source, and a
  server-side cooldown.
- No real connector is registered in Phase 1. A scan returns `503` if no
  selected source has a connector.
- External job text is treated as untrusted data: HTML, script, style,
  and control content are removed, fields are length-capped, and no raw
  provider payload is stored.
- The shared `SafeHttpClient` validates HTTPS syntax, provider host
  allowlists, DNS resolution, every redirect hop, and response size. It
  rejects private, loopback, link-local, multicast, reserved, and
  unspecified addresses, then pins the validated IPv4/IPv6 addresses to
  the actual TCP connection. DNS is never re-run during connection
  establishment, and the connected peer must match the validated pin.
- Redirects are resolved and re-pinned independently. Every redirect
  host must be in the exact source allowlist. HTTP/2 and connection reuse
  are disabled for the pinned client.
- DNS resolution and the total fetch are bounded by deadlines. TLS
  certificate and hostname verification remain enabled; the original
  hostname is used for SNI even when the TCP connection uses a pinned IP.
- Phase 2 connectors must receive the shared client and exact
  `FetchPolicy` from the scan orchestrator and must not create independent
  HTTP clients.
- Production `SafeHttpClient` construction is pinned-only. It does not
  accept an injected HTTP client or transport. Mocked transports are
  provided by a test-only subclass under `tests/`, and a static guard
  rejects raw HTTP imports or client constructions in connector modules
  and scan orchestration.
- Production fetches require an immutable `FetchPolicy` with an exact
  provider/custom allowlist, expected content types, response-size limits,
  and the provider runtime policy.
- Policies are issued only by a per-scan trusted `FetchPolicyAuthority`.
  The authority registers source-bound policies in a trusted process
  registry; `SafeHttpClient` holds no authority capability and validates
  registered policies at the network-fetch boundary. Altered, untrusted,
  revoked, forged, or cross-source policies fail closed. Connector code is
  statically checked for authority imports, private-attribute access, and
  dynamic authority access.
- `Accept` and `Content-Type` are validated. JSON and text media types are
  separated. `identity`, `gzip`, and `deflate` encodings are supported
  with encoded and decoded size limits; other encodings are rejected.
- Per-source and per-scan deadlines are enforced through a trusted,
  immutable execution budget bound out-of-band on the HTTP client by scan
  orchestration. Every transport entry derives its deadline internally from
  that bound budget; a connector-supplied `Deadline` is not accepted. DNS,
  rate-limit waiting, connect, TLS, headers, body reads, redirects, and
  retries consume the same budget. Missing, expired, revoked, foreign, or
  mismatched budgets fail closed before network activity. Slow and stalled
  responses fail closed.
- Ambient proxy environment variables are not used. The production
  transport is proxy-free; test-only `httpx` clients set
  `trust_env=False`.
- Provider rate limiting, bounded retries, `Retry-After`, and circuit
  breaking are process-local. They are not distributed across multiple
  workers.
- Python cannot provide an absolute security boundary against arbitrary
  malicious code running in the same process. Policy issuance is separated
  from connector-visible client state, and the static guard rejects public
  and private authority access patterns, but a compromised in-process
  module could still mutate interpreter/module state.
- Provider error text is redacted before persistence/logging; response
  bodies, sensitive headers, tokens, email addresses, internal IPs, and
  URL query values are not exposed.

Stage 1 limitations:

- A blocking libc `getaddrinfo` call cannot be forcibly cancelled. DNS
  lookups run in a small bounded worker pool; a timed-out lookup may
  briefly hold a worker, and saturation fails closed.
- Certificate pinning is not implemented. TLS hostname and certificate
  chain verification are enabled, but the selected CA store is the system
  trust store.
- HTTP/2 and connection reuse are disabled for pinned fetches. This
  favors security clarity over throughput.
- Explicit forward proxies are not supported. Ambient proxy environment
  variables are not used by the pinned transport.
- Content-type enforcement, encoded/decoded response limits, request and
  scan budgets, and process-local provider rate limiting/circuit breaking
  are enforced in Stage 2. Distributed provider state remains future work.

## Execution budget and connector restrictions (H-03 3A/3B)

- `ExecutionBudget` is immutable and binds a scan id, a source id, and
  absolute scan/source deadlines. `ExecutionBudgetAuthority` issues it; only
  scan orchestration holds that capability.
- The orchestrator binds the budget to `SafeHttpClient` out-of-band before
  invoking a connector, and clears it after that source. Expected scan/source
  identifiers come from orchestration state, never from connector input.
- Every transport entry revalidates the bound budget and the H-01 registered
  policy before DNS or network work. The deadline is derived internally from
  the budget; callers cannot supply or widen it. Revocation is rechecked on
  each fetch and redirect hop.
- Connectors receive the budget for read-only introspection only. They must
  use the public `fetch_json`/`fetch_text` methods. They must not bind,
  replace, alter, or reuse budgets, construct clients, or call private
  transport or DNS helpers.
- The W-02 static guard rejects connector imports/access to policy and budget
  authorities, private transport methods, client factories, DNS/pinning
  helpers, and `dataclasses.replace` policy-widening patterns. The guard is a
  static best-effort check, not a Python sandbox.
- Same-process limitations remain: a compromised in-process module could
  still use reflection or interpreter state to bypass the guard. Hard
  cancellation/process isolation remain future work (H-03 3D).

## Ingestion limits and partial results (H-03 3C)

All connector results pass through one central guard
(`ingestion_limits.guard_connector_postings`) before persistence. The guard
does not trust connector-reported counts, metadata, `max_postings`, or
completeness flags.

- Per-source acceptance limit: configured
  `JOB_DISCOVERY_MAX_POSTINGS_PER_SOURCE` (default 500), clamped to a hard
  ceiling of 5,000. The guard inspects at most `effective_limit + 1`
  results; the extra result is used only to detect truncation. Unbounded
  generators cannot be exhausted.
- Per-scan acceptance limit: `JOB_DISCOVERY_MAX_POSTINGS_PER_SCAN`
  (default 5,000), clamped to a hard ceiling of 20,000. The remaining scan
  budget is passed to each source.
- Source `config` JSON is never used to raise these limits.
- Field limits: title 300, location 300, city/region 200, country code 2,
  employment type 64, department 200, salary 200, external posting ID 255,
  and source/apply URLs 1,000 characters. Company name is admin/DB
  controlled and limited to 200 characters. There is no dedicated seniority
  column; seniority-like content is bounded description/metadata.
- Description: `JOB_DISCOVERY_MAX_DESCRIPTION_CHARS` (default 20,000) is the
  stored/flagged text cap. Raw descriptions above
  `JOB_DISCOVERY_MAX_RAW_DESCRIPTION_CHARS` (default 1,000,000; hard
  5,000,000) are rejected before HTML parsing.
- Metadata: at most `JOB_DISCOVERY_MAX_METADATA_ENTRIES` entries (default
  100; hard 1,000), depth (default 4; hard 10), and
  `JOB_DISCOVERY_MAX_METADATA_BYTES` serialized bytes (default and hard
  10,000). Only JSON scalar/list/dict values are accepted; sets, bytes,
  custom objects, and non-finite floats are rejected. Metadata exceeding
  any limit rejects that posting.
- URLs must be HTTPS, must not contain credentials, and must pass the
  existing URL safety policy. Malformed source/apply URLs reject the
  posting; `apply_url` is never persisted when invalid.
- Duplicate handling: within one source, duplicate external posting IDs are
  kept once (first occurrence) and counted. Across sources, rows are never
  merged; existing per-source ownership and the dedupe fingerprint counter
  are preserved.
- Partial results: truncation or any rejected posting makes the batch
  incomplete. The source is recorded as `failed` with error code
  `ingestion_partial`, accepted valid postings in the batch are still
  persisted, missing postings are not marked stale, and the scan cannot be
  reported as `completed` (it becomes `completed_with_errors` or `failed`).
  `postings_fetched` is the bounded inspected count; created/updated/
  unchanged/duplicate counters cover the accepted subset.
- A connector's `complete=False` suppresses stale marking; it is not by
  itself an ingestion-validation failure, preserving the existing lifecycle.
- The central guard applies to every connector. A connector cannot opt out,
  and future connectors inherit these limits automatically.

Remaining limitations: a connector can still allocate a large list before
returning it (the guard bounds processing, not connector allocation); hard
cancellation is Stage 3D; nested metadata is bounded but arbitrary JSON is
not otherwise interpreted; and no per-tag or seniority columns exist.

## Cancellation, deadlines and terminal states (H-03 3D)

> **Phase 0 scope decision.** H-03 Stage 3D is formally narrowed to a
> **write-time deadline** and deadline defence-in-depth under the current
> trusted application/database boundary. It does **not** claim strict
> commit-time enforcement with the current shared application/owner database
> role. The approved dedicated persistence-service architecture is recorded
> in `docs/16_Job_Discovery_Persistence_Boundary.md`; it is not implemented
> in Phase 0.

- `POST /job-discovery/scans/{id}/cancel` is available to the verified owner
  of a running manual scan. Cancellation wins only when no source result has
  committed. It atomically sets the scan to `status="failed"`,
  `error_summary="Scan cancelled."` while the row is still `running`;
  repeated or post-terminal attempts return `409`. If any source result is
  already committed (`sources_succeeded` or posting counters), cancellation
  returns `409` and persistence wins; the scan is never relabelled as
  cancelled. Cross-user attempts return `404`.
- Cancellation is cooperative and process-aware. The orchestrator checks a
  process-local cancellation event and the persisted terminal status before
  each source, before connector execution, after connector return before
  ingestion, inside the ingestion guard/ingest loops (event and deadlines),
  before source persistence, and before final state transitions. Late
  connector results are discarded and are never ingested.
- Deadlines are checked at the same points. A scan-wide deadline expiry
  before any result commits produces a timed-out terminal state; once
  results commit, persistence wins and the scan reports completed/partial.
  A source deadline expiry fails only that source and prevents late
  ingestion. A blocking Python/native connector cannot be forcibly
  interrupted by an in-process event or deadline; it is abandoned logically
  and its late result is discarded.
- **PostgreSQL write-time guards are installed by migrations `0013` and
  `0014`.** At source start the backend anchors a source deadline to
  `clock_timestamp()`. Before guarded writes it installs that absolute
  deadline as a transaction-local setting. Deferred constraint triggers on
  `job_scans`, `job_postings` and `job_scan_sources` validate the deadline
  with database time. The trigger also installs
  `idle_in_transaction_session_timeout` and `statement_timeout` for the
  remaining budget; PostgreSQL 17+ additionally installs
  `transaction_timeout`.
  - **Write-time guarantee:** protected writes performed through the current
    application path are rejected when the deadline has already expired or
    the required context is missing. Trigger validation failures roll back
    postings, source-success rows, counters and stale marking together.
  - **Commit-time limitation:** the current application uses the database
    owner role. That role can reset timeout settings, forge the deadline
    context, force `SET CONSTRAINTS ALL IMMEDIATE`, keep a transaction alive
    with repeated short statements, and alter or disable guards. Therefore
    `0013`/`0014` cannot provide a strict commit-time deadline against a
    compromised or arbitrary application/database client. A deferred trigger
    validation point is not physical WAL durability.
  - Migration `0014` is a **forward recovery path**. An environment that
    applied an earlier draft of `0013` must run `0014` (or rebuild) to obtain
    the mandatory-context, timeout and guard definitions. The application
    catalog verification fails closed if the expected function/trigger
    definitions are absent.
  - The guard remains mandatory for protected writes and admin stale-marking
    installs a bounded maintenance deadline; these protections are retained.
- **The guard is mandatory for protected writes.** Posting inserts/updates,
  source-success inserts/updates, and scan success/posting-counter updates
  raise `job_discovery_deadline_context_missing` if no trusted deadline
  context was installed. Failure/skipped source bookkeeping and terminal
  maintenance writes remain allowed. Admin stale-marking installs a short
  database maintenance deadline so it cannot bypass the posting guard.
- **The application verifies PostgreSQL catalogs before scan creation and
  immediately before protected persistence.** Verification checks the guard
  function schema/body/return type and all three trigger names, tables,
  functions, event masks, enabled state and deferred state. Missing,
  disabled, misattached or downgraded guards return HTTP `503` or fail the
  source before any protected write. Verification does not rely on
  `alembic_version`.
- **The PostgreSQL watchdog is an early-abort aid, never the sole
  boundary.** It captures the source backend's PID, database, user and
  `backend_start`, verifies that identity again in `pg_stat_activity`, and
  terminates only an open transaction. It records firing only when
  termination reports success. It is defence-in-depth; it is not a strict
  commit-time guarantee against an application/owner role that can delay,
  reset settings or run arbitrary SQL. PostgreSQL runtime coverage is opt-in
  through `JOB_DISCOVERY_PG_TEST_URL` and must use a disposable database,
  never a shared or production instance.
- **Downgrading the guard migrations removes the guard and therefore
  blocks new scans.** The application does not silently fall back to
  unguarded operation.
- **SQLite concurrency testing uses an explicit opt-in mode.** The
  `sqlite_explicit_transactions` setting defaults to `False`; only the
  Job Discovery test helper enables it. This gives those tests reliable
  SAVEPOINT rollback, WAL and explicit BEGIN without changing transaction
  behaviour for other domains. PostgreSQL uses native transactions and
  `SELECT ... FOR UPDATE` row locks and ignores the flag.
- **Process isolation was assessed but not implemented in Stage 3D.** The
  connector contract passes live `SafeHttpClient`, `FetchPolicy` and
  `ExecutionBudget` objects and returns Python model objects; a subprocess
  boundary would require a new serializable connector protocol, secret and
  environment isolation, bounded output transport, worker lifecycle/cleanup
  and a new execution dependency. Those changes are larger than this stage.
  Cooperative cancellation, PostgreSQL write-time guards and terminal
  persistence are implemented; strict commit-time enforcement awaits the
  approved dedicated persistence-service boundary. Worker-process isolation
  and hard termination of a blocked connector thread remain future
  architecture work (Stage 3E).
- Terminal states are exposed through the existing `status` plus a
  read-model `terminal_reason`:
  - `completed`: `status="completed"`.
  - `partial`: `status="completed_with_errors"`, or `status="failed"` with
    persisted/unchanged postings; incomplete provider or ingestion-partial
    sources also produce partial outcomes.
  - `failed`: `status="failed"` with no persisted results.
  - `timed_out`: scan-wide deadline expired before any result committed;
    status is failed, with `error_summary="Scan timed out."`. Once results
    are committed, persistence wins and the scan reports `completed` or
    `partial` instead, so committed data is not labelled as timed out.
  - `cancelled`: `status="failed"`, `error_summary="Scan cancelled."`.
- A connector returning `complete=False` no longer appears fully successful:
  its accepted results may be retained, but the source is recorded as
  `failed` with `error_code="provider_incomplete"`, missing postings are not
  marked stale, and the scan becomes partial/failed.
- Terminal writes are serialized by the scan row lock and require
  `status='running'`, so an existing cancelled/completed/failed terminal
  state is not overwritten by a late worker.
- Failure and skip handler outcomes are persisted under the same scan lock.
  If the scan is already terminal or cancellation was requested, the handler
  defers to finalization, which records unprocessed sources as skipped. This
  prevents post-terminal handler writes and duplicate source rows.
- The in-process cancellation event is process-local; the persisted terminal
  status is the cross-process signal and is checked at source/ingestion
  boundaries. A different worker sees a cancellation only at its next DB
  checkpoint. A connector that blocks forever can leave its worker thread
  blocked even though the scan row is terminal; only process isolation/hard
  termination can reclaim it.

### Current trust assumptions

- The FastAPI application is trusted to use its database credentials
  correctly. The current backend connects with the database owner role
  (`0011` explicitly documents this) and that role bypasses RLS.
- RLS and revoked `PUBLIC`/`anon`/`authenticated` grants protect against
  external Supabase Data API access, not against the application owner
  role.
- The application process can directly write all protected tables, change
  session/transaction settings, alter/disable triggers/functions, and use
  direct SQL. The database guards therefore defend against accidental
  application paths and unprivileged callers, not against a compromised
  application credential.
- Strict commit-time enforcement is not claimed. The current guarantee is
  write-time rejection and terminal-state consistency under this trusted
  boundary.

### Approved persistence-service direction

Phase 0 records, but does not implement, a dedicated persistence service:
the FastAPI API will eventually have no protected-table write credentials;
a separate persistence service will own protected database credentials and
transaction/commit decisions. The detailed Phase 1/2 design, role model,
API, authentication, deadline ownership, cancellation semantics, audit,
retry strategy, migration sequence and test plan are in
`docs/16_Job_Discovery_Persistence_Boundary.md`.

The existing `0013`/`0014` guards, mandatory context, catalog verification
and cancellation/persistence winner semantics are retained as
defence-in-depth during the transition.

## API

All routes are under `/api/v1/job-discovery/`.

| Method | Route | Access |
|---|---|---|
| `GET` | `/companies` | verified |
| `GET` | `/companies/{id}` | verified |
| `POST` | `/companies` | verified admin |
| `PATCH` | `/companies/{id}` | verified admin |
| `POST` | `/companies/{id}/sources` | verified admin |
| `GET` | `/companies/{id}/sources` | verified admin |
| `GET` | `/sources` | verified admin |
| `GET` | `/sources/{id}` | verified admin |
| `PATCH` | `/sources/{id}` | verified admin |
| `POST` | `/sources/{id}/approve` | verified admin |
| `POST` | `/sources/{id}/reject` | verified admin |
| `POST` | `/sources/{id}/disable` | verified admin |
| `GET` | `/jobs` | verified |
| `GET` | `/jobs/{id}` | verified |
| `POST` | `/scans` | verified |
| `GET` | `/scans` | verified (own) |
| `GET` | `/scans/{id}` | verified (own; 404 otherwise) |
| `POST` | `/scans/{id}/cancel` | verified (own; 409 if terminal) |
| `GET` | `/admin/scans` | verified admin |
| `GET` | `/admin/scans/{id}` | verified admin |

## Scan behaviour

- Scope may be all approved sources, one company, or one source.
- The per-scan source cap is enforced before a scan row is created.
- If no selected source has a registered connector, the endpoint returns
  `503` and creates no scan.
- Mixed connector availability produces `completed_with_errors`; missing
  sources are recorded as `skipped` with `connector_unavailable`.
- A source fetch that succeeds with `complete=true` may mark unseen
  postings `stale`. Partial/incomplete fetches never mark postings stale.
- Re-scanning unchanged data is idempotent: `created=0`, `updated=0`,
  `unchanged=N`.
- Cross-source duplicates are counted by fingerprint and retained as
  separate source rows; Phase 1 does not auto-merge or delete them.

## Configuration

Optional non-secret settings:

```text
JOB_DISCOVERY_USER_AGENT
JOB_DISCOVERY_HTTP_TIMEOUT_SECONDS
JOB_DISCOVERY_DNS_TIMEOUT_SECONDS
JOB_DISCOVERY_CONNECT_TIMEOUT_SECONDS
JOB_DISCOVERY_TOTAL_TIMEOUT_SECONDS
JOB_DISCOVERY_MAX_DNS_ADDRESSES
JOB_DISCOVERY_MAX_CONNECTION_ATTEMPTS
JOB_DISCOVERY_MAX_POSTINGS_PER_SOURCE
JOB_DISCOVERY_MAX_DESCRIPTION_CHARS
JOB_DISCOVERY_MANUAL_SCAN_COOLDOWN_SECONDS
JOB_DISCOVERY_MAX_SOURCES_PER_SCAN
JOB_DISCOVERY_MAX_REDIRECTS
JOB_DISCOVERY_MAX_RESPONSE_BYTES
JOB_DISCOVERY_MAX_ENCODED_RESPONSE_BYTES
JOB_DISCOVERY_MAX_DECODED_RESPONSE_BYTES
JOB_DISCOVERY_SCAN_BUDGET_SECONDS
JOB_DISCOVERY_SOURCE_BUDGET_SECONDS
JOB_DISCOVERY_PROVIDER_REQUESTS_PER_SECOND
JOB_DISCOVERY_PROVIDER_BURST
JOB_DISCOVERY_PROVIDER_MAX_RETRIES
JOB_DISCOVERY_PROVIDER_BACKOFF_BASE_SECONDS
JOB_DISCOVERY_PROVIDER_BACKOFF_MAX_SECONDS
JOB_DISCOVERY_PROVIDER_CIRCUIT_FAILURE_THRESHOLD
JOB_DISCOVERY_PROVIDER_CIRCUIT_RESET_SECONDS
```

No provider credentials are configured in Phase 1.
