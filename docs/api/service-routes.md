# Service Route Groups

This page documents the authored FastAPI route groups that sit outside the
generated Proxmox API viewer surface. Use the runtime OpenAPI at `/docs` for
full request and response schemas.

## Mounting Model

`proxbox-api` always mounts root metadata and `/auth` bootstrap/key-management
routes. The rest of the route surface depends on `PROXBOX_FEATURES`:

| `PROXBOX_FEATURES` value | Mounted route surface |
|---|---|
| unset or empty | Core Proxmox, NetBox, sync, cloud, intent, WebSocket, cache, admin, plus optional PBS/Ceph/PDM route groups when their packages import successfully |
| subset of `pbs,ceph,pdm` | Sidecar-only mode: only the listed optional service groups are mounted, along with root metadata and auth |

Optional service imports fail open. If the PBS, Ceph, or PDM subpackage is not
available, the corresponding route group is skipped and the app logs the reason.

All non-bootstrap HTTP routes require `X-Proxbox-API-Key`. Write-capable
Proxmox, cloud, and intent routes also depend on the relevant
`ProxmoxEndpoint.allow_writes` or route-specific execution flag.

## Route Group Index

| Prefix | Purpose |
|---|---|
| `/cloud` | cloud management VM, LXC, template, image-factory, Azure VHD import, and Firecracker provisioning workflows |
| `/intent` | NetBox-to-Proxmox intent planning, apply, deletion-request approval chain, and pending-deletion tag helpers |
| `/pbs` | Proxmox Backup Server endpoint configuration, status probes, and read-only sync summaries |
| `/pdm` | Proxmox Datacenter Manager endpoint configuration, status probes, and read-only sync summaries |
| `/ceph` | Read-only Proxmox-managed Ceph status and sync summary routes |
| `/ceph/v2` | Desired-state Ceph plan/apply/reconcile surface used by `netbox-ceph` |
| `/ssh` | Short-lived SSH terminal sessions and WebSocket transport |
| `/proxmox/services` | Read-only agentless systemd service-monitoring over SSH for a Proxmox endpoint |
| `/proxmox/metrics` | Authenticated bounded InfluxDB v2 and direct Proxmox metrics query transports |

## PBS (`/pbs`)

PBS routes operate on locally stored `PBSEndpoint` records. The sync routes
fetch data and return summary envelopes; v1 does not issue NetBox writes. Each
sync route accepts optional `netbox_branch_schema_id` so branch-aware writes can
reuse the same surface when persistence is added.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/pbs/endpoints` | Create a PBS endpoint record |
| `GET` | `/pbs/endpoints` | List configured PBS endpoints |
| `GET` | `/pbs/endpoints/{endpoint_id}` | Read one PBS endpoint |
| `PUT` | `/pbs/endpoints/{endpoint_id}` | Update one PBS endpoint |
| `DELETE` | `/pbs/endpoints/{endpoint_id}` | Delete one PBS endpoint |
| `GET` | `/pbs/status` | Probe reachability and version for enabled endpoints |
| `GET` | `/pbs/sync/full` | Fetch datastore, snapshot, job, and node summaries |
| `GET` | `/pbs/sync/datastores` | Fetch datastore summaries |
| `GET` | `/pbs/sync/snapshots` | Fetch snapshot summaries by datastore |
| `GET` | `/pbs/sync/jobs` | Fetch backup job summaries |
| `GET` | `/pbs/sync/node` | Fetch node status summary |

## PDM (`/pdm`)

PDM routes operate on locally stored `PDMEndpoint` records. As with PBS, the v1
sync routes fetch and summarize remote data without writing to NetBox. Each sync
route accepts optional `netbox_branch_schema_id` for the future branch-aware
write contract.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/pdm/endpoints` | Create a PDM endpoint record |
| `GET` | `/pdm/endpoints` | List configured PDM endpoints |
| `GET` | `/pdm/endpoints/{endpoint_id}` | Read one PDM endpoint |
| `PUT` | `/pdm/endpoints/{endpoint_id}` | Update one PDM endpoint |
| `DELETE` | `/pdm/endpoints/{endpoint_id}` | Delete one PDM endpoint |
| `GET` | `/pdm/status` | Probe reachability and version for enabled endpoints |
| `GET` | `/pdm/sync/full` | Fetch remote, guest, datastore, and resource summaries |
| `GET` | `/pdm/sync/remotes` | Fetch remote summaries |
| `GET` | `/pdm/sync/guests` | Fetch VM and CT summaries from the global resources endpoint |
| `GET` | `/pdm/sync/datastores` | Fetch PBS datastore summaries across PDM remotes |
| `GET` | `/pdm/sync/resources` | Fetch all resource summaries |

