# docs/ Directory Guide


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

This file lives at `<repository-root>/docs/CLAUDE.md` inside the `personal-context` workspace.
Workspace guidance: `/root/personal-context/CLAUDE.md`.
Per-repo deep-dive: `/root/personal-context/claude-reference/proxbox-api.md`.
Submodule layout and cross-repo links: `/root/personal-context/claude-reference/dependency-map.md`.

---

## Purpose

MkDocs Material documentation for `proxbox-api`, published in English and Brazilian Portuguese. The `mkdocs.yml` at the repo root configures the site with `mkdocs-static-i18n` for bilingual support.

## Directory Structure

```
docs/
├── index.md                    # Main landing page (English)
├── getting-started/            # Installation and configuration guides
│   ├── installation.md
│   ├── configuration.md
│   └── authentication.md
├── development/                # Contributing, deployment, troubleshooting, testing, async internals
├── architecture/               # System overview and design patterns
├── api/                        # HTTP and WebSocket API reference
│   ├── http-reference.md
│   ├── console-sessions.md      # Private broker plus standalone encrypted browser relay
│   ├── websocket-reference.md
│   ├── cache.md                # Cache/reconcile plus aggregate auth capacity/row/reservation metrics
│   └── cluster-ha.md
├── sync/                       # Sync workflow documentation
│   ├── workflows.md
│   ├── reconciliation-architecture.md
│   ├── name-collision-resolver.md
│   ├── overwrite-flags.md
│   └── scheduler-container.md
├── operations/                 # Operational guides
│   ├── database.md             # SQLite target/auth guard, startup/runtime locks, key binding, migration, recovery
│   ├── custom-fields.md        # Custom-field retirement and upgrade notes
│   ├── ceph-write-approvals.md # Ceph v2 approval, recovery, rollout, NPR evidence
│   ├── firecracker.md          # Firecracker host-agent provisioning
│   └── hardware-discovery.md   # Hardware discovery and DCIM sync
└── pt-BR/                      # Brazilian Portuguese translations
    ├── api/
    ├── architecture/
    ├── development/
    ├── getting-started/
    ├── operations/
    └── sync/
        └── reconciliation-architecture.md
```

## Building and Serving Docs

```bash
# Install docs dependencies
uv sync --extra docs

# Serve locally with live reload
uv run mkdocs serve

# Build static site
uv run mkdocs build
```

## Content Guidelines

- Keep English (`docs/`) and Portuguese (`docs/pt-BR/`) files in sync when updating content.
- The `0.0.37` release notes cover the Python 3.14 and NetBox 4.7.0 requirements, offline image validation, and the operator-controlled OpenTelemetry metric server.
- The `0.0.36.post1` release notes explain how to preserve an existing cluster site when a standalone node joins a named cluster.
- The `0.0.36` release notes cover successful Proxmox LXC warning statuses and
  the Proxmox UI-compatible nesting default for unprivileged containers.
  The compatible published plugin is `netbox-proxbox 0.0.34.post1`. Its
  reciprocal pairing release follows this backend release. Keep the
  `proxmox-sdk 0.0.16.post3` pin and both language versions aligned.
- The `0.0.35` release notes cover configurable LXC provisioning, safe
  create-only VLAN reconciliation with the opt-in `overwrite_vlan` flag, LXC
  runtime address prefix preservation, and the Python 3.14 NetBox E2E matrix.
- The `0.0.34` release notes cover typed disk, network, and nested-node
  operations, the Python 3.14 floor, OpenTelemetry compatibility, and the
  published plugin contract fixes. The compatible published plugin is
  `netbox-proxbox 0.0.33.post7`. Its reciprocal pairing release follows this
  backend release. Keep the `proxmox-sdk 0.0.16.post3` pin and both language
  versions aligned.
- The `0.0.33.post3` release notes cover the plugin contract alignment:
  storage retention field names, NetBox branch scope on every synchronization
  route, strict parent-scoped lookups, and the intent apply payload fields. The
  backend-first pairing is `netbox-proxbox 0.0.33.post4`.
- The `0.0.33.post2` release notes cover the standalone fix for
  `GET /sync/individual/cluster`, which no longer imports the local NetBox
  plugin configuration. The backend-first pairing is `netbox-proxbox 0.0.33.post2`.
- The `0.0.33.post1` release notes cover the typed Proxmox ISO
  download route (`POST /cloud/storage/download-url`) with its operator
  hostname allowlist, and offline-node tolerance in node-interface sync. The
  backend-first pairing is `netbox-proxbox 0.0.33.post1`.
- The `0.0.33` release notes cover stable Proxmox VE 9.3 guest UID
  identity, node-scoped network-interface reconciliation, and LXC runtime DHCP
  address synchronization. Keep the
  `proxmox-sdk 0.0.16.post1` pin, backend-first `netbox-proxbox 0.0.33` pairing, and both
  language versions aligned; source preparation does not establish package or
  production availability.
- The `0.0.32` release notes cover the direct-only Talos product type,
  its explicit image URL requirement, and preservation of Image Factory kernel
  arguments through an unmodified image import. Keep the
  unchanged dependency pins, `netbox-proxbox 0.0.32.post2` pairing, and both
  language versions aligned; source preparation does not establish package or
  production availability.
