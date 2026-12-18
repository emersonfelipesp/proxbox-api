# tests/ Directory Guide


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

This file lives at `<repository-root>/tests/CLAUDE.md` inside the `personal-context` workspace.
Workspace guidance: `/root/personal-context/CLAUDE.md`.
Per-repo deep-dive: `/root/personal-context/claude-reference/proxbox-api.md`.
Submodule layout and cross-repo links: `/root/personal-context/claude-reference/dependency-map.md`.

---

## Purpose

Unit, integration, and end-to-end tests for the `proxbox_api` backend package. All tests run against the `proxbox_api` package with dependency-injected mocks for NetBox and Proxmox sessions. The `tests/e2e/` subdirectory holds API-level end-to-end tests that wire the full FastAPI app to a `proxmox-sdk` mock (HTTP container or in-process backend) — they use `httpx.AsyncClient`, not Playwright.

## Test File Index

`operation_inventory/` owns the independent mounted-route oracle, strict wire
and coverage validation, all twenty-two inputs and fifteen reachable states,
generated/optional completeness, source provenance, subprocess isolation,
documentation rendering and drift mutations. Its expected route counts and
normalization cases must not be derived from production constants. Keep the
real nested HTTP/WebSocket/mount oracle and explicit collision occurrences.

`test_generated_write_boundary.py` provides the independent generated-proxy mutation denial matrix. It uses application authentication and checks that denied requests never resolve a target across explicit versions, aliases, in-process reuse, disk-cache reload, and forced rebuild. Keep its expected methods independent of the production policy. The exhaustive generated route suite forwards only reads and asserts no upstream mutation calls.