## Ceph (`/ceph` and `/ceph/v2`)

The v1 `/ceph` routes read Proxmox-managed Ceph state through resolved Proxmox
sessions. They return the standard `CephSyncResponse` summary envelope. RGW and
RBD syncs also include reflected inventory in `raw` for `netbox-ceph`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/ceph/status` | Probe Ceph reachability and health per Proxmox endpoint |
| `GET` | `/ceph/sync/full` | Fetch all v1 Ceph summary categories |
| `GET` | `/ceph/sync/status` | Fetch cluster status and metadata summaries |
| `GET` | `/ceph/sync/daemons` | Fetch monitor, manager, and metadata-server summaries |
| `GET` | `/ceph/sync/osds` | Fetch OSD summaries |
| `GET` | `/ceph/sync/pools` | Fetch pool summaries |
| `GET` | `/ceph/sync/filesystems` | Fetch filesystem summaries |
| `GET` | `/ceph/sync/crush` | Fetch CRUSH map and rule summaries |
| `GET` | `/ceph/sync/flags` | Fetch cluster flag summaries |
| `GET` | `/ceph/sync/rgw` | Fetch RGW realm, zonegroup, zone, placement target, user, bucket, and RGW-pool inventory |
| `GET` | `/ceph/sync/rbd` | Fetch RBD pool, image, and snapshot inventory |

`GET /ceph/status` returns HTTP 404 with
`detail.reason=ceph_endpoint_not_configured` when no Proxmox endpoint is
configured. If a configured endpoint cannot establish a Proxmox session, the
route returns HTTP 502, or the upstream Proxmox HTTP error status when one is
available, with `detail.reason=proxmox_session_acquisition_failed`. The
`python_exception` field contains only the sanitized exception class name;
internal exception text remains hidden unless `PROXBOX_EXPOSE_INTERNAL_ERRORS`
is explicitly enabled.

The v2 `/ceph/v2` routes are the desired-state orchestration surface. They can
validate payloads, persist endpoint-bound plans, issue independent approvals,
apply approved operations, stream operation events, reconcile state, and manage
external metric/dashboard provider records. See
[Ceph v2 Write Approval and Recovery](../operations/ceph-write-approvals.md) for
the security contract and rollout procedure. Proxmox mutations require one
exact plan-bound node, a strict payload for the `(kind, action)` pair, a live
owner-bound run lease, and one new node-consistent full UPID. Dashboard and
external provider records remain read/plan/reconcile-only; their apply and
destructive capabilities are false until durable provider authority exists.
Task references are unique globally within a provider, not merely within an
endpoint. Repeated cancellation cannot interrupt task-claim, completion, or
cancellation evidence once its durability task starts.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/ceph/v2/capabilities` | Report endpoint-scoped provider capabilities for UI gating |
| `POST` | `/ceph/v2/validate` | Validate one desired object or a full desired-state bundle |
| `POST` | `/ceph/v2/plans` | Build and persist a canonical endpoint-bound plan |
| `GET` | `/ceph/v2/plans/{plan_id}` | Inspect a persisted plan |
| `POST` | `/ceph/v2/plans/{plan_id}/approvals` | Issue one short-lived approval to an actor distinct from the requester |
| `GET` | `/ceph/v2/approvals/{approval_id}` | Recover safe approval/linked-run metadata without exposing token/hash |
| `POST` | `/ceph/v2/plans/{plan_id}/apply` | Atomically consume approval and apply the persisted plan |
| `POST` | `/ceph/v2/plan` | Compatibility alias for `POST /ceph/v2/plans` |
| `POST` | `/ceph/v2/apply` | Compatibility alias requiring a persisted plan ID and approval token; inline apply is closed |
| `GET` | `/ceph/v2/operations/{operation_id}` | Inspect an operation run |
| `GET` | `/ceph/v2/operations/{operation_id}/events` | Stream operation progress as SSE |
| `POST` | `/ceph/v2/reconcile` | Reconcile desired state against provider state |
| `GET` | `/ceph/v2/metrics` | Return Ceph metrics |
| `GET` | `/ceph/v2/metrics/sources` | List Prometheus metric sources |
| `POST` | `/ceph/v2/metrics/sources` | Create a Prometheus metric source |
| `POST` | `/ceph/v2/metrics/sources/{source_id}/validate` | Validate a Prometheus metric source |
| `GET` | `/ceph/v2/dashboard/endpoints` | List dashboard endpoints |
| `POST` | `/ceph/v2/dashboard/endpoints` | Create a dashboard endpoint |
| `POST` | `/ceph/v2/dashboard/endpoints/{endpoint_id}/validate` | Validate dashboard reachability |
| `GET` | `/ceph/v2/external/clusters` | List external Ceph clusters |
| `POST` | `/ceph/v2/external/clusters` | Create an external Ceph cluster |
| `POST` | `/ceph/v2/external/clusters/{cluster_id}/capabilities` | Probe capabilities for an external cluster |

