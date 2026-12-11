# proxbox_api/routes/cloud Directory Guide

## Workspace Context

This file lives at `<repository-root>/proxbox_api/routes/cloud/CLAUDE.md` inside the `personal-context` workspace.
Workspace guidance: `/root/personal-context/CLAUDE.md`.
Per-repo deep-dive: `/root/personal-context/claude-reference/proxbox-api.md`.
Submodule layout and cross-repo links: `/root/personal-context/claude-reference/dependency-map.md`.

---

## Purpose

Cloud runtime routes mounted at `/cloud/*`: live QEMU Cloud-Init template
discovery, QEMU/Firecracker provisioning, the image catalog/factory, PVE
template listing, the **Cloud Image Build Pipeline** that bakes bootable
Proxmox VM templates from a cloud image plus a cloud-init `#cloud-config`, and
the **Azure VHD Import Pipeline** that downloads an Azure-exported VHD,
converts it to QCOW2, and attaches it to a generated Proxmox VM shell.

## Modules

- `templates.py` — QEMU template listing/catalog helpers.
- `qemu_templates.py` — `GET /cloud/vm/templates`, live Proxmox QEMU template
  discovery for an endpoint. It filters cluster resources to QEMU templates and,
  by default, only returns templates whose config contains a Cloud-Init drive or
  `cicustom` metadata.
- `catalog.py` — `/cloud/catalog` tenant-visible catalog.
- `image_factory.py` — `/cloud/template-images` image factory.
- `pve_templates`/`pve_template.py` — PVE template listing + the operator-facing
  `ssh root@host` + `tee` block helper.
- `cloud_init_templates.py`, `pve_cloudinit_payload.py` — cloud-init payload
  helpers.
- `template_images.py` — `POST /cloud/templates/images` (the build entrypoint)
  and `POST /cloud/templates/images/preflight` (versioned, read-only target
  validation).
- `storage_downloads.py` — typed `POST /cloud/storage/download-url` ISO download
  dispatch with the endpoint write gate, SSRF validation, mandatory certificate
  verification, checksum validation, and task-UPID response validation. The URL
  hostname must exactly match `storage_download_allowed_hosts`; an empty list
  disables downloads. The settings cache can delay revocation for five minutes,
  while an upstream caller may recheck the setting without a cache. This allowlist reduces
  but does not eliminate the DNS TOCTOU between proxbox-api validation and the
  later Proxmox-host fetch. Allow only trusted vendor hosts without open
  redirects.
- `endpoint_authority.py` — shared authoritative endpoint refresh and broad
  write-gate helpers for Cloud mutation routes.
- `pipeline_scripts.py` — builds the remote bake script and runs it over SSH.
- `azure_vhd_imports.py` — `POST /cloud/azure/vhd-imports`, the Azure disk
  import entrypoint.
- `azure_vhd_pipeline.py` — renders the `curl` + `qemu-img convert` + `qm`
  import script and optionally runs it over SSH.
- `provision.py`, `provision_stream.py` — QEMU provision (REST + SSE).
- `network.py` — `GET /cloud/network/available-ips`, a read-only NetBox
  available-IP peek for the configured customer prefix.
- `node_network.py` — typed endpoint-scoped node network inventory and Linux
  bridge VLAN-aware writes. Inventory uses the proxmox-sdk bounded response
  envelope because Proxmox reports the `interfaces` versus `interfaces.new`
  diff in the top-level `changes` response attribute. The route exposes the
  bounded diff and parses touched `iface` stanzas for the apply safety guard.
  The update sends required `type=bridge` plus only changed VLAN keys. Apply
  refuses changes on another interface or unrelated keys by default, can apply
  an already staged matching target without a redundant PUT, uses the endpoint
  write gate, and can wait for the reload UPID. The write-gated pending DELETE
  route calls the Proxmox network revert operation and returns the bounded diff
  that was discarded.
  bridge VLAN-aware writes. The update sends required `type=bridge` plus only
  changed VLAN keys. Apply refuses unrelated explicit staged changes by
  default, uses the endpoint write gate, and can wait for the reload UPID.
- `vm_clone.py` — `POST /cloud/vm/clone`, a template clone without Cloud-Init
  fields or a start action. It reuses the provision route's cross-node storage
  and relocation rules and always reports the result as stopped.
- `vm_hardware.py` — `PATCH /cloud/vm/{vmid}/hardware`, allowlisted virtual
  hardware and lossless `netN` option edits. CPU topology and memory changes
  require an explicit stopped status; link-down changes may be made while it
  runs. Every config PUT carries the digest from the immediately preceding
  config read and maps digest conflicts to HTTP 409 without retrying.