- The `0.0.31` release notes cover endpoint-scoped VM disk and snapshot
  synchronization, one NetBox schema contract resolution per run, preservation
  of operator-managed IP address DNS names, and Proxmox start-at-boot reflection.
  Keep the unchanged dependency pins, `netbox-proxbox 0.0.32`
  pairing, and both language versions aligned; source preparation does not
  establish package or production availability.
- The `0.0.30` release notes cover the typed, audited `POST /proxmox/storage/pbs` verb and
  cross-node cloud clones onto non-shared storage with extra NICs. Keep the unchanged
  dependency pins and both language versions aligned; source preparation does not establish
  package or production availability.
- The `0.0.30.post2` release notes cover read-only adoption of tracking-linked
  clusters for netbox-proxbox plugins without the `sync-cluster` action. Keep the
  probe rule (only an HTML 404 selects it), the 0.0.31 backfill uniqueness rule,
  and the removal condition aligned with `services/sync/cluster_links.py` in both
  languages.
- The `0.0.29` release notes cover endpoint-owned native clusters and
  guest-type-safe VM node resolution, including cross-node template cloning.
- Public release documentation ends at the verified package-manifest handoff.
  Keep external deployment authorization, topology, rollout, health, rollback,
  audit, and replay-prevention implementation outside this repository.
- Keep NetBox endpoint probe, cached-client lifecycle, transport-failure status,
  VM platform overwrite, and free-threaded CI guidance aligned in both languages
  with their source modules and workflows.
- Device sync-state ownership is scoped by `proxmox_endpoint_raw_id`. The
  backend accepts a missing or NULL field as legacy-unclaimed, but it must never
  adopt, patch, or re-stamp a device whose sidecar names a different endpoint.
  Name/site/cluster fallback remains required before an unclaimed device can be
  adopted, and successful adoption stamps the current endpoint. Non-404 sidecar
  read failures fail closed as per-target naming conflicts instead of creating a
  duplicate device; older plugin serializers that omit the field remain
  compatible as unclaimed rows. Atomic plugin ownership conflicts use HTTP 409
  with code `endpoint_ownership_conflict`; the backend maps them to per-target
  name conflicts and verifies every successful claim by reading it back.
- Ceph v2 write behavior, failure recovery, deployment/rollback, and bounded
  NPR 7150.2D feature evidence live in `operations/ceph-write-approvals.md`;
  keep its Portuguese translation aligned, never document legacy inline apply
  as authorized, preserve exact node/typed-payload/lease-owner/unique-UPID and
  non-Proxmox capability constraints, and never promote feature evidence to a
  project compliance or certification claim.
- API reference in `docs/api/` should match the actual route signatures in `proxbox_api/routes/`.
- Keep `api/console-sessions.md` and `pt-BR/api/console-sessions.md` synchronized with `proxbox_api/routes/proxmox/console.py`, `services/console_relay.py`, `ProxmoxSession.get_websocket_auth()`, the unchanged trusted service-consumer contract, and both console test modules.
- Auth-lockout documentation must distinguish bcrypt reservation-capacity 503s
  from bounded failure-row partition saturation. Keep the English and pt-BR
  cache metrics tables aligned with `get_auth_lockout_metrics()`.
- VM interface sync docs must describe `vm_interface_sync_strategy` with
  `guest_os_model` as the default and `legacy_rename` as deprecated
  compatibility mode. Public VM interface stream routes are owned by
  `read_vm.py`; do not document `interfaces_vm.py` as a separate route source.
- Architecture diagrams belong in `docs/architecture/`.
- Reconciliation engine docs live under `docs/sync/reconciliation-architecture.md`
  and `docs/pt-BR/sync/reconciliation-architecture.md`; keep them aligned
  with `proxbox_api/services/sync/reconciliation/` and `proxbox-reconcile-rs/`.
- Do not store generated artifacts or runtime data in `docs/`.
- `operations/operation-inventory.md` and its `pt-BR` counterpart embed the
  generated mounted-registration tables from `contracts/` through restricted
  fail-on-missing snippets. Keep the exact allowed table paths in `mkdocs.yml`
  and the standard-library-only pre-build consistency hook aligned. Missing,
  stale or symlinked evidence must fail the build; do not replace the published
  matrix with an unrendered source link or import the application in the hook.
  Generation and parent caller/effect readiness remain separate gates.

## Async / Performance Developer Guide

Six pages under `docs/development/` document how proxbox-api manages async I/O,
concurrency, and event-loop safety in the VM sync pipeline:

| File | Topic |
|---|---|
| `async-overview.md` | Single-threaded event loop model, `asyncio.to_thread`, building blocks |
| `async-semaphores.md` | `asyncio.Semaphore` patterns, three semaphores in the sync pipeline, failure isolation |
| `async-gather.md` | `asyncio.gather` with and without `return_exceptions`, three gather patterns |
| `async-two-phase-batch.md` | Two-phase VM batch design, `_PreparedVMState` hand-off, failure counting |
| `async-timeout-scoping.md` | `_scoped_proxmox_backend_timeout`, widen-only invariant, depth counter, guest-agent timeout |
| `async-tunables.md` | All async env vars + plugin settings keys, diagnostics, tuning examples |

Each page has a corresponding `docs/pt-BR/development/` translation. Both sets
must stay in sync when the underlying async behavior changes.