Proxmox plan/approval/apply requires an explicit local endpoint ID and exactly
one request-private session created from it. `netbox-ceph` obtains this backend
ID through its durable netbox-proxbox endpoint mapping; the NetBox plugin PK is
not accepted as an equivalent selector. A stable server-keyed revision of
the full mutation-relevant endpoint schema is persisted with the plan,
approval, and run. That revision, the endpoint/session schema, `enabled`, and
`allow_writes` are checked again immediately before every SDK mutation. Both
`PROXBOX_ENABLE_CEPH_V2_WRITES` and
`PROXBOX_CEPH_TRUSTED_ACTOR_GATEWAY` default false and must be explicitly true
before capability/approval/apply can authorize a mutation. Dispatch intent is
durable before the call; a syntactically valid UPID is submitted until terminal
polling proves completed/failed, otherwise the run is `outcome_unknown`.
Expired in-flight leases are atomically recovered to the same conservative
state. The raw approval token is returned once and stored only as a hash.
Reconcile is read-only, and non-Proxmox apply remains closed until an equivalent
durable selector and fresh write gate exist.

## Intent (`/intent`)

Intent routes support the NetBox-to-Proxmox branch workflow. Planning is
read-only. Applying diffs, tagging guests, approving deletion requests, and
executing approved deletion requests are gated by the same write boundary used
by VM operational verbs.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/intent/plan` | Validate NetBox branch diffs before merge confirmation |
| `POST` | `/intent/apply` | Apply permitted QEMU, LXC, or firewall diffs |
| `POST` | `/intent/deletion-requests/{deletion_request_id}/approve` | Approve a pending deletion request |
| `POST` | `/intent/deletion-requests/{deletion_request_id}/reject` | Reject a deletion request |
| `POST` | `/intent/deletion-requests/{deletion_request_id}/execute` | Execute an approved deletion request |
| `PUT` | `/intent/tag-pending-deletion` | Add the pending-deletion Proxmox tag without destroying a guest |
| `PUT` | `/intent/untag-pending-deletion` | Remove the pending-deletion Proxmox tag |

### Apply payload fields

`POST /intent/apply` carries one payload per QEMU or LXC diff. The table lists
what each field does. A field that is absent or null requests no change.

| Field | Kind | Create | Update |
|---|---|---|---|
| `vmid`, `node` | both | Target identity | Routing only. A `node` that is not the guest's current node fails with `toctou_mismatch`; an update never migrates a guest. |
| `name` | QEMU | Applied | Applied |
| `hostname` | LXC | Applied (required) | Applied |
| `cores`, `memory_mib` | both | Applied | Applied. Refused with `update_requires_vm_stop` while the guest runs. |
| `swap` | LXC | Applied | Applied |
| `tags`, `description` | both | Applied | Applied |
| `cloud_init` | both | Applied | Applied |
| `disks`, `nics` | both | Applied per slot | Applied per slot |
| `storage` | LXC | Applied | Not applied |
| `ostemplate`, `rootfs`, `password` | LXC | Applied | Not applied |
| `iso` | QEMU | Attached as `ide2` with `media=cdrom` | Not applied |
| `template_vmid` | QEMU | Returns `not_implemented` | Not applied |
| `disk_gb` | both | Never applied | Never applied |

Two keys from older `netbox-proxbox` releases stay accepted as aliases:
`memory` for `memory_mib`, and on LXC payloads `name` for `hostname`.

The schema keeps unknown keys instead of discarding them. When a request
provides `disk_gb` or any unknown key with a value, the per-diff result
`message` ends with `Not applied (unsupported fields): <names>`. The
description comparison ignores the trailing newline that Proxmox appends, so
an unchanged description does not produce a write.

## Proxmox Service Monitoring (`/proxmox`)

Read-only, agentless systemd service-monitoring for a Proxmox endpoint, pulled
over SSH using the endpoint's own registered SSH credential — no Proxmox-side
agent required. `endpoint_id` is the **NetBox-side** `ProxmoxEndpoint` id (the
same id space the browser SSH terminal uses), not proxbox-api's own SQLite
endpoint id used by the Cloud Image Build Pipeline / Azure VHD import.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/proxmox/services/systemd` | Read current `systemctl show` state for one or more systemd units on a Proxmox endpoint |