- `nested_guest.py`, `guest_identity.py`, `guest_packages.py` — bounded fixed-
  argv QEMU guest-agent helpers, Debian ifupdown identity files, PVE package
  versions, and durable package upgrades. Callers cannot supply commands or
  file paths. `nested_operations.py` owns database-enforced guest and cluster
  leases and durable operation state.
- `cluster_lifecycle.py` — typed cluster status, create, and join routes. Join
  requires a guest-free standalone node and compatible API/PVE versions and
  resolves the peer password only from its stored endpoint credential. Create
  and join persist intent before dispatch, and their operation routes reconcile
  or explicitly acknowledge uncertain outcomes.
- `firecracker.py` — `/cloud/firecracker/provision` (+ stream).
- `lxc.py` — `GET /cloud/lxc/templates` (read-only CT-template listing) and
  `POST /cloud/lxc/provision` (write). **Gate distinction:** template listing is a
  read and resolves the endpoint via `_endpoint_for_read` (existence + `enabled`),
  the same read gate as `qemu_templates.py` — it must NOT use the `allow_writes`
  write gate `_gate` (doing so 403'd the Templates tab on write-disabled
  endpoints). `provision_lxc` is a real write and keeps `_gate`. Administrator
  provisioning can set a strictly validated explicit `net0`, DNS servers and
  search domain, SSH public keys, `unprivileged`, `onboot`, and Proxmox VE 9.1+
  OCI runtime environment entries. The managed `enforce_cloud_network` path
  remains authoritative and rejects caller-supplied network, nameserver, or
  search-domain fields before allocating an IP. OCI environment values must not
  contain secrets because Proxmox stores them in plain text in the container
  configuration. Provisioning errors must scrub the password, SSH keys, and
  environment pairs and values before logging or returning a 502 response.

## Cloud Image Build Pipeline (`POST /cloud/templates/images`)

### Endpoint-scoped preflight (`POST /cloud/templates/images/preflight`)

The preflight v1 request names one persisted `ProxmoxEndpoint.id`. Resolution
must return exactly one enabled database-backed session whose
`db_endpoint_id` equals that id. Never select the first session and never use
the write gate as a read resolver. The service then performs only these GETs:

- `cluster/status` for the requested node;
- `nodes/{node}/storage` for active/enabled storage and configured content;
- `cluster/nextid?vmid=<requested>` as the authoritative VMID availability
  probe; and
- `cluster/resources?type=vm` only as a supplemental collision signal because
  endpoint RBAC may hide VMs from enumeration.

It works when `allow_writes=false`; `writes_enabled` is informational. Every
capability is `passed`, `failed`, or `unsupported`, with stable findings shaped
as `{code, severity, target, message}`. Upstream exception strings are never
returned. Malformed collection payloads must fail closed as `unsupported`, and
storage readiness requires explicit healthy `enabled` and `active` state;
missing state must never be inferred as healthy. VMID denial, malformed
`nextid` payloads, or a result other than the requested VMID must never become
success merely because resource enumeration is empty.

Both preflight and execution derive storage roles from the same normalized
build target. Image storage requires `iso` for `provider="proxmox_iso"` and
is not a readiness dependency for release/source providers; VM storage always requires `images`; and
snippet storage requires `snippets` only when that provider writes snippets.
Do **not** require configured content `import`: `import` is the request value
sent to the separate storage `download-url` POST, not a storage content type.

The preflight service is deliberately read-only. Keep all Proxmox calls in
`services/packer_preflight.py` as GETs, and keep mutation clients, `_gate()`,
task waits, and SSH execution out of that module.

Readiness callers may omit `recipe_digest` for v1 compatibility, but an
executable approval requires the opaque, domain-separated HMAC binding returned
by a non-executing build plan; never expose a raw script hash. A ready response
with that binding carries a signed five-minute `plan_token`; a separate keyed
binding authenticates endpoint configuration alongside target, storage roles,
VMID, and recipe without writing the database; that binding includes the narrow
packer capability so changing it invalidates an outstanding plan. Execution
must authenticate the token, rerun preflight, authoritatively refresh and
revalidate the broad gate before the narrow gate and SSH target again
immediately before the write boundary, and consume the plan UUID exactly once
into the durable operation journal and unique `endpoint_id:vmid` blocker.

