# proxbox_api/services Directory Guide

## Workspace Context

This file lives at `<repository-root>/proxbox_api/services/CLAUDE.md` inside the `personal-context` workspace.
Workspace guidance: `/root/personal-context/CLAUDE.md`.
Per-repo deep-dive: `/root/personal-context/claude-reference/proxbox-api.md`.
Submodule layout and cross-repo links: `/root/personal-context/claude-reference/dependency-map.md`.

---

## Purpose

Reusable business workflows for synchronization, reconciliation, and Proxmox helper logic.

## Current Modules

- `__init__.py`: service package namespace.
- `cloud_network.py`: managed customer-network settings resolver plus NetBox
  available-IP helpers used by Cloud QEMU/LXC provisioning.
- `console_relay.py`: bounded shared-SQLite state and WebSocket transport for
  standalone Proxmox browser consoles. It stores only a SHA-256 token digest,
  timestamps, and one Fernet ciphertext; rejects unknown digests with an indexed
  read before taking a write lock, then re-reads and consumes matching rows
  atomically under `BEGIN IMMEDIATE`; applies exact Origin and bearer-token/binary subprotocol
  binding without URI tokens; preserves endpoint TLS verification; disables
  proxies and refuses redirects before any second upstream connection;
  mediates RFB 3.8 VNC authentication;
  and relays bounded binary/text frames with one connection-wide idle deadline
  refreshed by either direction and deterministic peer-task cleanup.
- `console_relay_policy.py`: inactive focused seam for the pending RPC-only
  endpoint policy. Both create and consume call it with the current endpoint
  row. Do not activate or duplicate that pending policy in the relay.
- `auth_lockout.py`: shared, request-independent authentication lockout state
  service. It validates credential/source thresholds, window, row cap, separate
  per-bucket/global verification-concurrency capacity, and
  trusted-proxy configuration; derives source-plus-credential buckets without
  storing keys or dictionary-testable fingerprints; inserts one durable
  per-token reservation before bcrypt; and gives each row a renewable expiry
  capped by a persisted absolute deadline.
  Runtime identity material is validated against its database-bound fingerprint
  before the process-pinned key is atomically replaced; failed replacement leaves
  the serving generation's validated identity intact.
  Expired crash rows stop consuming capacity and remain observable for one hour;
  a result can update accounting exactly once only before its terminal deadline,
  and later results are discarded. Admission and finalization both compact older
  rows into a durable aggregate counter. Rejection converts the consumed token
  to failure state. Same-credential cohort completions coalesce the credential
  transition, but every consumed rejection advances source-abuse accounting.
  Missing-key requests allocate no credential row and IPv6 sources aggregate at
  `/64`. Credential/source failure rows use independent bounded partitions.
  Failure-row saturation never controls admission: all requests remain inside
  the same per-source/global verification pool. Once a reservation deadline
  passes, capacity is reclaimable and a late bcrypt result is discarded without
  changing lockout state; the non-preemptible worker thread may retain residual
  CPU cost until bcrypt returns. A saturated partition first
  evicts its stalest safe expired row; an unpersistable rejection fails closed
  and advances bounded aggregate accounting. Reservation owners renew a fixed
  lease while bcrypt is live but never beyond the terminal lifetime, and each
  request has a bounded active-key scan. The service persists
  label-free capacity/row/in-flight/orphan/compaction metrics and provides safe local
  inspection/clear selectors. Startup pins the validated HMAC generation in
  memory; do not re-read a mutable key source on request paths.
- `verb_dispatch.py`: shared node resolver, NetBox VM resolver, and journal
  writer for the operational verbs and Cloud VM provisioning. The journal
  writer accepts an explicit assigned-object type and ID while retaining the
  existing NetBox VM defaults for all VM verb call sites. It returns the fields
  of the `RestRecord` that `rest_create_async` answers with (through
  `serialize()`); the verbs need that entry id to write their terminal update
  and fail closed without it, so test it with a real `RestRecord`.
  `resolve_proxmox_node()` queries `cluster/resources` with `type=vm`, because
  Proxmox accepts only `vm`, `storage`, `node`, and `sdn` as the request filter
  and rejects `qemu` or `lxc` with HTTP 400. It matches a row only when both
  `vmid` and the row `type` (`qemu` or `lxc`) equal the request. The cloud clone
  depends on it to find the template's own node, so a template on shared storage
  can be cloned with Proxmox `target=<destination>` onto another node.
  Cloud provisioning also queries `cluster/resources` with `type=storage` before
  a cross-node clone that names a destination storage. One inventory read must
  prove that the destination row exists and has no explicit non-available
  status before the clone is dispatched. If the storage is absent from the
  template node or is not shared there, the clone keeps the template's storage
  and the route moves each eligible data disk on the target node in a separate
  step afterward. Disk moves use `delete=0`, preserving each source volume as
  an unused disk. A failed storage lookup or unavailable destination fails
  closed before the clone. Relocation failures retain each already-dispatched
  disk UPID and identify the failed disk.