**Request:** `endpoint_id` (required, NetBox `ProxmoxEndpoint` id) and an
optional repeated and/or comma-separated `units` query parameter. When `units`
is omitted, the endpoint's NetBox `service_monitoring_units` value is used,
falling back to the default 11-unit Proxmox set (`pve-cluster.service`,
`corosync.service`, `pvedaemon.service`, `pveproxy.service`,
`pvestatd.service`, `pve-firewall.service`, `pvescheduler.service`,
`spiceproxy.service`, `qmeventd.service`, `pve-ha-lrm.service`,
`pve-ha-crm.service`) when that value is also empty. Unit names are validated
against `^[A-Za-z0-9_][A-Za-z0-9_.@:-]*$`, must not contain `..`, are capped
at 100 characters each, and at most 32 units may be requested per call.

**Response (`ProxmoxServicesResponse`):** `endpoint_id`, `host`,
`collected_at`, `reachable`, `services` (list of `ProxmoxServiceRecord`:
`unit`, `id`, `load_state`, `active_state`, `sub_state`, `result`, `main_pid`,
`exec_main_code`, `exec_main_status`, `n_restarts`,
`active_enter_timestamp`, `unit_file_state`), and an optional `error`
(`reason`, `detail`). `reachable=false` (SSH transport could not be reached —
connect timeout, refused, or authentication failure) is a legitimate
monitoring result and is returned as HTTP 200 with empty `services` and a
populated `error`, not as an HTTP error.

**Eligibility gate:** the route refuses to fetch SSH credentials or run any
command unless the NetBox `ProxmoxEndpoint` is `enabled`,
`service_monitoring_enabled=true`, `allow_writes=true`,
`access_methods="api_ssh"`, has complete registered SSH credentials, and
remote execution is not disabled for the endpoint (`effective_remote_execution_enabled`; an explicit `false` on it or on the legacy `effective_rpc_enabled` denies, and absent fields default to enabled). Failing this gate returns `403`
with a `reason` such as `service_monitoring_endpoint_disabled`,
`service_monitoring_disabled`, or `service_monitoring_ineligible`. Unknown
`endpoint_id` returns `404`; malformed `units` returns `422`.

**Execution:** the SSH command is a fixed-argv `systemctl show --no-pager -p
<prop> ... -- <unit> ...` (no `sudo` required); each unit name is additionally
`shlex.quote`'d as defense in depth even though it was already regex-validated.
The SSH call is bounded by a 10-second timeout — a timeout is reported via
`error.reason="command_timeout"` with `reachable=true`, not raised as an
exception.

Called by trusted service callers that forward the unit state; not intended to
be called directly by end users.

## Metrics queries (`/proxmox/metrics`)