The netbox-packer-shaped fixture under `tests/fixtures/` is producer-owned
compatibility intent, not downstream conformance evidence. Keep
`PROXBOX_ENABLE_CLOUD_IMAGE_EXECUTION` unset/false in staging and production
until a compatible netbox-packer release with endpoint-bound authorization is
deployed and validated against the released proxbox-api contract; planning and
GET-only preflight remain available during this rollout hold. Enabling remote
execution does not replace either endpoint write gate.

`build_cloud_image_template()` in `template_images.py` has two paths:

1. **Direct Proxmox API build** — when `execute`, `provider`, `user_data_yaml`,
   and `first_boot_script` are all unset and the product is a plain image: requires `endpoint_id`,
   `target_node`, `image_url`; downloads via the Proxmox storage API and builds
   through the proxmox-sdk session. Talos is a direct-only plain Linux image:
   its nocloud qcow2 is imported unmodified and receives the standard cloud-init
   drive. It requires an explicit `image_url` (the default image URL is refused),
   and proxbox-api generates no product user-data and writes no snippet. Proxmox
   still writes its default cloud-config to the drive; Talos ignores it and reads
   only the network configuration.
2. **Pipeline build** — when `execute is not None`, `provider is not None`,
   `user_data_yaml is not None`, `first_boot_script is not None`, or the product is
   pfSense/OPNsense: routes to
   `build_pipeline_response(req)` in `pipeline_scripts.py`, which renders a bash
   bake script (download image, `qm` create, write the `cicustom` user-data
   snippet, `qm template`). When `execute=true`, the route uses the separate
   async bound executor to run it on the Proxmox host over SSH and refuses the
   old synchronous helper. This path sets `qm ... --agent enabled=1` before templating so
   clones inherit the Proxmox-side QEMU guest agent setting.

Both paths keep raw exception text outside HTTP responses and logs. Pipeline
execution converts unexpected subprocess failures to fixed diagnostics; direct
SDK failures return fixed `proxmox_build_failed` detail, and cleanup failures
must not mask an otherwise valid response.