- `proxmox_helpers.py`: typed Proxmox helper functions used by route orchestration. VM configuration responses are validated by the generated models shipped in the exactly pinned `proxmox-sdk`, which is the single runtime authority for narrow legacy scalar unions such as QEMU `memory` and `agent`. The backend retains only one copy-on-write compatibility normalization: whitespace-only values become `None` for optional boolean fields, covering observed legacy LXC `unprivileged` responses. Do not add broad scalar-to-string coercion or validate sync responses with backend-local proxy/viewer artifacts.
- `packer_preflight.py`: endpoint-scoped Cloud Image Pipeline readiness checks.
  It accepts one already-resolved Proxmox session, performs only GET calls for
  node status, provider-derived storage capabilities, and VMID availability,
  and returns typed, secret-free findings. `cluster/nextid?vmid=` is the VMID
  authority; `cluster/resources` is supplemental because RBAC can hide rows.
  It preserves valid-empty versus malformed collection semantics so malformed
  payloads fail closed, and it requires affirmative storage health state. It
  must remain usable when endpoint writes are disabled.
- `packer_plans.py`: issues and verifies short-lived HMAC-bound Cloud Image
  Pipeline execution plans. Token segments use unpadded canonical Base64URL;
  verification rejects padding, invalid characters, and alternate encodings
  whose unused padding bits decode to the same bytes, then binds the plan to
  the current endpoint authority, target, recipe, expiry, and durable lease.
  Endpoint authority includes enabled state, broad write permission, the
  default-off `allow_packer_template_builds` capability, API identity/secrets,
  access methods, and the persisted SSH binding. Execution verifies this digest
  again after host-key pinning at the last boundary before SSH mutation.
- `hardware_discovery.py`: opt-in SSH node hardware discovery
  (`dmidecode`/`ip`/`ethtool` allowlist). `reflect_to_netbox()` writes, via
  `_reflect_nic_mac()`, the physical-NIC MAC
  as a native `dcim.MACAddress` plus `primary_mac_address`. It reuses
  `sync/mac_address.py::reconcile_mac_for_interface` so physical and
  bridge/bond MACs are stored identically and receive the same Proxbox tag.
  The native MAC write requires both
  `hardware_discovery_enabled` and the separate default-off
  `hardware_discovery_sync_nic_macs` UI setting. A missing setting is false; a
  MAC failure warns and never aborts the run.
- `ssh_terminal.py`: browser terminal, host-key scan, and fixed-command SSH
  transport. Resolve each target once through `ssrf.resolve_endpoint_host()` and
  open a TCP socket against only those validated addresses, in order, with
  bounded per-address and total timeouts before handing the selected socket to
  AsyncSSH. Use each `ResolvedAddress.socket_address()` unchanged so IPv6
  flowinfo and interface scope survive validation and identical link-local
  addresses on different interfaces are not collapsed. Retain the submitted
  name in `host_key_alias`. Credential-bearing
  connections must use the truthy `_empty_known_hosts` callback, `config=[]`,
  explicit empty X.509 trust, disabled GSS/agent/host-based/keyboard-interactive/
  PKCS#11/default-key sources, and the fingerprint client callback so a mismatch
  terminates key exchange before password or signature authentication. Retry
  only TCP refusal, reachability, and timeout failures; never try another address
  after host-key or authentication failure. The negotiated key is checked again
  before PTY or command execution. Only the public fingerprint-discovery endpoint
  uses a separate credential-free scan.
- `zfs.py`: tiered ZFS storage retrieval for `netbox-proxbox` consumers. Tier 1 parses only structured Proxmox REST responses from `/nodes/{node}/disks/zfs` and `/nodes/{node}/disks/zfs/{name}`. Tier 2 (InfluxDB) and Tier 3 (JSON-native SSH CLI) are clean fallback seams that currently degrade gracefully; any future SSH implementation must resolve the endpoint row and pass the existing `access_methods="api_ssh"` gate before opening a transport.
- `influx.py`: independent InfluxDB v2 query client for `/proxmox/metrics/influx/query`. It constructs Flux from validated structured fields, validates and pins the resolved HTTPS destination through the shared SSRF policy, accepts an injected `httpx.AsyncClient` or `AsyncBaseTransport`, bounds upstream and normalized response bytes plus rows, normalizes annotated CSV plus supported JSON, and exposes only secret-safe typed failures. It must not acquire NetBox/control plane state or persist caller credentials.
- `proxmox_metrics.py`: direct Proxmox pull transport for `/proxmox/metrics/pull/query`. It resolves one existing endpoint, invokes only `cluster/metrics/export`, validates finite canonical samples, applies bounded filters, sorting, truncation, and exact deduplication, and maps provider failures without exposing exception text.
- `proxmox_bounded.py`: thin boundary over the SDK's public bounded read (`ProxmoxResource.get_bounded()`, proxmox-sdk >= 0.0.16.post1). The SDK enforces identity encoding, disabled transport decompression, redirect refusal (`ProxmoxRedirectError`), and content-length plus chunk-level limits before JSON materialization. This module only encodes boolean query values as `0`/`1` (the SDK forwards query values verbatim and yarl rejects Python booleans), drops `None` values, and maps `ResponseTooLargeError`/`UnsupportedResponseEncodingError` to `ProxmoxResponseTooLargeError`/`ProxmoxUnsupportedEncodingError`; every other SDK exception propagates unchanged. The pre-0.0.15 legacy streaming path was removed once the pinned SDK shipped the same public contract.
- `sync/`: main synchronization workflows for clusters, devices, virtual machines, storage, backups, snapshots, disks, interfaces, IPs, and task history.
- `sync/reconciliation/`: pure operation-queue builders, including the VM queue
  Python fallback and optional Rust bridge.