The standalone metrics route accepts one authenticated, short-lived query
request and does not persist InfluxDB credentials or read Proxmox metric-server
configuration. The caller supplies the InfluxDB v2 URL, organization, bucket,
token, time window, measurement, optional field/tag predicates, optional
aggregate-window function, and explicit row/response limits.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/proxmox/metrics/influx/query` | Execute a bounded structured Flux query and normalize annotated CSV or supported JSON into one stable response |
| `POST` | `/proxmox/metrics/pull/query` | Resolve one configured endpoint, call only `cluster/metrics/export`, and normalize bounded canonical samples |

The request has no raw Flux field. URL values must be HTTPS without embedded
credentials, query strings, or fragments. The backend validates the resolved
destination with the shared SSRF policy and pins the validated IP for the
outbound connection; redirects and proxy environment variables are disabled.
TLS verification remains required unless `PROXBOX_ALLOW_INSECURE_INFLUX_TLS` is
explicitly enabled by the operator. Relative Influx durations and
timezone-qualified RFC3339 timestamps are accepted for `start`/`stop`; timeout,
row, filter, upstream response-byte, and normalized response-byte bounds are
enforced by the schema and client.
The response contains `columns`, `rows`, `row_count`, `truncated`,
`query_window`, `captured_at`, and `response_format`. Upstream failures return
stable `reason` values without upstream bodies, URLs, or credentials.

The pull request accepts an exact endpoint ID or one selector and bounded time, object, metric,
row, and byte filters. `history=true` requires `start_time`. Callers cannot
supply a Proxmox path. The response uses canonical `object_id`, `metric`,
`timestamp`, `value`, `metric_type`, and `source` fields and reports collapsed
exact duplicates. Provider failures and malformed or conflicting rows map to
secret-safe typed errors.

The response byte bound is applied during the authenticated upstream stream,
before JSON decoding. Identity encoding is required and automatic transport
decompression is disabled. Redirects are rejected before an authenticated
request can leave the selected endpoint, and boolean query parameters are
encoded as Proxmox-compatible `0` or `1` values. The service reads through the
pinned SDK's public bounded-read method (`proxmox-sdk==0.0.16.post2`), which owns the
byte limit, encoding, and redirect guarantees.

This transport contract is intentionally separate from any metric-server
configuration route. Configuration persistence, encryption, permissions, and
consumer-specific proxy behavior remain outside proxbox-api.

## Cloud (`/cloud`)

Cloud routes power the cloud management portal. Most routes that touch Proxmox writes
require `ProxmoxEndpoint.allow_writes=true`; remote SSH execution for the cloud
image build pipeline also requires `PROXBOX_ENABLE_CLOUD_IMAGE_EXECUTION=true`.
PVE product builds in the catalog use `provider="proxmox_iso"` with official
Proxmox VE installer ISO media; `debian_cloud_image` is rejected for PVE.
Generated PVE setup uses graphical VGA for noVNC, while serial-only
`serial0`/`vga serial0` remains limited to serial appliance products such as
pfSense and OPNsense.
Talos uses the direct Proxmox API build path: its nocloud qcow2 is imported
unmodified with the standard cloud-init drive. The request must name the image
with an explicit `image_url`; the default image URL is never used for Talos.
proxbox-api generates no product user-data and writes no snippet. Proxmox still
writes its own default cloud-config to the drive, which Talos ignores; Talos
reads only the network configuration from it.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/cloud/templates` | List active NetBox cloud templates |
| `GET` | `/cloud/templates/versions` | List product/version catalog entries for cloud image builds |
| `GET` | `/cloud/vm/templates` | Discover live QEMU Cloud-Init templates from Proxmox |
| `GET` | `/cloud/vm/{vmid}/disks` | List parsed live QEMU disk configuration for one endpoint and node |
| `POST` | `/cloud/vm/{vmid}/disks/move` | Move one QEMU disk with the Proxmox `move_disk` API and optionally wait for its task |
| `POST` | `/cloud/vm/clone` | Clone a QEMU template without Cloud-Init configuration and leave it stopped |
| `PATCH` | `/cloud/vm/{vmid}/hardware` | Edit allowlisted CPU, memory, agent, and network-device fields without lifecycle actions |
| `GET` | `/cloud/vm/{vmid}/guest/identity` | Read guest-agent ping, host name, and interface inventory |
| `POST` | `/cloud/vm/{vmid}/guest/identity` | Write fixed Debian ifupdown identity files while every virtual link is down |
| `GET` | `/cloud/vm/{vmid}/guest/packages/versions` | Run fixed `pveversion --verbose` argv through the guest agent |
| `POST` | `/cloud/vm/{vmid}/guest/packages/upgrade` | Start a tracked fixed-argv Debian package upgrade |
| `GET` | `/cloud/vm/{vmid}/guest/packages/upgrade/{operation_id}` | Read package-upgrade state and its redacted 16 KiB output tail |
| `GET` | `/cloud/cluster/{endpoint_id}/status` | Read normalized standalone or cluster status and version compatibility data |
| `POST` | `/cloud/cluster/{endpoint_id}/create` | Create a cluster on a confirmed standalone endpoint |
| `POST` | `/cloud/cluster/{endpoint_id}/join` | Join a guest-free standalone endpoint using a peer's stored password credential |
| `GET` | `/cloud/cluster/operations/{operation_id}` | Reconcile an endpoint-bound durable cluster create or join operation |
| `POST` | `/cloud/cluster/operations/{operation_id}/acknowledge` | Close a human-repaired `recovery_required` cluster operation without issuing a Proxmox write |
| `GET` | `/cloud/nodes/{node}/network` | List node network interfaces and explicit staged changes |
| `DELETE` | `/cloud/nodes/{node}/network/pending` | Discard staged node network changes after the endpoint write gate |
| `POST` | `/cloud/nodes/{node}/network/{iface}/vlan-aware` | Stage and optionally apply a bridge VLAN-aware change |
| `POST` | `/cloud/vm/provision` | Clone/configure a QEMU VM from a template and return JSON |
| `POST` | `/cloud/vm/provision/stream` | Clone/configure a QEMU VM and stream progress as SSE |
| `GET` | `/cloud/lxc/templates` | List LXC templates from Proxmox storage |
| `POST` | `/cloud/lxc/provision` | Create an LXC container |
| `POST` | `/cloud/templates/images` | Build a bootable Proxmox template from a cloud image URL or render the remote pipeline response |
| `POST` | `/cloud/templates/pve` | Render PVE installer cloud-init payloads and optionally create the VM |
| `GET` | `/cloud/proxmox-endpoint/by-url` | Resolve a stored Proxmox endpoint by URL |
| `POST` | `/cloud/image-factory/builds` | Create or dry-run a Packer image factory build |
| `GET` | `/cloud/image-factory/builds/{build_id}` | Inspect an active image factory build |
| `GET` | `/cloud/image-factory/builds/{build_id}/stream` | Stream image factory build progress as SSE |
| `POST` | `/cloud/image-factory/builds/{build_id}/cancel` | Cancel an active image factory build |
| `POST` | `/cloud/image-factory/validate` | Validate an image factory build request without registering a live run |
| `POST` | `/cloud/azure/vhd-imports` | Plan or execute an Azure-exported VHD import into a Proxmox VM shell |
| `POST` | `/cloud/firecracker/provision` | Provision a Firecracker micro-VM through a host-agent |
| `POST` | `/cloud/firecracker/provision/stream` | Provision a Firecracker micro-VM and stream host-agent progress as SSE |

