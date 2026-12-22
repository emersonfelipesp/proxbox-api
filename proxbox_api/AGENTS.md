# proxbox_api Directory Guide


## Interactive Execution Boundary

Read `docs/operations/interactive-rpc-boundary.md` before changing interactive
admission, SSH or console acquisition, synchronization WebSocket dependencies,
or shutdown ownership. `PROXBOX_EXECUTION_MODE` is process-pinned and defaults
to `rpc_only`; `PROXBOX_EXECUTION_GENERATION` has no generated default. Denial
must occur before eager providers and must also protect capability consumption.
Explicit legacy mode preserves authentication, endpoint restrictions, host-key
pins, and private console TLS/authentication. Keep local readiness scoped and
`aggregate_ready=false`; companion services and fleet coordination are separate
required capabilities. Never add a hot activation endpoint or silently restore
legacy behavior. Preserve native and mounted-ASGI ordering/cancellation tests,
including dependency-upgrade verification, and both language versions of the
documentation.

## Workspace Context

This file lives at `<repository-root>/proxbox_api/CLAUDE.md` inside the `personal-context` workspace.
Workspace guidance: `/root/personal-context/CLAUDE.md`.
Per-repo deep-dive: `/root/personal-context/claude-reference/proxbox-api.md`.
Submodule layout and cross-repo links: `/root/personal-context/claude-reference/dependency-map.md`.

---

## Purpose

Core FastAPI package for `proxbox-api`. This package owns application composition, route registration, client session factories, schemas, services, generated artifacts, and shared helpers.

## Package Map

- `app/` — application factory, bootstrap, CORS, exception handlers, cache routes, root metadata, full-update orchestration, and WebSocket handlers. See `app/CLAUDE.md`.
- `routes/` — FastAPI route packages for admin, NetBox, Proxmox, DCIM, virtualization, Proxbox plugin access, and sync helpers. See `routes/CLAUDE.md`.
- `services/` — synchronization workflows and reusable helper logic, including the typed Proxmox helper layer and VM reconciliation seam. See `services/CLAUDE.md`.
- `session/` — NetBox and Proxmox session factories, providers, and dependency aliases. See `session/CLAUDE.md`.
- `schemas/` — Pydantic request and response models for external and internal contracts. See `schemas/CLAUDE.md`.
- `enum/` — Proxmox and NetBox choice values used by schemas and routes. See `enum/CLAUDE.md`.
- `proxmox_codegen/` — crawler and generator pipeline that produces Proxmox contract artifacts. See `proxmox_codegen/CLAUDE.md`.
- `proxmox_to_netbox/` — schema-driven transformation from Proxmox payloads to NetBox payloads. See `proxmox_to_netbox/CLAUDE.md`.
- `generated/` — checked-in generated OpenAPI, model artifacts, and runtime route cache data. See `generated/CLAUDE.md`.
- `types/` — shared type aliases and protocol definitions. See `types/CLAUDE.md`.
- `utils/` — streaming, retry, logging, error handling, and WebSocket helper utilities. See `utils/CLAUDE.md`.
- `e2e/` — browser-backed test helpers and fixtures. See `e2e/CLAUDE.md`.
- `custom_objects/` — reserved area for custom NetBox object wrappers. See `custom_objects/CLAUDE.md`.
- `diode/` — experimental Diode sandbox integration. See `diode/CLAUDE.md`.
- `testing/` — test helper utilities including the Proxmox mock fixture (`proxmox_mock.py`).
- `templates/` — Jinja2 templates used by the admin route.
- `static/` — static assets bundled with the package.
- `test_*.py` — package-level smoke tests that run with the repository test suite.

## Runtime Boundaries

- `ssrf.py` returns immutable `ResolvedAddress` records rather than bare IP
  strings. Each record retains the address family, optional port, IPv6 flowinfo,
  and scope ID from `getaddrinfo()`. Apply SSRF policy to `address` only, but use
  the complete record for deduplication and outbound connection so identical
  link-local addresses on different interfaces remain distinct. Unspecified and
  non-global addresses remain fail-closed unless the established endpoint or
  operator policy explicitly permits them.