| File | What it tests |
|------|---------------|
| `proxmox/test_console_route.py` | Private console-session broker: strict mode schema, endpoint loading, QEMU/LXC `vncproxy`/`termproxy` routing, ticket/port normalization, URL encoding, API-token and password-session WebSocket authentication, TLS policy, and sanitized failures. Keep aligned with `docs/api/console-sessions.md`. |
| `proxmox/test_browser_console_relay.py` | Explicit-legacy standalone browser console relay: supported mode matrix, HTTPS Origin validation and exact binding, Fernet-only shared SQLite state, atomic one-use consumption across sessions, expiry/replay/capacity/length bounds, URI-free token subprotocol transport, access-log/query-token checks, redirect credential non-replay, policy seams, `binary` negotiation, RFB 3.8 VNC authentication mediation, binary/text frame relay, deterministic cancellation/cleanup, malformed payloads, and secret-safe failures. Default RPC-only pre-provider denial is covered by `test_interactive_boundary.py`. |
| `test_interactive_guard_mutations.py` | Explicit guard-removal mutation oracles for every guarded ASGI creator and consumer surface, independent SSH creator and consumer service checks, synchronization authentication-before-provider ordering, and post-wait SSH and console quiesce rechecks. Each mutation must reach its named effect sentinel; a setup error or an unrelated refusal is not equivalent evidence. |
| `test_proxmox_influx_metrics.py` | Bounded structured Flux generation, destination controls, upstream and normalized response-byte limits, response normalization, and secret-safe Influx failures. |
| `test_proxmox_metrics_pull.py` | Fixed `cluster/metrics/export` routing, endpoint selection, request and response bounds, filtering, deterministic sorting/deduplication, session closure, authentication, and secret-safe pull failures. |
| `conftest.py` | Global fixtures: test DB engine, sync TestClient (`test_client`, `auth_test_client`), async client (`authenticated_client`), dependency overrides, fake NetBox session, auth headers, `proxbox_log_capture` (records from the non-propagating `proxbox` logger; filter by `levelno`, since the console formatter rewrites `levelname`) |
| `fixtures.py` | Shared reusable fixtures imported by multiple test modules |
| `test_admin_logs.py` | In-memory log buffer routes (`/admin/logs`) |
| `test_api_routes.py` | API route integration tests (request/response contracts) |
| `test_netbox_reachability_probe.py` | Short-timeout NetBox status probe response, credential redaction, fingerprinted recent-result cache, fail-fast sync dependency, repeated-cancellation closure, and stalled-close deadline contracts |
| `test_backups_vm_sync.py` | VM backup discovery and sync workflow, including strict vs lenient selection: lenient estate/list runs drop VMs with incomplete, duplicated, shared-owner, or unavailable-owner ownership with warnings and `degraded`, never delete a dropped VM's NetBox backups, and strict single-VM routes fail closed |
| `test_bridge_interfaces.py` | VM bridge interface mapping and reconciliation |
| `test_bulk_sync_error_accounting.py` | Per-batch error tallies for bulk VM sync paths |
| `test_credentials.py` | Credential encryption/decryption round-trip, independent operator-key caching, and refusal to bootstrap a decrypting session during root acquisition |
| `test_plugin_key_authority.py` | Actual private authority transport and generation registry with synthetic in-memory responses: warm-cache revocation, no fallback or metadata poisoning, response and deadline bounds, rotation, source retirement, delayed publication, and cancellation |
| `test_sensitive_provider_authority.py` | Actual database credential parser with synthetic endpoints: separate fresh root authority, legacy plaintext revocation, no metadata-root substitution, and off-event-loop parsing |
| `test_netbox_api_cache_lifecycle.py` | Actual facade cache ownership, credential rotation, invalidation, late construction, root retirement, and cold encrypted-token bootstrap refusal |
| `ceph/test_v2_orchestration.py` | Ceph v2 HTTP safety contract: exact endpoint/session/node, real mapped `netbox-ceph` request, strict per-pair payloads, durable plan, actor/approval binding, recursive persistence/API/SSE exception/non-JSON redaction, unique node-consistent UPIDs, expiry/tamper/replay, audit recovery, and read-only reconcile |
| `ceph/test_v2_proxmox_writer.py` | Proxmox Ceph writer mapping, exact no-fallback node binding, typed live node-membership refresh and secret-safe failure boundary, post-gate owner CAS before dispatch, immutable timing normalization, deadline-bounded status calls/sleeps, strict payload rejection, SDK-proven synchronous completion typing, independent gate/heartbeat sessions, and exhaustive common per-mutation gate coverage |
| `ceph/test_v2_approval_concurrency.py` | Atomic approval race, same/cross-endpoint sequential/concurrent provider-global task-claim uniqueness, dedicated real AsyncSession gate/audit failure matrix, double/triple-cancellation-safe dispatch/task/synchronous/cancellation evidence, persisted lease-duration heartbeat behavior, database-clock delayed-CAS rejection, inherited custom/duck adapter dispatch compatibility, expiry recovery, and stale-worker rejection; exact AsyncSession path runs on CI Python 3.12 and has a narrow local Python 3.14 aiosqlite skip |
| `test_core_utility_contracts.py` | Deterministic contracts for error conversion, type guards, NetBox helpers, and WebSocket utility boundaries |
| `test_database_startup.py` | Typed SQLite path/URL resolution, raw-query truncation refusal, inaccessible/default/explicit legacy-auth guard, canonical claim validation, single-worker audited override/marker/reuse refusal, four-process override rejection and schema serialization, fatal migration/post-schema reads, WAL/write rollback, runtime lease, read-only failures, import safety, failed-acquisition rollback, simultaneous success/failure publication with later-generation recovery, overlapping lifespan ownership, distinct-event-loop HTTP database access through an unpooled async engine, default-executor saturation resistance, secondary identity reuse, repeated-cancellation resistance across acquisition/disposal/finalization, disposal-failure poisoning, and primary-error preservation contracts |
| `test_endpoint_crud.py` | Authenticated HTTP CRUD coverage for NetBox and Proxmox endpoint routes |
| `test_ensure_device_overwrite_flags.py` | `_ensure_device` overwrite-flag plumbing for cluster/storage/node-interface/IP tag groups |
| `test_error_handling.py` | Exception hierarchy and HTTP error response shaping |
| `test_fetch_concurrency_kwarg.py` | `PROXBOX_FETCH_MAX_CONCURRENCY` and per-call concurrency overrides |
| `test_generated_proxmox_routes.py` | Runtime registration of generated Proxmox proxy routes |
| `test_full_update_node_interfaces_flag.py` | Regression: `/full-update` and `/full-update/stream` forward the resolved `behavior_flags` (including `sync_node_interfaces`) to `create_all_device_interfaces`, for both flag values, and resolve the plugin's flat `true`/`false` overwrite and behavior flag query (partial flags, unrelated keys, and an unknown newer flag) without a 422 |
| `test_vm_filter_selection_modes.py` | `SelectionMode` for `vm_filter`: lenient mixed-list drops (incomplete, duplicate, no sidecar, unresolvable cluster, no live resource, shared owner, ambiguous live match) with reasons and warnings, strict first-failure raise, all-bad lenient result, and the failures that stay fatal in every mode |
| `test_staged_selection_http.py` | Mounted-app (`auth_test_client`) REST and SSE reporting of dropped VMs (`degraded` plus `warnings`) for snapshots, backups, VM interfaces/IPs, the VM stream, and strict single-VM path routes (including the by-id VM create routes and their fail-closed guard) |
| `test_full_update_degraded_stages.py` | Full-update REST and SSE aggregation of every stage's dropped-VM warnings (tagged by `phase`) and top-level `degraded`, including an empty backup result that still carries warnings |
| `test_health.py` | Health check and root metadata endpoints |
| `test_websocket_run_correlation.py` | Legacy synchronization WebSocket golden frames, bounded strict command envelopes, real device-finalizer failure propagation, correlated completion and failure aggregates, exactly-once terminals, command sequencing, run-id validation, and concurrent-connection isolation. |
| `test_hardware_discovery_nic_mac.py` | Default-off physical-NIC MAC opt-in, dual-gate resolution, native `dcim.MACAddress` reconciliation, interface targeting, and per-NIC failure isolation |
| `test_individual_sync.py` | Individual per-object sync service and dry-run workflows |
| `test_log_buffer.py` | Ring buffer behavior, level filtering, pagination, idempotent sensitive-data filtering, nested secret aliases, and traceback redaction |
| `test_logger_settings.py` | Logger configuration plus real-handler recursive key/URL/extra/exception/traceback redaction canaries |
| `test_main_smoke.py` | Root metadata/version auth behavior and codegen pipeline smoke checks |
| `test_dependency_security.py` | Minimum secure Next.js UI and mkdocs-material manifest and lockfile resolutions |
| `test_standalone_mock_release_contract.py` | Parsed and executable package/image workflow contracts for package-first standalone mock releases, including detached installed-wheel behavioral tests, fail-closed index collisions, digest placeholders, exact dispatch versions, immutable multi-platform inputs and current-run image digest promotion, Docker ARG scope, version-neutral wheel selection, provenance/context fixtures, exhaustive remote-action pins, and mutation guards. |
| `test_router_smoke.py` | Per-router-prefix HTTP smoke: public routes reachable without auth, every protected prefix retains an isolated unauthenticated HTTP status assertion and verifies unchanged live route/schema state, one dedicated real-lifespan test checks the complete original protected path union in the full live OpenAPI schema, and safe read endpoints dispatch end-to-end with a valid API key. Do not share fixtures or replace the live schema with a subset to reduce runtime. |
| `test_overwrite_flags_contract.py` | `SyncOverwriteFlags` schema contract and field defaults |
| `test_cloud_image_pipeline.py` | Cloud Image Pipeline catalog/rendering, delimiter-proof encoded writes, typed source recipes, legacy storage, secret-safe ASGI validation, exact isolated SSH argv/host-key pinning, HTTP auth, broad-write + narrow-packer gate ordering, and execution/direct-SDK boundaries |
| `test_packer_preflight.py` | Provider-derived preflight storage/snippet behavior, clean-process import boundary, exact-session/read-only behavior, fail-closed payload/storage-state findings, real session/log canaries, preview rules, OpenAPI contracts, and producer fixture validation |
| `test_packer_execution_binding.py` | Keyed endpoint/recipe bindings and oracle canaries, signed-plan tamper/drift/expiry rejection, retained recovery blockers, expired/concurrent leases, authoritative post-preflight endpoint refresh, cancel/completion CAS, repeated-cancellation journal durability, final artifact verification, minimal session authority, and a producer-owned consumer-shaped fixture that does not claim downstream validation |
| `test_patchable_fields.py` | NetBox PATCH field allowlists and merge semantics |
| `test_plugin_integration.py` | NetBox plugin integration handshake and config |
| `test_public_boundary.py` | Complete proposed-tree scanning, bounded encoding/archive reconstruction, hostile mutation coverage, Git index/worktree overlays, and fail-closed path handling. |
| `test_deploy_ci_gate.py` | Exact-SHA Gitea CI status gate parsing, polling, timeout, and fail-closed transport behavior for staging and production deployment. |
| `test_deploy_workflow.py` | Staging/production isolation, package-first defaults, exact authorization and artifact binding, single-use claim ordering, host failure propagation, proof cleanup, and signed receipt validation. |
| `test_role_resolution.py` | VM default-role hierarchy, durable role-snapshot truth table, and verified compensation retries |
| `test_proxmox_auth_pve9.py` | PVE 9 authentication/session fallback plus an effective logger-handler canary proving raw SDK exception secrets are not rendered |
| `test_proxmox_codegen_docs.py` | Code generation documentation accuracy |
| `test_codegen_no_source_evaluation.py` | Runtime model construction without source evaluation, AST-based dynamic-execution prohibitions, hostile-alias integration oracle, bundled-first and provenance resolution, custom-source isolation, schema resource limits, unsafe shape rejection, route validation ordering, quarantine, literal-safe rendering, and symlink-aware artifact path containment |
| `test_proxmox_ha_routes.py` | `/proxmox/cluster/ha/*` aggregation, runtime-state merge, vm/ct fallback in `by-vm`, parallel composition in `summary`, and live router-prefix registration |
| `test_proxmox_sdk_dependency.py` | Verifies the SDK mock entrypoint, independently specified release version and certified SDK pins in the manifest and lockfile, and the canonical final-version release notes used by that release. |
| `test_promotion_ancestor_blob_guard.py` | Promotion history guard: exhaustive merge-parent and stale-blob rejection, base advancement, new-path rename/deletion acceptance, shallow/non-blob fail-closed behavior, symlink type changes, and hostile/non-UTF-8 filenames |
| `test_proxmox_to_netbox_contracts.py` | VM mapper behavior and generated schema availability checks |
| `test_pydantic_generator_models.py` | Pydantic model generation from OpenAPI specs |
| `test_qemu_guest_agent_helpers.py` | QEMU guest agent utility functions |
| `test_qemu_guest_agent_sync.py` | QEMU guest agent sync workflows |
| `reconciliation/test_rust_bridge_python.py` | Pydantic bridge serialization and optional Rust import behavior |
| `reconciliation/test_vm_queue_engine_modes.py` | `python`, `compare`, and `rust` reconciliation engine-mode behavior |
| `reconciliation/test_vm_queue_parity.py` | Rust/Python fixture parity for VM operation queues |
| `reconciliation/test_vm_queue_python.py` | Python VM operation-queue contract and edge-case semantics |
| `test_orphan_sweep.py` | Soft-delete orphan sweep: candidate discovery, endpoint-scoped forwarding, `skipped_reason` for a failed VM stage or an unavailable/failed sidecar scan (no PATCH and no marker-tag creation), the `delete_orphans` setting, marker preservation, and the `is_soft_deleted_vm` / `exclude_soft_deleted_vms` shape matrix |
| `test_orphan_sweep_route.py` | Standalone `GET /virtualization/virtual-machines/orphans/sweep` (REST and SSE): `run_id` required, scope alias precedence and malformed-scope rejection, `dry_run` / `vm_stage_failed` forwarding, and the setting-off result with no scan or PATCH |
| `test_full_update_orphan_sweep.py` | Full-update sweep wiring for `/full-update` and `/full-update/stream`: endpoint scope from the used sessions, VM-stage failure skips the sweep, and the scope dependency shape matrix (direct calls and HTTP) |
| `test_vm_network_soft_deleted_stage.py` | VM interface and VM IP stages never fetch Proxmox config for decommissioned or soft-deleted VMs and still process live ones |
| `test_replications_backup_routines_sync.py` | Replication and backup-routine sync workflows |
| `test_schema_contracts.py` | Pydantic schema validation and contract checks |
| `test_session_and_helpers.py` | Session factory creation and dependency wiring |
| `test_settings_client.py` | Settings/plugin-config client (`ProxboxPluginSettings`) accessors |