### LXC provisioning options

`POST /cloud/lxc/provision` accepts an optional `network` object for
administrator-managed containers. It requires a validated bridge and either
`ip: "dhcp"` or an IPv4 interface in CIDR form. A static gateway must be inside
that interface's network and differ from the container address. VLAN tags and
the Proxmox firewall flag are optional. The route also accepts up to three IPv4
or IPv6 nameservers, one DNS search domain, up to sixteen supported OpenSSH
public keys, and optional `unprivileged` and `onboot` flags.

The optional `nesting` field follows the Proxmox UI default for unprivileged
containers. The route sends `features=nesting=1` only when `unprivileged` is
`true` and `nesting` is not `false`. Set `nesting` to `false` to omit the
feature. A request that sets `nesting` to `true` without `unprivileged=true` is
rejected with HTTP 422, because nesting on a privileged container weakens host
isolation. This is an additive request field, and privileged requests that omit
it are unchanged.

The route waits for both the create and the start task. A create task failure
is an error. When the container is created but its start task fails or times
out, the route logs the condition and returns the created container with its
start task ID. It does not release the managed IP lease, because the container
exists and still holds that address.

For Proxmox VE 9.1+ OCI containers, `env` accepts up to 32 validated environment
entries and sends them through the Proxmox API as its NUL-separated `env`
parameter. **Do not put secrets in `env`: Proxmox stores these values in plain
text in the container configuration.** Passwords, SSH keys, and environment
keys and values are removed from upstream provisioning errors before logging or
returning the error to a caller.