- `settings_client.py` permits metadata compatibility only after runtime HTTP
  404 and removes encryption_key from that response. Authorization, transport,
  and other runtime failures must not trigger fallback. HTTP 401/403 is a typed
  policy-authorization denial: retain the last known policy, or use strict SSRF
  defaults and fail `/health` with a secret-free
  `view_proxboxpluginsettings` remediation when no prior policy exists. Bounded
  waiters with no prior policy also use strict SSRF defaults. While this
  readiness failure is active, `/health` drives a one-second-budget refresh
  through the same ten-second failure cache and process-wide single-flight, so
  permission repair can restore readiness without application traffic or a
  restart. Refuse redirects
  before replaying the token and cap every response at 4 MiB. Keep one timeout
  allocation deadline, not a hard blocking-duration guarantee. Runtime key retrieval requires the plugin's active superuser
  or explicit per-user grant plus view access to the exact settings row.
  All ordinary settings results, caches, and overrides strip the root.

- `plugin_key_authority.py` owns the private, generation-bound runtime root
  transport. Capture immutable inputs from the default NetBox service facade.
  Do not select a root from arbitrary metadata or construct a decrypting facade
  during authorization. Require a fresh HTTP 200 with a bounded nonempty key for
  every plugin cryptographic acquisition. Refuse redirects and compressed or
  oversized responses; expose only fixed errors. Retired generations remain
  blocked until explicit source reset and default-facade reselection. An
  unchanged `PUT /netbox/endpoint/{id}` must stay a no-op (no re-encryption,
  commit, or invalidation); stored-secret comparison runs in a worker thread
  because decryption can call the authority. Delayed
  responses cannot republish retired material. Operator-selected environment
  and local roots keep their independent cache. See the configuration guide for
  the separate two-second result-acceptance window and cold-bootstrap requirements.
  Synchronous DNS and in-progress reads can exceed that window. Caller
  cancellation does not terminate a worker.

  `get_settings` separates cache coordination, facade construction, deadline-bound
  acquisition, and result publication. Release single-flight waiters on failure.
  Preserve the original absolute deadline during facade construction. Log a
  fixed classification instead of a raw facade exception.