| `test_snapshots_sync.py` | VM snapshot sync workflow, including skipping decommissioned or soft-deleted VMs (also when explicitly selected) and lenient (degraded, warnings, no cleanup of dropped VMs) vs strict selection with the per-route mode choice |

| `test_snapshots_sync.py` | VM snapshot sync workflow, including the cluster-aware `_snapshot_sessions_for_vm` matrix when an endpoint id collides across clusters |
| `test_sse_stream_output.py` | SSE event formatting and stream transport |
| `test_storage_sync.py` | Storage discovery and sync workflow |
| `test_sync_branch_scope.py` | Fixed plugin route inventory plus request-scoped NetBox branch behavior for individual and staged streaming synchronization routes |
| `test_streaming_detailed_messages.py` | Detailed-message streaming payload shape |
| `test_structured_logging.py` | `SyncPhaseLogger` operation phase logging |
| `test_stub_routes.py` | HTTP 501 stub endpoints for unimplemented operations |
| `test_sync_active.py` | `GET /sync/active` soft probe + `sync_state` registry lifecycle (issue #71) |
| `test_sync_error_handling.py` | `@with_retry` decorator and domain error wrapping |
| `test_sync_overwrite_flags.py` | Behavior of `SyncOverwriteFlags` propagation through the sync pipeline |
| `test_sync_state_reader.py` | Typed sidecar-first VM identity/name/role reads and legacy fallback contracts, plus endpoint-scoped orphan candidate scans (unscoped, scoped, empty scope, sidecar without an endpoint id) |
| `test_sync_state_writer.py` | Typed sidecar writes, including best-effort reflection fields, required/retried post-success role ownership evidence with exact snapshot compensation, and the warning (with unchanged persistence) for an incomplete VM ownership identity |
| `test_cluster_claim_legacy_adoption.py` | Plugins without the `sync-cluster` action: only an HTML 404 probe selects read-only adoption (JSON 404, 403, 405, 200, 5xx, timeout, and transport errors keep the claim), the bounded uncached probe request, the 0.0.31 backfill uniqueness rule on realistic tracking rows (shared names across endpoints, unlinked rows, two linked clusters, duplicate or endpoint-less rows, name mismatch, ignored list filters), the proven-superuser gate (filter checked from both sides, malformed auth ids, hidden-owner refusal before dependency writes), fresh endpoint re-resolution (changed domain, port, fallback IP, duplicate transport, different id, paginated page), uncached reads (complete single tracking page, validated cluster detail with a canonical URL), and both cluster writers skipping every write for the read-only claim |
| `test_verb_dispatch_helpers.py` | Verb-dispatch journal/response shapes and `resolve_proxmox_node`: the `type=vm` request filter for QEMU and LXC, row-type matching (same VMID, other type is 404), enum row types, and the 404/502 contracts |
| `cloud/test_clone_template_cross_node.py` | `_clone_template_vm` against a fake Proxmox that enforces the `cluster/resources` type enum: the clone is posted on the template's node with `target=<destination>` for same-node and cross-node requests, and a missing template answers 404 without a clone |
| `test_task_history_sync.py` | Task history sync workflow |
| `test_virtual_disks_sync.py` | Virtual disk sync workflow, skipping decommissioned or soft-deleted VMs, the missing-guest classification (WARNING, "VM not found in Proxmox", still counted skipped), and lenient vs strict selection with the per-route mode choice |
| `test_vm_backup_volids.py` | VM backup volume ID parsing and normalization |
| `test_vm_network.py` | VM network interface mapping and IP address handling |
| `test_netbox_version.py` | `detect_netbox_version` caching, `parse_netbox_version` parsing, `ensure_vm_type` version-gate and pre-resolved `netbox_version` short-circuit |
| `test_vm_sync.py` | Full VM sync workflow including coordinator and dry-run |
| `test_vm_sync_reconciliation_queue.py` | Reconciliation queue draining, role/snapshot rollback, commit-before-response-loss recovery, retry semantics, failure isolation, and empty-queue short-circuit |
| `test_vm_sync_two_phase.py` | Two-phase full-update VM batch (fetch phase vs. process phase ordering), multi-cluster parallel precompute, and cluster precompute failure propagation, and the `failed_count` the VM stage result carries for the orphan sweep |

| `test_endpoint_scope_and_timing.py` | Endpoint scope of estate VM stages (`scope_vms_to_proxmox_sessions` matrix: other endpoints dropped with one INFO line, VM without endpoint id kept, no filter without proof of every session endpoint id), text comparison of guest-interface `name` lookups with no `to_mapping()` warning and intact foreign-relation rejection, `record_id` scalar handling, stage timing lines for completed and failed runs, NetBox request counters and the query-free slow-request warning, and the effective node-name-template log. The stage-level proofs are `test_estate_*_process_only_vms_of_the_selected_endpoint` in the disk and snapshot files |
| `test_vm_stale_endpoint_adoption.py` | Stale sidecar endpoint id self-heal: adoption of a single same-type, same-cluster VM whose stored endpoint id no active session owns (sidecar rewritten, no ` (2)` suffix, no duplicate create), every refusal path (two candidates, type mismatch, cluster-name mismatch, id owned by another active session, other-cluster VM, unpersisted rewrite), and unknown active sessions keeping the previous behavior |
| `test_vm_cross_cluster_vmid.py` | Cross-endpoint and colliding-endpoint VMID resolution: interface/IP sync never writes to another cluster's VM when `(endpoint id, vmid)` collides, casefolded cluster-name fallback, mismatch warning content |
| `test_vm_sync_two_phase.py` | Two-phase full-update VM batch (fetch phase vs. process phase ordering), multi-cluster parallel precompute, and cluster precompute failure propagation |
| `test_auth_lockout.py` | Composite credential isolation plus shared source-abuse limits, database-bound and process-pinned identity-key generations/loss/skew/post-start-mutation and failed-replacement preservation contracts, atomic key-file publish fault injection, renewable per-token owner leases capped by persisted terminal deadlines, wedged-verifier reclamation and late-result discard, exactly-once duplicate/late-finalizer recovery within the supported horizon, finalizer-driven orphan compaction, credential-cohort coalescing with per-rejection source charging, missing-header and rotating-identity saturation with fair valid admission, bounded active-key recovery scans, unified per-bucket/global admission limits, typed WebSocket auth frames, sync/async/HTTP/WebSocket valid bursts above failure thresholds with deterministic pre-warmed pool capacity and bounded cleanup, durable source budgets/counters, safe expired-row eviction, real ASGI/Uvicorn middleware-stack proxy spoofing and trusted-forwarding partitioning, shell-level nginx bundled/custom-command trust defaults, sync/async and multiprocess atomic races, busy-timeout-before-WAL sync/async contention, full serialized bootstrap, rollback-compatible legacy schema, strict bucket/reservation/metric/key-binding validation, and label-free capacity/row/in-flight/orphan/compaction metrics |
| `test_auth_lockout_cli.py` | Explicit-existing-database enforcement, exact startup-equivalent recovery-schema validation (including destructive-rebind no-mutation cases for malformed PK/type/CHECK definitions), read-only secret-safe inspection/recovery while HTTP is locked, and offline runtime-lease-enforced identity-key rebind that atomically clears buckets/reservations and advances or safely recreates the generation |
| `test_auth_bootstrap.py` | One-shot bootstrap claim: atomic first-key registration, concurrent-claim 409, inactive-history keeps bootstrap closed, legacy backfill idempotency, final-active-key delete/deactivate guards, transactional create/reactivate active-key caps, rotation flow |
| `test_schema_cli.py` | `proxbox-schema` CLI subcommands (`list`, `status`, `generate`) via argparse |
| `test_ensure_tag_duplicate_recovery.py` | `ensure_tag_async` concurrent-creation race recovery: slug/name fallback lookups, re-raise on miss, non-duplicate passthrough |
| `e2e/conftest.py` | E2E fixtures: `proxmox_mock_http_published`, `proxmox_mock_backend`, `client_with_fake_netbox`, `auth_headers` |
| `e2e/test_backups_sync.py` | Backup sync end-to-end against mock backend / HTTP mock |
| `e2e/test_demo_auth.py` | Demo auth happy-path and failure modes |
| `e2e/test_devices_sync.py` | Device sync end-to-end against mock backend / HTTP mock |
| `e2e/test_vm_sync.py` | VM sync end-to-end including overwrite flags and tag preservation |

## Network Isolation

The settings client tests verify runtime-denial no-fallback behavior, metadata
key exclusion, explicit service-role retrieval, and shared timeout allocation.
Do not confuse allocation or late-result refusal with bounded blocking duration.
They also verify failed-fetch recovery, expired-cache replacement, nested
metadata override cleanup, recursion refusal, fixed facade-failure logs, and
deadline consumption during facade construction. Preserve the real condition
and cross-thread single-flight tests when changing cache coordination.
Endpoint CRUD tests must isolate request-private NetBox probes as well as the
injected session dependency. Their autouse fixture replaces the probe and
runtime settings transport and rejects outbound Internet-family socket calls
and DNS. Teardown fails even when application code catches that rejection.
Use synthetic credentials only. A fake session does not isolate network I/O
performed by a separately constructed client.

Private root tests must use the actual registry and crypto acquisition paths.
Warm derived-key and Fernet caches before revocation. Do not substitute a
permanent positive grant, a generic settings override, or an obsolete resolver
mock. Provider tests distinguish the single bounded metadata fetch from fresh
authority per secret. Exercise legacy plaintext as well as ciphertext. Keep
operator key files and live service credentials outside all fixtures. Retain
actual lifecycle invalidation and post-I/O generation checks.

## Markers

The pytest suite defines two markers in `pyproject.toml`:

- `mock_backend` — tests using the in-process `MockBackend` (fast, no HTTP layer).
- `mock_http` — tests using the HTTP mock container (realistic, validates the HTTP layer).

`unit` and `integration` are directory conventions, not pytest markers.

## Running Tests

```bash
# Full suite
uv run pytest tests

# Single file
uv run pytest tests/test_vm_sync.py

# With coverage (local / GitHub CI shape; the Gitea gate runs statement-only
# coverage with COVERAGE_CORE=sysmon and -n 8 --dist worksteal to fit its
# runner-pool timeout — see .gitea/workflows/ci.yml)
uv run pytest tests/ -n auto \
  --ignore=tests/e2e \
  --ignore=tests/test_generated_proxmox_routes.py \
  --cov=proxbox_api \
  --cov-branch \
  --cov-report=term-missing \
  --cov-report=xml:coverage.xml

# Public-boundary scanner and hostile corpus
uv run pytest tests/test_public_boundary.py -q
uv run python scripts/check_public_boundary.py --mutation-test

# E2E tests against in-process MockBackend
uv run pytest tests/e2e -m mock_backend

# E2E tests against HTTP mock container (requires the proxmox-mock service running)
uv run pytest tests/e2e -m mock_http

# VM reconciliation contract and optional Rust parity tests
uv run pytest tests/reconciliation -q
PROXBOX_TEST_RECONCILIATION_ENGINE=compare \
  PROXBOX_TEST_RECONCILIATION_COMPARE_STRICT=true \
  uv run pytest tests/reconciliation -q
```

The non-E2E core suite enforces a 65.40% branch-inclusive ratchet from a 65.51%
measured baseline (2026-07-17). Generated schema output and `proxbox_api/e2e/`
support code are excluded from this core metric; the latter is exercised by the
separate Docker E2E matrix. Gitea feature pushes and pull requests run the core
gate on the isolated `ci-untrusted-python312` runner after
public CI capacity provisions it, and mirrored GitHub CI repeats it
on protected branches. The long-term target is 85%.

## Conventions

- Use `conftest.py` fixtures for app wiring and session mocks — do not create clients inline.
- Name test functions `test_<behavior>_<condition>` (e.g., `test_vm_sync_skips_templates`).
- `proxmox_sdk` is the canonical mock source for Proxmox API responses.
- Keep each test file scoped to one module or workflow; cross-cutting concerns go in `fixtures.py`.
- The global `tests/conftest.py` sets `PROXBOX_RATE_LIMIT=999999` at module-import time so SlowAPI does not trip during the suite.
- The global test environment selects a per-process absolute `PROXBOX_DATABASE_PATH` before importing the app and disables discovery of real host legacy candidates. Production uses a user-data default outside containers and `/data/database.db` inside them; tests must never inspect a host control-plane database. Dedicated startup tests replace the candidate provider only with synthetic temp paths.
- Reconciliation fixtures must stay deterministic. Include `vm_type` in VM
  identity expectations so QEMU and LXC resources with the same VMID do not
  collide.
- Ceph approval concurrency must retain the real AsyncSession/gather proof for
  the pinned Python 3.12 CI runtime. Python 3.14 may skip only that exact test
  because its local aiosqlite connection worker does not complete; keep the
  independent two-connection SQLite race active on every runtime.
- Provider task claims must remain permanent, provider-global, and atomically
  committed with the first submission event. Retain same/cross-endpoint
  sequential and independent-connection concurrent reuse tests, deterministic
  legacy-collision migration refusal, plus double/triple cancellation injection
  at dispatch, claim, completion, and cancellation checkpoints.
- Packer preflight fakes must reject every non-GET method. Use realistic
  Proxmox configured content (`images`, `rootdir`, `iso`, `vztmpl`, `backup`,
  `snippets`); never model `import` as configured storage content because it is
  the separate download-url POST request value. Treat malformed collection
  shapes and absent active/enabled storage state as `unsupported`, never as an
  empty or healthy result. Exercise `cluster/nextid?vmid=` as the authoritative
  allocation check, including RBAC-hidden collisions, denial, and malformed
  payloads; resource enumeration is supplemental only. Put credential-bearing
  canaries in subprocess, session, direct-SDK, and cleanup failures and assert
  absence from both serialized responses and the explicitly attached
  non-propagating app logger.
- Route security tests for preflight must include the deployed FastAPI/Starlette
  middleware stack through `test_client` or `auth_test_client`; helper-level
  invocation alone does not prove authentication or exception-middleware
  behavior. Cover auth failure, success, disabled endpoint, malformed upstream
  payloads, and exact-once cleanup.
- Session lifecycle tests must cover post-version failures in cluster status
  and fingerprint discovery, cancellation, cleanup failure, and repeat-close
  behavior while proving the original exception survives and each acquired SDK
  closes exactly once.
- `test_proxmox_bounded.py` proves the legacy SDK compatibility boundary uses the authenticated session, serializes boolean parameters through real HTTP, requires identity encoding, disables automatic decompression and redirects for token and ticket authentication, rejects declared and streamed oversize bodies before JSON materialization, preserves bounded provider errors, and prefers a public SDK bounded-read method when present.

## TestClient Fixtures (conftest.py)

Use these fixtures for synchronous HTTP integration tests. They drive the full FastAPI lifespan (startup/shutdown) through the context manager, so generated Proxmox routes and other lifespan-dependent state are available inside each test.

| Fixture | Type | Auth | Use when |
|---------|------|------|----------|
| `test_client` | `fastapi.testclient.TestClient` (sync) | None | Testing auth-exempt routes (`/`, `/health`) or verifying that protected routes reject unauthenticated requests |
| `auth_test_client` | `fastapi.testclient.TestClient` (sync) | `X-Proxbox-API-Key` pre-set | Testing protected routes in synchronous test functions |
| `authenticated_client` | `httpx.AsyncClient` (async) | `X-Proxbox-API-Key` pre-set | Testing protected routes in `async def` test functions, including SSE streaming via `.stream()` |

Both sync fixtures depend on `client_with_fake_netbox` (which sets up the DB override and fake NetBox session). `auth_test_client` additionally depends on `test_api_key`.

## Native OpenTelemetry

The backend, Firecracker host agent, and standalone Proxmox mock use `fastapi[standard]==0.168.3` and native FastAPI telemetry. Public defaults never select a collector endpoint. Operators opt into native automatic OTLP HTTP/protobuf export with `FASTAPI_OTEL_AUTO_CONFIGURE=true` and a user-selected `OTEL_EXPORTER_OTLP_ENDPOINT` before lifespan startup, or with an explicit `telemetry={"auto_configure": True}` mapping. Endpoint configuration alone does not enable automatic export. Explicit `auto_configure=False` overrides the environment opt-in. Application factories accept keyword-only `telemetry` settings and explicit providers; set `auto_configure=False` if another library already owns environment export, and retain caller ownership of explicit provider shutdown. Do not add duplicate FastAPI/ASGI instrumentation. Preserve HTTP authentication, SSE, WebSocket admission, console relay, and lifecycle contracts when upgrading dependencies. Configuration and sensitive-error-log guidance are documented in both language versions of `docs/getting-started/configuration.md`.

SDK-disabled regressions run each factory in a fresh process with explicit and global real SDK providers and loopback OTLP HTTP/protobuf exporters. They must prove copied disabled controls, unchanged caller mappings, provider identity and ownership, idempotent privacy registration, zero application payloads across repeated complete lifespans, and scope-limited sanitation after re-enablement. Install the trace exporter before privacy registration and the caller log exporter after it to preserve the documented temporal limits.

Native exporter privacy processors redact concrete HTTP paths and query values and remove arbitrary exception messages and stack traces while retaining route templates and error classification. Install caller-owned log redaction before caller-owned exporters; existing exporter order is preserved. Keep the standalone mock privacy helper independent of `proxbox_api`.

The shipping-factory precedence matrix in `test_telemetry_auto_configure.py` uses all three actual application factories, caller-owned SDK providers, native HTTP spans and independent provider teardown. It covers endpoint-only default-off, explicit and environment opt-in, explicit false overriding environment true, and SDK disabling both opt-in routes. Preserve the exact nested normal/error excluded-request test and fresh-process disabled probes.