- `sync/individual/`: targeted single-object sync workflows with dependency auto-creation and dry-run support.

## How Services Are Used

- Route handlers import these modules to keep HTTP, SSE, and WebSocket code thin.
- `session/` provides the authenticated clients that service functions consume.
- `schemas/` and `proxmox_to_netbox/` provide the normalization layer that services rely on.
- VM full sync uses `sync/reconciliation/build_vm_operation_queue()` as the
  synchronous boundary between prepared desired state and NetBox write dispatch.
- Task-history bulk sync is node-oriented, not VM-oriented: one paginated
  archive walk per selected node feeds one NetBox reconcile. The VM route owns
  only the backward-compatible `sync_task_history` flag; the service owns
  identity safety, UPID dedupe, cancellation, and degraded/error reporting.

## Extension Guidance

- Interactive services require a live owned admission independently of routes.
  Keep connect, credential acquisition, PTY creation, pumps, and cancellation
  cleanup within that ownership. Recheck after waits and before sinks; late
  resources must be closed, never delivered. Cleanup uncertainty is sticky and
  must remain visible after active work disappears. Do not conflate ticket
  removal with active-session termination or local close with remote rollback.

- Keep service functions independent from request objects where possible.
- Prefer idempotent operations so repeated sync runs are safe.
- Keep Proxbox reflection state in the typed netbox-proxbox sync-state sidecars.
  Do not add custom-field creation, reconciliation, payload, or fallback paths.
- Surface predictable errors through `ProxboxException`.
- Keep response payloads compatible with both JSON and stream transports when a service is reused in SSE or WebSocket paths.
- Cloud-network helpers must use `proxbox_api.netbox_rest` with an existing
  NetBox session. `peek_available_ips(prefix_id, limit)` GETs
  `/api/ipam/prefixes/{id}/available-ips/` and never occupies addresses;
  `allocate_ip(prefix_id, *, vminterface_id=None, status="active")` POSTs the
  same NetBox endpoint to atomically occupy one address and can bind it to a
  `virtualization.vminterface`; `release_ip(ip_id)` deletes the IPAddress
  best-effort for provisioning rollback.
- Keep reconciliation seams pure: no HTTP clients, async I/O, database writes,
  retry loops, or stream emission inside queue builders.
- Keep Packer preflight strictly read-only: no POST/PUT/PATCH/DELETE helpers,
  task dispatch, SSH, database mutation, or `allow_writes` rejection. Treat
  image storage as `iso` only for `proxmox_iso`; release/source providers use
  private host staging and make no image-storage claim. Treat VM storage as
  `images`, and derive snippets solely from the normalized provider target.
  `content=import` belongs to the separate download-url POST and is not a
  storage capability. Never promote a denied or malformed authoritative VMID
  probe to success based on resource enumeration.

## LXC DHCP runtime address discovery

LXC interfaces now use the read-only Proxmox
`GET /nodes/{node}/lxc/{vmid}/interfaces` endpoint in full VM network sync,
interface-only sync, and IP-only sync. Unlike QEMU, containers do not require
a guest agent. `services/proxmox_helpers.py` validates responses with the pinned
proxmox-sdk models and adapts both `ip-addresses` and legacy `inet`/`inet6` CIDRs
to the existing guest-interface shape. Existing MAC/name matching, IP filtering,
NetBox interface ownership, and core IP reconciliation remain authoritative.
The shared guest-interface normalizer converts decimal string prefix lengths
to integers before address aggregation. Proxmox 8 legacy CIDRs and integer
prefixes remain supported alongside Proxmox 9 and later runtime payloads with
string prefixes. Preserve this normalization before guest-address key generation
and stale-IP cleanup so matching NetBox IPv4 and IPv6 records retain their CIDRs.
Unavailable or malformed runtime data logs a secret-free warning and preserves
static-config fallback; cancellation propagates. No new API parameters, settings,
database migrations, or netbox-proxbox compatibility-floor changes are required.
Regression coverage: `tests/test_lxc_runtime_interfaces.py` and the LXC cases in
`tests/test_qemu_guest_agent_sync.py`.

Containers that cluster resources report as not running are skipped before the
request (`_lxc_runtime_readable`), so stopped containers cost no request,
warning, or progress diagnostic; an unknown status still attempts the read.