- `proxbox_api.app.factory.create_app()` is the import-safe application assembly point. It validates auth-lockout policy/trusted-proxy process configuration, registers middleware (including `APIKeyAuthMiddleware`), mounts root/cache/full-update/WebSocket routes, and exposes the `app` object imported by `proxbox_api.main`; database/network bootstrap and default adjacent HMAC-key validation occur only when its lifespan starts.
- `auth.py` is the thin sync/async bcrypt validation adapter used by HTTP and WebSocket auth. It delegates every lockout transition to `services/auth_lockout.py`.
- `services/auth_lockout.py` owns validated credential/source policy, per-bucket plus global verification concurrency, trusted-proxy source normalization, server-keyed HMAC bucket identities, and one durable reservation row per bcrypt admission. A live verifier renews its fixed owner lease only until the persisted absolute deadline; capacity is reclaimable at that deadline and late bcrypt results are discarded without lockout mutation, while residual non-preemptible thread CPU may continue. Crash rows support exactly-once late finalization before their deadline and one-hour compaction. Rejected cohorts coalesce only their credential transition; every consumed rejection advances source abuse. Missing keys allocate no credential rows and IPv6 sources aggregate at `/64`. Failure rows use independent bounded credential/source partitions, but saturation never controls admission: every request stays within the same per-source/global verification pool. Saturated partitions evict only safe expired rows; an unpersistable rejection fails closed and advances bounded aggregate accounting. Authenticated key create/reactivate paths serialize against the active-key cap, and each verification scans only the oldest configured number of active hashes so legacy over-limit databases retain a bounded recovery path. Credential isolation applies until the deliberately higher shared source-abuse threshold is exhausted. Runtime identity replacement validates material and its database-bound fingerprint before atomically swapping the pinned key, so a failed replacement cannot erase a serving generation's identity. The service exposes label-free capacity/row/in-flight/orphan/compaction metrics and safe local selectors.
- `auth_lockout_cli.py` requires an explicit existing database for local `list`, `clear`, and identity-key recovery operations. `list` opens SQLite read-only, no command initializes/migrates schema, output is limited to source context and documented 12-character identifiers, and `rebind-key` requires an existing private replacement file plus an exclusive offline runtime lease. Recovery requires all current bucket/reservation/metric/key-binding tables and columns, atomically clears incompatible buckets and reservations, and advances the binding generation (or recreates generation 1 when a lost binding is being recovered).
- `database.py` owns the typed SQLite resolver, fail-closed legacy candidate/auth-history guard, exact/audited one-start override plus durable consumption marker, persistent startup advisory lock, fatal WAL/write probe and migration inspection, lifecycle-managed engines, endpoint/API-key records, bounded auth-lockout tables, HMAC-key generation binding, standalone browser-console relay rows, and durable aggregate counters. `BrowserConsoleRelaySession` contains only a token digest, timestamps, and one Fernet ciphertext; creation and consumption remain serialized under `BEGIN IMMEDIATE`, and startup validates its `expires_at` index. `ProxmoxEndpoint.allow_packer_template_builds` is a separate default-off capability, repaired as false on legacy tables and subordinate to `allow_writes`; do not backfill it permissively. The versioned lockout schemas leave the legacy IP-only table intact for rollback and validate required columns/types/keys/constraints under `BEGIN IMMEDIATE`. The `.startup.lock` covers the busy-timeout-first WAL probe, engine/table creation, complete bucket/reservation/metric/key-binding validation, and every migration across processes; key validation pins the HMAC material in process memory so post-start source mutation cannot change identities. Each live worker then holds a shared `.runtime.lock` lease so offline identity-key recovery cannot race request handling. Generation-bound process-local ownership tokens reference-count overlapping FastAPI lifespans. Existing owners reuse the initialized target without rerunning schema or identity setup. The shared async engine uses `NullPool`, allowing independent connections on overlapping lifespan event loops without carrying pooled loop state between them. Only the final release disposes both engines; a condition-protected transition keeps new acquisitions blocked and retains the runtime lease and identity until repeated-cancellation-resistant disposal finishes, while failed first-owner acquisition rolls back partially constructed state. Blocking lifecycle waiters use a dedicated single-worker executor, while synchronous engine disposal and transition finalization use a separate dedicated cleanup executor; neither consumes the event loop's default executor, and waiters cannot starve the work that wakes them. Both engine disposals are attempted independently. Any disposal failure keeps the runtime lease and identity pinned, wakes waiters with a process-poisoned restart requirement, and forbids database reuse in that process. Sync and async engines install the busy timeout before inspecting/negotiating WAL. Use typed accessors after lifespan startup; do not hide legacy/stat or inspection failures, accept raw `?` URL delimiters, delete override markers to re-arm bootstrap, dispose a runtime with active owners, recover a poisoned runtime without restarting, or split the serialized boundary.
- `routes/proxmox/console.py` preserves the private service-only session broker and owns the standalone browser create/WebSocket boundaries. Reusable state, encryption, RFB 3.8 mediation, and bidirectional relay logic belong in `services/console_relay.py`; the process-wide RPC-only boundary belongs in `services/interactive_policy.py`, while the separate endpoint-policy seam remains in `services/console_relay_policy.py` and is called at create and consume.
- `session/netbox.py` and `session/proxmox.py` own client construction and dependency wiring. Route handlers should use these dependencies instead of creating clients inline.
- `services/sync/`, `services/sync/reconciliation/`, and
  `routes/virtualization/virtual_machines/` handle the main Proxmox-to-NetBox
  sync flow, including VM operation-queue classification, per-object journal
  tracking, and stream progress.
- `services/sync/task_history.py` owns node-archive task collection and global
  NetBox reconciliation. VM routes pass successful VM IDs to it once;
  full-update disables the VM-stage default and runs its dedicated aggregate
  once. Keep endpoint-aware identity and degraded-result semantics at this
  service boundary.
- `proxmox_to_netbox/` is the normalization boundary. Parsing and conversion must happen in schemas and mappers, not in route handlers.

## Key Data Flow

1. Lifespan startup resolves one guarded absolute SQLite target, acquires its persistent sibling lock, verifies WAL/write capability, creates tables/runs all migrations, and then bootstraps the default NetBox session unless skipped. Database verification and the complete interprocess lock boundary are never skipped.
2. Routes resolve NetBox or Proxmox clients through dependency aliases.
3. Service modules fetch source data, normalize it through schemas, and create or update NetBox objects.
4. Full VM sync prepares Proxmox VM state plus a NetBox snapshot, then calls
   `proxbox_api.services.sync.reconciliation.build_vm_operation_queue()` to
   classify `CREATE`, `GET`, and `UPDATE` operations before dispatch.