QEMU VM provisioning (`POST /cloud/vm/provision` and
`POST /cloud/vm/provision/stream`) accepts optional `sockets`, `bridge`,
`vlan_tag`, and `disk_gb` overrides plus `enable_agent` (default `True`). It also
accepts up to eight extra data disks, up to eight extra network interfaces,
Proxmox tags, and a description. Extra interfaces use `net1` through `net31`,
preserve an existing MAC at the requested index, and accept an explicit bridge,
optional VLAN tag, supported model, and optional firewall flag. They are
refused with `extra_networks_not_allowed_with_cloud_network` when
`enforce_cloud_network=true`, because the tenant network policy owns NIC
placement. Extra interfaces also require a successful mapping-shaped config
read, so an existing MAC is never silently replaced; an unreadable config
returns HTTP 502 `config_read_failed` before any config write. Extra
disk storage resolves from the disk, the request, then an attached disk in the
cloned VM config. Config inference prefers `scsi0`, then the lowest-numbered
disk, and ignores network, description, CD-ROM, and Cloud-Init values. An
extra-disk request requires a successful mapping-shaped config read. The route
returns HTTP 502 with `config_read_failed` before any config write when that
read fails or is malformed. It sends the read digest with the shared config
write when Proxmox supplies one. The route also rejects an occupied extra-disk
slot after the clone and before that write. Tags are lowercased and joined with
semicolons for the Proxmox `tags` value. These fields and the existing overrides
are applied through the Proxmox API after clone and before start, preserving the
existing `net0` model/MAC when overriding bridge or VLAN tag, and forcing
`agent=enabled=1` on the clone when `enable_agent` is true. The nested
`cloud_init` payload accepts an optional `password` that is written as the
Proxmox `cipassword` cloud-init field, so a cloned VM supports username+password
SSH when the source template also permits password auth (`ssh_pwauth: true`,
baked by netbox-packer). `cipassword`/`password` are treated as secrets: they are
never logged and are redacted by `utils/log_scrubbing.scrub_cloud_init` at the
journal/write boundary. The redaction is applied **on every provisioning error
surface** (#222): the QEMU REST step-rollback wrapper scrubs even on the default
`enforce_cloud_network=False` path (parity with the SSE stream, which always
scrubs), and the LXC `provision_lxc` failure handler scrubs the 502 body + log
line too (the LXC create carries a `password` field). `CloudInitPayload.password`
is bounded to `max_length=128`.

For a cross-node clone with a requested storage, provisioning reads
`cluster/resources?type=storage` exactly once. It refuses with
`target_storage_unavailable` before cloning unless the storage has a target-node
row whose status is absent or `available`. It uses the existing direct clone
behavior when the same inventory has a template-node row with `shared=1`.
Otherwise it clones without the `storage` parameter and then runs relocation as
a separate REST `relocate_disk` step: it reads the new VM config on the target
node and moves every eligible data disk to the requested storage. Cloud-Init
drives, CD-ROMs, and disks already on the destination are excluded. Each
`move_disk` call uses `delete=0`, so Proxmox retains the source volume as an
unused disk. Storage discovery failures return `storage_lookup_failed` before
the clone. The relocation config read is inside the same evidence boundary:
a read failure, a non-mapping payload (`null`, a list, an empty `data`
envelope), or a config that lists no disk returns `relocate_disk_failed` with
`failed_disk=null`, the VMID, target node, and clone UPID, and configuration
and start never run. A dispatch or task-wait failure returns
`relocate_disk_failed` with
the failed disk and a disk-to-UPID map for every move dispatched so far. REST
success responses expose the move task IDs in dispatch order as
`relocate_upids`; SSE reports the `relocate_disk` step as skipped, done, or
error, and its error and completion events retain the same partial evidence.

QEMU and LXC provisioning also accept `enforce_cloud_network` (default
`false`). When true, proxbox-api resolves the customer-network settings from
`ProxboxPluginSettings` through `runtime_settings`, requires a configured
`cloud_customer_prefix_id`, `cloud_customer_bridge`, and
`cloud_customer_gateway`, allocates the next available NetBox IP from
`POST /api/ipam/prefixes/{id}/available-ips/`, and ignores caller-supplied
bridge/VLAN/IP values in favor of the configured bridge, VLAN tag, allocated
CIDR, and gateway. QEMU injects the allocated CIDR through Cloud-Init
`ipconfig0` and applies bridge/VLAN through `net0`; LXC sends
`net0=name=eth0,bridge=...,tag=...,ip=...,gw=...` during create.

If Proxmox provisioning fails after a NetBox allocation, the route calls the
cloud-network service's best-effort `release_ip()` rollback. After successful
QEMU provisioning, proxbox-api attempts to bind the allocated IP to the VM's
first NetBox VMInterface when the VM/interface rows already exist; if sync has
not produced them yet, the address remains occupied in NetBox and the skip is
logged rather than released.

`GET /cloud/network/available-ips?limit=N` returns the configured prefix id,
gateway, bridge, VLAN tag, lock flag, and a non-occupying list of available
addresses from NetBox. It returns HTTP 409 with `cloud network not configured`
when the required customer-network settings are missing.

For Proxmox Backup Server images, prefer the pipeline path by setting
`provider="debian_cloud_image"` so the generated PBS `#cloud-config` is written
as a `cicustom` user-data snippet. The catalog default is PBS `4.2` on Debian
Trixie (`debian-13-genericcloud-amd64.qcow2`), with product defaults that
install `proxmox-backup-server`, `qemu-guest-agent`, and `zabbix-agent2`.
Operators can override DNS search domain, nameservers, QGA, Zabbix Agent 2, and
Zabbix server through `CloudImageTemplateBuildRequest`.

For Proxmox VE images, the mounted catalog must use
`provider="proxmox_iso"` and official Proxmox VE installer ISO media. Reject
`provider="debian_cloud_image"` for PVE products; do not return to the older
pattern of installing `proxmox-ve` on a Debian generic cloud image. Generated
PVE installer/template setup must use a graphical VGA display (`std` unless
there is a product-specific reason to change it) so the Proxmox UI opens a
usable noVNC console. Keep `serial0` + `vga serial0` only for serial appliance
images that intentionally require it, currently pfSense and OPNsense serial
release/source builds.

### `cicustom` cloud-init snippet (why this exists)

A Proxmox `cicustom` user-data snippet is the **only** mechanism that runs a full
`#cloud-config` at first boot — the native cloud-init drive and the REST upload
API cannot. When `user_data_yaml` is set, the pipeline writes it verbatim to
`<snippets_storage>:snippets/<name>-pve-custom-user-data.yml` and sets
`cicustom=user=...` on the template. The schema field is on
`CloudImageTemplateBuildRequest` in `schemas/cloud_provision.py`
(`user_data_yaml: str | None`, max 65536, `extra="forbid"`).

`first_boot_script` is the mutually exclusive caller-supplied vendor-data path.
It accepts at most 65536 characters, contains no NUL byte, and starts with
`#cloud-config` or `#!`. An omitted provider defaults to `release_image`. The
release-image renderer writes it verbatim to
`<snippets_storage>:snippets/<name>-<sha256-prefix>-first-boot.sh` with mode
`0600`. The prefix is the first 16 hexadecimal characters of the SHA-256 digest
of the exact UTF-8 script bytes. Equal scripts reuse the same name. Content
changes produce a content-bound name instead of reusing only the shared request
name. The renderer sets `cicustom=vendor=<volid>,meta=<volid>` and does not add
a `user=` snippet.
The exact content is part of the rendered script, so the existing keyed recipe
digest and signed plan bind the content-bound name and script without putting
the content in the preflight request or operation journal. Generated catalog
snippet names stay unchanged when the caller does not supply a script.

The caller-supplied snippet matrix is:

| Request | Result |
|---|---|
| `first_boot_script` with `provider=release_image` or `provider=debian_cloud_image` and no explicit product, or product PBS, PDM, or Firecracker | Use the caller vendor snippet and metadata snippet. Do not generate catalog user data. |
| `first_boot_script` with explicitly selected product PVE, pfSense, or OPNsense | Refuse with `first_boot_script_catalog_conflict`, because these catalog paths already generate first-boot vendor data. |
| `first_boot_script` with `provider=ubuntu_cloud_image`, `provider=proxmox_iso`, or `provider=source_tree` | Refuse with `first_boot_script_provider_not_supported`. |
| `first_boot_script` with `user_data_yaml` | Refuse with `first_boot_script_user_data_conflict`. |
| `user_data_yaml` only | Keep the existing caller-supplied `user=` snippet path. |
| Neither field | Keep the existing catalog-generated behavior and recipe digest. |

The vendor snippet is non-secret content that persists on the Proxmox host.
Callers must not put credentials or private keys in it. A line that contains
`-----BEGIN` followed by `PRIVATE KEY` is refused with
`first_boot_script_private_key_forbidden`.

For Proxmox product snippets, install `curl`/`gnupg`/`ca-certificates` from the
base Debian repositories, fetch `proxmox-release-<codename>.gpg`, and only then
write the Proxmox no-subscription repo. Do not create the Proxmox repo in
`write_files` before `package_update`; cloud-init's first `apt-get update` will
reject the unsigned repo before the key exists and abort the bootstrap.
Remove both legacy `.list` and deb822 `.sources` enterprise repo files before
each apt update, and preseed `grub-pc/install_devices` before installing
Proxmox packages so cloud-init never blocks on an interactive grub prompt.

### Remote SSH execution (gating + identity)

- Gated by `PROXBOX_ENABLE_CLOUD_IMAGE_EXECUTION=true` (a 403 with the
  enable-instruction is returned otherwise).
- `endpoint_id` is required when `execute=true`; requests without it fail closed
  with 422 before the pipeline can render or run a script.
- `execute=true` runs three endpoint gates before SSH: `_gate()` enforces
  `ProxmoxEndpoint.allow_writes=True`, `_packer_template_builds_gate()` enforces
  the separate default-off `allow_packer_template_builds=True` capability, then
  `gate_ssh_access()` enforces `ProxmoxEndpoint.access_methods="api_ssh"`. A
  write-disabled endpoint or packer-disabled endpoint returns 403 before any
  SSH attempt; the latter uses stable reason
  `packer_template_builds_disabled_for_endpoint`. An API-only endpoint returns 403
  `reason="ssh_not_enabled_for_endpoint"`.
- `preflight_plan_token` is mandatory after all three endpoint gates. Verify its
  signature, five-minute expiry, separately keyed endpoint configuration
  binding, exact target, and domain-separated HMAC recipe binding; then rerun
  preflight, force an authoritative endpoint refresh, and revalidate broad
  write, narrow packer, plan, and SSH target in that order immediately before
  atomically acquiring the operation blocker. After host-key pinning, recheck
  enabled/broad/narrow and the signed endpoint digest immediately before the
  SSH child; denial durably fails the consumed operation. Never permit plan replay.
- Direct SDK execution resolves enabled authority before opening its session,
  then refreshes both write gates and compares the original endpoint digest
  immediately before image download/import, VM creation, and template conversion;
  an operator revocation or endpoint identity change during any awaited read or
  task therefore wins.
- The selected endpoint must be enabled and carry a complete persisted binding:
  `ssh_target_node`, `ssh_host`, `ssh_username`, `ssh_port`,
  `ssh_identity_file`, and `ssh_known_host_fingerprint`. The request's
  `target_node` must match the bound node.
- Host, user, port, identity path, and host-key fingerprint are derived only
  from that binding. Legacy request SSH fields are assertions when explicitly
  supplied; a mismatch returns 409 before any subprocess starts.
- `ssh_identity_file` must resolve under `PROXBOX_SSH_KEY_DIR` and be a
  root/service-owned regular non-symlink file with no group/world permissions.
  Open it once with `O_NOFOLLOW`, verify the descriptor with `fstat`, and pass
  `/proc/self/fd/<fd>` to children so a pathname swap cannot replace the key.
  Before strict OpenSSH execution, `ssh-keyscan` output must contain a key whose
  SHA-256 fingerprint exactly matches the persisted value; only that exact key
  is written to a temporary `UserKnownHostsFile`.
- Invoke the absolute `/usr/bin/ssh` client with `-F none`; explicitly disable
  `ProxyCommand`, `ProxyJump`, and hostname canonicalization. Do not permit
  ambient OpenSSH configuration to redirect execution.

Both pipeline execution and the direct Proxmox API build path require the broad
and narrow write gates. The signed preflight remains GET-only and reports broad
write readiness informationally; it does not consume or imply the narrow
capability. Pipeline execution rechecks broad then narrow on the authoritative
endpoint refresh immediately before its target lease/write boundary. Direct SDK
execution refreshes both before download/import and once more before VM
creation.
- Run the script in a unique server-generated `systemd-run --wait --pipe`
  unit through `asyncio.create_subprocess_exec`. Drain stdout/stderr by chunks
  into byte/line counters; never retain raw output. Timeout, request
  cancellation, and the authenticated operation `/cancel` route stop that
  exact unit. Mandatory local/remote cleanup, journal updates, and session close
  must complete through repeated cancellation.
- Persist state in `CloudImageBuildOperation` without scripts, URLs,
  cloud-init, SSH material, or raw output. Never mark completion from exit code
  alone: verify the expected artifact through the Proxmox API. Preserve any
  unknown/partial state as `recovery_required`; never delete it automatically.
  Cancel/completion transitions use compare-and-swap ordering. Recovery,
  cancellation, unknown state, and lease expiry retain the unique target
  blocker until a future explicit reconciliation flow; this scope has no
  destructive recovery or automatic release.
- The runtime image bakes in `openssh-client` (Dockerfile `runtime-base`, since
  `0.0.18.post1`) — never rely on an in-container `apk add`.

### Rendered-command and storage contract

- `CloudImageBuildTarget` derives snippet requirements from the resolved
  provider. `snippets_required` is a deprecated preflight assertion only; reject
  a caller value that disagrees with the provider.
- Release/source/ISO artifacts use randomized mode-0700
  `/var/tmp/proxbox-cloud-image-<vmid>.XXXXXX` staging; release/source builds
  therefore make no image-storage readiness claim. ISO media and
  all snippets resolve from exact storage volume IDs through `pvesm path`.
  Reject custom `snippets_dir` values until an end-to-end mapping exists.
- Encode user-data, first-boot, metadata, environment, and authorized-key
  content as base64 arguments to fixed write commands. Never embed caller data
  in heredocs or other shell delimiters.
- `source_build_command` is a compatibility assertion for the typed allowlist
  `pfsense_memstickserial` or `opnsense_dvd`. The server catalog owns the fixed
  `/usr/local/libexec/proxbox` wrapper, canonical
  `/opt/proxbox/image-sources` root, and root-contained artifact. Treat caller
  source/artifact paths only as equality assertions. Verify `realpath`, root
  ownership, and non-group/world-writable modes before invoking a recipe.
- When pipeline storage is omitted, preserve the legacy `local-lvm` VM
  destination. An explicit `vm_storage` or legacy `storage` alias remains
  authoritative.

### Response privacy and contract window

`CloudImageTemplateBuildResponse` v2 is the default and executable response.
It omits image/source URLs, generated user data, first-boot scripts, rendered
build scripts, command lists, stdout, and stderr. Execution returns only an
exit code, bounded byte/line counts, and fixed typed diagnostics. Do not put
upstream exception text or process output in diagnostics or logs.

Raw rendered material is available only when callers explicitly send both
`execute=false` and `include_sensitive_preview=true`. It is nested under
`sensitive_preview`, carries an explicit sensitivity warning, and must not be
logged, persisted, or returned by an execution request. Request validation
rejects the preview flag when `execute` is true or omitted.

The application-wide request-validation handler deliberately returns a fixed
422 shape and must never serialize Pydantic `input`, validation context, field
values, signed URLs, keys, or cloud-init content.

Preflight contract v1 and safe build-response contract v2 are supported through
the `0.0.21.x` release line. A breaking replacement cannot land before
`0.0.22.0` and must be documented first. The immediate removal of legacy raw
build/output fields from default responses is a security correction and is not
covered by that backward-compatibility window. During `0.0.21.x`, legacy
`storage` remains accepted as an input-only alias for canonical `vm_storage`;
supplying both with different values is rejected, and `storage` is absent from
the response/OpenAPI model.

## Firecracker Provisioning Trust Boundary

`firecracker.py` accepts `host_agent_base_url` and optional `host_agent_token`
from the caller because `trusted-relay-service` resolves the selected NetBox Proxbox
Firecracker host/image inventory before calling this backend. proxbox-api still
validates the outbound target before constructing `FirecrackerHostAgentClient`:
the base URL must use `http` or `https`, include a hostname, omit embedded
credentials, omit query strings/fragments, and pass the shared SSRF host guard
(`ssrf.py::validate_endpoint_url`). The bearer token is forwarded only to the
validated host-agent.

Firecracker provisioning is not a `ProxmoxEndpoint` write and does not use
`allow_writes`, because Firecracker hosts have no local endpoint row. Both
mutating routes require a nonblank `X-Proxbox-Actor` header. The trust boundary
also includes the shared API key, the trusted-relay-service inventory resolution
step, and the host-agent URL SSRF validation above. Host-agent failures never
include the upstream response body; the non-streaming exception handler returns
a fixed 502 response, and streaming failures are sanitized with the same
`PROXBOX_EXPOSE_INTERNAL_ERRORS` gate as the app-level generic exception
handler: clients see `An unexpected error occurred.` by default.
Every model-returning host-agent client method validates through the shared
typed response helper. Validation failures log only schema field names and
Pydantic error types, suppress the original exception context, and raise a fixed
`FirecrackerHostAgentError`; upstream values and health status strings must not
enter REST responses, SSE diagnostics, or application logs.

The client resolves the hostname once through the shared SSRF resolver and
retains every validated address. Its dedicated HTTP transport connects only to
that address set, in order, with bounded per-address and total connect timeouts
while keeping the canonical ASCII `httpx.URL.raw_host` as the DNS, comparison,
HTTP Host, and TLS identity. Unicode, punycode, mixed-case, and trailing-dot
spellings therefore cannot diverge at the pinned-transport boundary. Scoped IPv6
addresses retain their numeric `%scope_id` when passed to httpcore. Connection
refusal and timeout advance to the next validated address; TLS and HTTP failures
do not. The custom transport must translate supported
`httpcore` request and response-stream failures into `httpx` exceptions so the
client's sanitized host-agent error boundary always handles them. Do not replace
this transport with a default resolver-backed HTTP client.

### Who calls it

`netbox-packer`'s `PackerBuildJob` (cloud_config installer) calls this endpoint
via `proxbox_client.call_proxbox_build()` with `X-Proxbox-API-Key`, passing
`user_data_yaml = installer_config.content`. The whole flow is triggerable from
the management UI at `control-plane.example.com/virtualization/packer`. See
`/root/personal-context/claude-reference/netbox-packer.md`.

Host bootstrap (bake key, configured storage content types including
`snippets,images`; the download API separately receives `content=import`,
`allow_writes=True`, NetBox Packer settings):
`deployment-specific documentation`.
Compose wiring: `deployment-specific Compose configuration`.

## Azure VHD Import Pipeline (`POST /cloud/azure/vhd-imports`)

`create_azure_vhd_import()` in `azure_vhd_imports.py` validates an
`AzureVhdImportRequest`, calls `_gate()` when `execute=true`, and delegates to
`build_azure_vhd_import_response()` in `azure_vhd_pipeline.py`.

The response always returns the generated operator script, which:

1. preflights required host tools, destination node name, VMID availability,
   target storage, and bridge presence,
2. downloads the Azure-exported VHD to `/var/lib/vz/template/cache/` with
   `curl -C -` so interrupted downloads can resume,
3. validates source and converted images with `qemu-img info`,
4. converts the VHD with `qemu-img convert -f vpc -O qcow2`,
5. creates the Proxmox VM shell with Gen1/Gen2-aware BIOS defaults,
6. imports the QCOW2 with `qm importdisk`, parses the returned volid from
   command output, and
7. attaches the imported volume as either `scsi0` (Linux) or `sata0`
   (Windows-safe first boot).

Execution details:

- `execute=true` is gated by `PROXBOX_ENABLE_CLOUD_IMAGE_EXECUTION=true`.
- `endpoint_id` is required for execute mode so `_gate()` can enforce
  `ProxmoxEndpoint.allow_writes`.
- Host, user, port, identity, and host-key fingerprint come only from the
  complete persisted endpoint binding. Caller SSH fields, including
  `ssh_known_host_fingerprint`, are compatibility assertions and must match the
  binding when supplied.
- Execution refuses endpoints without a pinned fingerprint. It opens the
  identity once, verifies and pins the scanned key, and invokes absolute
  `/usr/bin/ssh` asynchronously with `-F none`, disabled proxy/canonicalization
  options, strict host-key checking, and the identity descriptor in `pass_fds`.
  Identity and temporary known-hosts resources are closed on every outcome.
- After host-key pinning, execution forces an authoritative endpoint refresh
  and revalidates enabled/write/SSH/node/binding/assertion authority immediately
  before spawning the child. The script runs inside one unique server-generated
  `systemd-run --wait --pipe` unit; timeout and cancellation perform bounded
  local termination and remote unit cancellation through repeated caller
  cancellation, with uncertain outcomes marked as recovery-required.
- Execute-mode responses never echo the SAS URL, script, commands, stdout, or
  stderr. They expose only bounded byte/line counts, exit status, fixed
  diagnostics, and recovery state. Planning mode retains the operator plan.
- Identity rejection, host-key rejection, and failure to spawn the main SSH
  child are known pre-mutation outcomes and do not require recovery. A nonzero
  remote exit requires recovery; timeout or startup failure after child
  creation requires recovery unless targeted remote-unit cancellation is
  confirmed. Request cancellation is re-raised only after the same mandatory
  cleanup completes. Endpoint refresh failures are fixed, secret-free 409
  responses and never trigger main SSH or remote cancellation.
- The Windows-safe profile intentionally uses `sata0` + `e1000` for first boot;
  Linux defaults to `virtio-scsi-single` + `scsi0` with `discard=on` and
  `iothread=1`.

## Extension Guidance

- Keep request validation/normalization in `schemas/cloud_provision.py`, not in
  the route or pipeline helper modules.
- Preserve the `cicustom` snippet path — it is the contract that makes a full
  `#cloud-config` actually execute on cloned VMs.
- Keep Cloud Image Pipeline SSH identity restricted to
  `PROXBOX_SSH_KEY_DIR`; executable target values must come from the complete
  persisted endpoint/node binding, and strict host-key pinning must remain in
  place. Azure VHD import uses the same persisted-authority and pinned-host-key
  boundary.
- Every nested-node mutation must run `_cloud_provision_gate` before opening a
  Proxmox session. Keep `X-Proxbox-Actor` required, keep the generated proxy
  read-only, and never add a stop or start side effect to clone, hardware,
  identity, package, or cluster helpers.
- Guest identity writes require running state, a successful agent ping,
  `link_down=1` in every current `netN`, no pending network-device change, and
  Debian-family OS metadata before the first file write. Repeat the network
  checks immediately before that write. Paths and command argv remain
  server-owned constants. Back up every overwritten file under the operation
  UUID, retain SHA-256-only evidence, attempt complete rollback after partial
  failure, and keep a durable blocker when any restore fails. A hostname change
  requires a valid current hostname and affirmative standalone evidence:
  `/etc/pve/corosync.conf` must be absent and either `/usr/bin/pvecm` must be
  explicitly absent or `pvecm status` must return exit 255 with `Cannot
  initialize CMAP service`. Timeouts, malformed results, generic nonzero exits,
  and guest-agent loss are refusals.
- Nested operation states are `running`, `recovery_required`, `succeeded`,
  `failed`, and, for administrator-reviewed cluster recovery, `acknowledged`.
  Package timeouts, cancellations, restarts, and agent loss retain the guest
  lease and stored PID for later `exec-status` reconciliation. Never start a
  replacement package upgrade automatically. Cluster uncertainty retains every
  endpoint lease until reconciliation succeeds or an administrator invokes the
  exact-ID acknowledge route after external repair.
- Cluster join must re-read both endpoints' status, reject any QEMU or LXC
  guest on the joining node, compare cluster API and PVE major versions, and
  bind confirmation to the peer's live cluster name. Never accept a password
  in the request or include the stored password in a response, exception, or
  log record.