When `enforce_cloud_network` is `true`, the managed NetBox lease supplies
`net0`. The request must not include `network`, `nameserver`, or `searchdomain`;
the route returns HTTP 409 before allocating an IP if any of those fields are
present. Requests that omit every new field retain the previous create payload.
The create and start task waits accept Proxmox `OK` and exact `WARNINGS: <n>`
exit statuses as successful completion. A warning completion is logged without
the request body or secrets. All other terminal exit statuses fail the request.

The QEMU disk inventory recognizes `scsi`, `virtio`, `sata`, `ide`,
`efidisk`, `tpmstate`, and `unused` configuration keys. It excludes CD-ROM
media and `none` entries, and reports template or unused disks as non-movable.
The move route accepts only movable disk keys, a validated target storage, an
optional `raw` or `qcow2` format, and an explicit source-retention choice. It
submits exactly one Proxmox `POST /nodes/{node}/qemu/{vmid}/move_disk` request;
the route never retries that POST. When `wait=true`, it polls the returned UPID
until the task stops or the bounded timeout expires and returns the final task
status and exit status.

The node network inventory reads the full bounded Proxmox response envelope.
Proxmox reports the `interfaces` versus `interfaces.new` unified diff in the
top-level `changes` response attribute, not in individual interface rows. The
response exposes a bounded `pending_diff`, `has_pending`, and parsed interface
and field summaries. An absent attribute remains compatible and reports no
pending changes.

The node network write accepts a strict endpoint-scoped request. It changes
only Linux bridges and validates `bridge_vids` as a space-separated list of
VLAN IDs or ranges from 2 through 4094. Unless the caller explicitly sets
`allow_other_pending=true`, applying is refused when the diff touches another
interface or any target-interface key other than `bridge-vlan-aware` and
`bridge-vids`. A retry with `apply=true` applies a previously staged matching
target change without issuing a redundant interface update; the response marks
that path with `staged_only_applied=true`.

The Proxmox update schema requires `type` and makes every bridge setting
optional. The route sends `type=bridge` plus only the changed
`bridge_vlan_aware` and `bridge_vids` keys. Omitted interface settings remain
unchanged. Proxmox stages the update in `interfaces.new`. When `apply=true`,
the route calls the node network reload API and can wait for its UPID. Proxmox
requires `Sys.Modify` on `/nodes/{node}` for both update and apply.

`DELETE /cloud/nodes/{node}/network/pending` uses the same persisted endpoint
write gate as the VLAN-aware route, calls the Proxmox network revert operation,
and returns the bounded diff that was discarded. This contract depends on the
full-response envelope API in `proxmox-sdk 0.0.16.post2`; release and install the
SDK before releasing this proxbox-api change. The route does not add a database
migration.
The template clone route accepts no Cloud-Init payload and never writes a
Cloud-Init key or drive. It reuses the provisioning route's source-node,
cross-node storage, and disk-relocation rules. An omitted VMID is allocated
through `cluster/nextid`; a collision at clone dispatch remains a typed conflict
instead of being retried. The response reports the clone, relocation, and tag
task UPIDs and always reports `status="stopped"`. The route does not invoke a
start operation.

Virtual hardware updates read the current QEMU status and configuration before
writing. Every configuration PUT includes the digest returned by that read. A
digest conflict returns HTTP 409 and is never retried. CPU model, core count,
socket count, and memory changes require an explicit `stopped` status; missing,
unknown, or malformed status is a refusal. Network edits parse the existing
`netN` string, preserve the
model and MAC identity token exactly, and replace only explicitly requested
`link_down`, `bridge`, or `tag` options. A link-down change is permitted while
the VM runs. Post-clone tag writes also re-read and submit the current digest.
No hardware route stops or starts the VM.