5. Sync write sites persist reflection state in netbox-proxbox typed sync-state
   sidecars through `services/sync/sync_state_writer.py`. Sidecar payloads come
   from live VM, device, cluster, interface, and disk values and remain
   best-effort for older plugin builds. Sync reads for VM identity and orphan
   last-run state go through `services/sync/sync_state_reader.py`; there is no
   custom-field fallback.
6. Route handlers translate those workflows into HTTP, SSE, or WebSocket responses.
7. Generated Proxmox routes are mounted from bundled schemas at lifespan
   startup and may fail open or fail closed depending on
   `PROXBOX_STRICT_STARTUP`. User-schema discovery and the runtime generation
   routes require the development-only `PROXBOX_RUNTIME_CODEGEN_ENABLED=true`
   process opt-in.

## Orphan VM lifecycle

`services/sync/orphan_sweep.py` treats `delete_orphans` as a reversible marker
workflow. Enabled full updates PATCH stale Proxbox-discovered QEMU/LXC records
with `status=decommissioning` and the `proxbox-soft-deleted` tag; they never
call NetBox DELETE. Re-adoption clears only that marker and preserves all other
tags. The paired NetBox plugin owns the permission-gated human bulk-delete page.
The sweep also runs from the standalone `GET /virtualization/virtual-machines/orphans/sweep`
routes for callers that drive each stage separately; it can be scoped to Proxmox
endpoint IDs and is skipped when the VM stage failed or the sidecar state cannot
be verified. See `routes/virtualization/virtual_machines/CLAUDE.md`.

## Extension Guidance

The `operation_inventory/` package is developer-only mounted-route evidence,
not a runtime service. Read its scoped guide before changing the pinned lazy
router adapter, strict contracts, source provenance or coverage readiness.
Invoke it only through `scripts/mounted_operation_inventory.py`; never import
the extractor from lifespan, startup, request dependencies or managed handlers.

- Keep route modules thin and move reusable logic into services or utility modules.
- Add new request and response models to `schemas/` before wiring route code.
- Keep generated artifacts and contract snapshots out of manual edits unless you are debugging the generator.
- Preserve ASCII-only documentation and source text unless a file already requires otherwise.
- Prefer `ProxboxException` for expected API failures and `logger` for operational messages.
- When adding new sync behavior, keep WebSocket and SSE payload shapes aligned.
- Keep typed sidecar writes best-effort for sidecar API 404/501 responses and
  transient failures. Build them from live synchronization values without
  constructing a NetBox `custom_fields` payload.
- Read reflection state through `sync_state_reader.py`. Reads are sidecar-only;
  do not add a custom-field fallback.
- Task-history identity is stricter than a best-effort display read: load the VM
  identity sidecars once, join by `virtual_machine`, and treat each present row
  as authoritative. A malformed, incomplete, duplicate, or unavailable relevant
  sidecar is a fatal sync boundary.
- Keep deterministic reconciliation logic in `services/sync/reconciliation/`.
  Do not re-grow operation-queue diffing inside VM route modules.
- For new runtime tunables, prefer a `ProxboxPluginSettings` field on the
  `netbox-proxbox` side over a fresh `PROXBOX_*` env var. Read it through
  `proxbox_api.runtime_settings.get_int / get_float / get_bool / get_str`, which
  resolves env > plugin settings > default with a 5-minute cache. See
  [top-level `CLAUDE.md` → Environment Variables → Adding a new tunable](../CLAUDE.md)
  for the full policy and `.env` keep-list.

## NetBox base path

`NetBoxEndpoint.base_path` is the URL sub-path of NetBox (`""` or `/segment`).
`proxbox_api/netbox_base_path.py` owns all conversions. NetBox returns URLs that
contain the prefix, and the SDK client adds the base URL again. Always pass a
path taken from a NetBox URL through `strip_base_path()`. Compare a returned URL
with `f"{base_path_for_api(nb)}/api/..."`, never with a root-relative literal.
New fields that change the connection must also be in `_CONNECTION_FIELDS` in
`routes/netbox`, or an update is classified as unchanged and is not stored.