Guest identity writes require a running VM, a successful guest-agent ping,
`link_down=1` in the `current=1` configuration for every configured `netN`, no
pending network-device change, and Debian-family OS metadata. The route repeats
the current and pending checks immediately before its first backup write. The
server owns the complete templates and fixed paths for
`/etc/network/interfaces`, `/etc/hosts`, `/etc/hostname`, and
`/etc/resolv.conf`; callers cannot supply a command or path. One UUID4 operation
identifier names a separate backup of every original file. If a replacement
write or `hostnamectl` fails, the route attempts to restore every already-written
file from its backup and returns per-file `written`, `restored`, and
`restore_failed` evidence with backup paths and SHA-256 values, never file
contents. A restore failure retains the durable guest blocker and requires
out-of-band operator recovery; automatic retry remains disabled. Hostname
application uses the fixed argv
`["hostnamectl", "set-hostname", <validated hostname>]`. A clustered PVE node
cannot be renamed. A hostname change requires a nonempty current hostname,
absence of `/etc/pve/corosync.conf`, and either an explicitly absent executable
`/usr/bin/pvecm` or `pvecm status` exit 255 containing the fixed standalone
evidence `Cannot initialize CMAP service`. Timeouts, malformed results, generic
nonzero exits, and lost agent connectivity refuse the rename. The route never
re-enables a virtual link and explicitly reports that a reboot or network
restart is still required.

Guest package operations use only fixed argv. Version inventory runs
`pveversion --verbose`. Upgrade runs `apt-get update` and then
`apt-get --yes --option Dpkg::Options::=--force-confold dist-upgrade` with
`DEBIAN_FRONTEND=noninteractive` supplied through the fixed `env` argv prefix,
never a shell. The tracked operation exposes its state, exit code, a redacted
output tail capped at 16 KiB, and whether the
guest-agent can read `/var/run/reboot-required`. Operations and guest PIDs are
durable in the operational SQLite database. The states are `running`,
`recovery_required`, `succeeded`, and `failed`. Observation uses a two-hour
budget without holding the initiating HTTP request open. A timeout,
cancellation, restart, or lost guest-agent connection keeps the guest lease and
sets `recovery_required`; a later endpoint-bound status read resumes
`exec-status` observation of the stored PID. No second upgrade starts
automatically.

Cluster create and join use only the Proxmox API. Join refuses an already
clustered node, any QEMU or LXC guest on the joining endpoint, incompatible
cluster API versions, incompatible PVE major versions, and a confirmation that
does not match the peer's live cluster name. The peer fingerprint, address, and
cluster name come from its `cluster/config/join` response. The peer root
password comes only from the stored endpoint credential. A token-only peer is
refused, and no credential appears in responses, diagnostics, logs, or durable
records. Create and join persist intent before dispatch and hold database-unique
endpoint leases; join atomically owns both the joining and peer endpoints.
Transport loss, cancellation, timeout, or an invalid response after dispatch
sets `recovery_required`. `GET /cloud/cluster/operations/{operation_id}` hides
cross-endpoint records with 404 and reconciles both nodes. Join succeeds only
when the peer reports quorum and lists the joining node as a member, and the
joining node reports the same quorate cluster. The write-gated acknowledge
route requires the exact operation ID and only releases a human-repaired
`recovery_required` record; it performs no Proxmox write.

Cross-node QEMU provisioning reads the storage inventory once and requires the
requested storage to exist on the target node with no explicit non-available
status. A missing or unavailable destination is refused with
`target_storage_unavailable`, and an inventory lookup failure is refused with
`storage_lookup_failed`, before the clone is created. Shared storage present on
the template node is passed directly to the clone. Otherwise, proxbox-api clones
without a storage override and runs disk relocation as a separate REST
`relocate_disk` step. It moves each non-Cloud-Init, non-CD-ROM data disk on the
target node with `delete=0`; the source volumes remain as unused disks. JSON
success responses return those task IDs in dispatch order in `relocate_upids`.
If a move dispatch or task wait fails, `relocate_disk_failed` includes the
failed disk and the per-disk UPIDs already dispatched. A failed or malformed
read of the cloned VM config, or a config that lists no disk, returns the same
refusal with `failed_disk` set to `null` before configuration or start. SSE error and completion
events carry the same partial evidence. Requests may define up to eight `extra_networks` at
`net1` through `net31`; existing MAC addresses are preserved. Extra networks
are rejected with HTTP 422 when `enforce_cloud_network=true`, because the
managed tenant network policy owns NIC placement. They also require a readable
VM config; otherwise the request fails with HTTP 502 `config_read_failed`.

## SSH (`/ssh`)

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/ssh/sessions` | Create a short-lived SSH terminal session |
| `WS` | `/ssh/sessions/{session_id}/ws` | Attach to the terminal session over WebSocket |
