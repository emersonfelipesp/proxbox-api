# Configuration


## Interactive execution policy

The process-only default is `PROXBOX_EXECUTION_MODE=rpc_only`. Only the exact
values `rpc_only` and `legacy` are accepted. Configure a shared, non-secret
`PROXBOX_EXECUTION_GENERATION` for coordinated cutover; its absence permits
inventory startup but leaves readiness false. Plugin settings and endpoint
flags cannot override either value, and changing the environment does not
change a running application's policy.

```dotenv
PROXBOX_EXECUTION_MODE=rpc_only
PROXBOX_EXECUTION_GENERATION=operator-selected-generation
```

See [Interactive RPC-Only Boundary](../operations/interactive-rpc-boundary.md)
for legacy compatibility, local status, shutdown ownership, and required peer
capabilities. No production activation is implied by this example.

`proxbox-api` uses SQLite for local bootstrap configuration and runtime dependencies.

## Database Location

- Default SQLite file: `$XDG_DATA_HOME/proxbox/database.db` or
  `~/.local/share/proxbox/database.db` outside containers; published images use
  an internal `/data/database.db` fallback without setting an operator variable.
- `PROXBOX_DATABASE_PATH` selects another absolute file path.
- `DATABASE_URL` remains compatible with absolute `sqlite`, `sqlite+pysqlite`,
  and `sqlite+aiosqlite` URLs. Relative/in-memory URLs and every raw `?` query
  delimiter are refused.
- If both variables are present, they must resolve to the same file. There is
  no precedence rule and no current-working-directory fallback.
- ORM: SQLModel.
- A persistent target-specific `.startup.lock` serializes the WAL probe, table
  creation, complete auth-lockout bucket/reservation/metric/key-binding schema
  validation, and all migrations across workers. SQLite installs its five-second
  busy timeout before inspecting or negotiating WAL mode. Failure is fatal, so
  the service cannot accept requests against an unintended or unwritable
  database.
- Every target is checked against legacy implicit database locations to prevent
  an empty database from reopening API-key bootstrap. The exact-value,
  one-start override is documented in the operations guide.

See [Database Operations](../operations/database.md) for container and systemd
configuration, safe migration, backup, and startup troubleshooting.
- Credential-isolated lockouts use versioned `auth_lockout_buckets` plus
  independent per-token `auth_lockout_reservations`. Reservation expiry affects
  capacity without deleting crash evidence; each renewable expiry is capped by
  a persisted absolute deadline so wedged verifiers cannot retain admission.
  Durable failure rows use
  separate bounded credential/source partitions. The legacy IP-only
  `authlockout` table is left untouched for rollback; its ambiguous rows are not
  imported into the new policy.

## NetBox Endpoint

NetBox endpoint configuration is managed with:

- `POST /netbox/endpoint`
- `GET /netbox/endpoint`
- `PUT /netbox/endpoint/{netbox_id}`
- `DELETE /netbox/endpoint/{netbox_id}`

Only one NetBox endpoint record is allowed.

The stored model now includes:

- `token_version`: `v1` or `v2`
- `token_key`: required for token v2, ignored for token v1
- `token`: the token secret
- `verify_ssl`: controls TLS certificate verification for all outbound NetBox HTTPS calls, including `ProxboxPluginSettings` runtime-settings fetches. Set this to `false` only for lab or private deployments that use self-signed certificates.
- `base_path`: the URL sub-path of NetBox, equal to its `BASE_PATH` setting. The default is empty, which means that NetBox is at the domain root. Most installations keep the default.

### NetBox token v1 example

```json
{
  "name": "netbox-primary",
  "ip_address": "10.0.0.20",
  "domain": "netbox.local",
  "port": 443,
  "token_version": "v1",
  "token": "<NETBOX_API_TOKEN>",
  "verify_ssl": true
}
```

### NetBox token v2 example

```json
{
  "name": "netbox-secondary",
  "ip_address": "10.0.0.21",
  "domain": "netbox.local",
  "port": 443,
  "token_version": "v2",
  "token_key": "token-name",
  "token": "<NETBOX_API_TOKEN_SECRET>",
  "verify_ssl": true
}
```

### NetBox under a URL sub-path

Set `base_path` when NetBox shares a domain with another application, for
example `https://example.com/netbox/`. Use the same value as `BASE_PATH` in the
NetBox configuration:

```json
{
  "name": "netbox-primary",
  "ip_address": "10.0.0.20",
  "domain": "example.com",
  "port": 443,
  "base_path": "netbox",
  "token_version": "v1",
  "token": "<NETBOX_API_TOKEN>",
  "verify_ssl": true
}
```

`netbox`, `netbox/`, and `/netbox/` are equivalent and are stored as `/netbox`.
The backend sends every request to `<base_path>/api/...`. Pagination links and
cluster URLs that NetBox returns must have the same prefix, or the backend
rejects them.

## Proxmox Endpoints

Proxmox endpoint records are managed with:

- `POST /proxmox/endpoints`
- `GET /proxmox/endpoints`
- `GET /proxmox/endpoints/{endpoint_id}`
- `PUT /proxmox/endpoints/{endpoint_id}`
- `DELETE /proxmox/endpoints/{endpoint_id}`

Authentication rules for create and update:

- Provide either `password`, or both `token_name` and `token_value`.
- `token_name` and `token_value` must be provided together.
- Endpoint names must be unique.

The optional database endpoint fields `timeout`, `max_retries`, and
`retry_backoff` inherit the effective `ProxboxPluginSettings` values when they
are null. Explicit endpoint values take precedence, including zero retries or
zero retry backoff. A database load with no endpoints, or with concrete values
for every endpoint, performs no plugin-settings request. When inheritance is
needed, one shared metadata lookup limits its async caller to 0.5 seconds and
falls back to documented defaults without caching that temporary fallback.
Metadata never supplies the encryption key. Each plugin-backed credential
acquisition uses separate fresh private authority, including legacy plaintext.
The metadata deadline does not bound credential authorization. Refused authority
or unresolved ciphertext fails with `503`; ciphertext never becomes a Proxmox
credential. A timed-out metadata worker can continue after its caller returns.

### Node device name template

`node_device_name_template` controls the NetBox Device name created for each
Proxmox node. The global `ProxboxPluginSettings` value defaults to `{node}`;
`PROXBOX_NODE_DEVICE_NAME_TEMPLATE` can override it, and a non-empty value on a
Proxmox endpoint has highest precedence. Supported placeholders are `{node}`,
`{cluster}`, `{cluster_slug}`, and `{endpoint}`. Templates must include `{node}`
and may not use format specs, conversions, attribute access, or index access.
The rendered name must be DNS-safe, each label must be at most 63 characters,
and the complete NetBox Device name must be at most 64 characters.
When a template contains `{endpoint}`, endpoint create and update validate the
literal effective endpoint name; they reject the request instead of silently
slugging or changing that identifier. A simultaneous endpoint-name and template
update validates the new values together.

For example, `{node}.{cluster}.example.com` separates clusters that reuse the
same short node name. Proxbox keeps the short name for Proxmox API paths and
typed sync identity. When a template changes, it renames a legacy short name or
a name previously managed by Proxbox. An operator-assigned Device name is
preserved. Device sync-state identity includes endpoint ID, cluster, and node,
so endpoints that expose the same cluster and short node name remain distinct.
If a backend-provided template fails syntax validation, Proxbox logs
an error naming the endpoint and template, then safely falls back to `{node}`.
If a valid template renders an invalid or over-64-character name for a specific
node, Proxbox skips that node's Device create or rename, reports an actionable
per-node sync error, and continues with the other nodes. VMs on the skipped
node remain unattached and are reported by the existing missing-Device handling.
Before applying any planned rename, Proxbox checks every rendered name in its
effective site. A name owned by the same Device is safe; a different occupant
causes only the conflicting node to be skipped, without partially applying an
earlier rename before collision discovery.
The NetBox plugin also validates templates against the synchronized inventory.

### `allow_writes` field

`ProxmoxEndpoint.allow_writes` (boolean, default `false`) is the trust boundary
for the [VM operational verbs](../api/http-reference.md#vm-operational-verbs)
(`start`, `stop`, `snapshot`, `migrate`). The gate runs before any NetBox or
Proxmox call: with the flag off, every write verb returns HTTP 403 with
`reason: "endpoint_writes_disabled"`. Read-only sync paths are not affected.
Toggle the flag from the NetBox plugin's ProxmoxEndpoint detail page; the
column was added by migration `0037_proxmoxendpoint_allow_writes` and is
backfilled to `false` for existing rows.

### Cloud Image SSH binding

Executable Cloud Image Pipeline builds require `access_methods="api_ssh"` and
a complete persisted endpoint/node binding: `ssh_target_node`, `ssh_host`,
`ssh_username`, `ssh_port`, `ssh_identity_file`, and
`ssh_known_host_fingerprint`. Configure all binding fields together or leave
all optional binding fields absent; partial bindings are rejected. The identity
path must resolve below `PROXBOX_SSH_KEY_DIR`, and the fingerprint must use the
canonical `SHA256:<43 base64 characters>` OpenSSH form.
`ssh_port` may be omitted on update, but explicit JSON `null` is rejected so a
database `NOT NULL` failure cannot occur after validation.

The build request's `target_node` must match `ssh_target_node`. Legacy request
SSH fields are optional assertions only: they cannot redirect execution, and a
mismatch is rejected before `ssh-keyscan` or `ssh` runs. The scanned server key
must match the persisted fingerprint exactly. Execution uses absolute OpenSSH
binaries with `-F none` and disables ProxyCommand, ProxyJump, and hostname
canonicalization; operator SSH config cannot redirect the connection.

Executable preflight plans are HMAC-signed with a purpose-derived key rooted in
`PROXBOX_ENCRYPTION_KEY`. Configure that key on every production worker so a
five-minute plan can be verified across workers and restarts. Without a
configured key, development mode uses a process-local seed and intentionally
invalidates outstanding plans on restart or worker change.

### Password-based example

```json
{
  "name": "pve-lab-1",
  "ip_address": "10.0.0.10",
  "domain": "pve-lab-1.local",
  "port": 8006,
  "username": "root@pam",
  "password": "<PASSWORD>",
  "verify_ssl": false
}
```

### Token-based example

```json
{
  "name": "pve-lab-token",
  "ip_address": "10.0.0.11",
  "domain": "pve-lab-token.local",
  "port": 8006,
  "username": "root@pam",
  "token_name": "api-token",
  "token_value": "<TOKEN_VALUE>",
  "verify_ssl": true
}
```

### Required Proxmox role privileges

The user/token used by `proxbox-api` needs read access to cluster, datastore,
and VM data, plus the QEMU guest-agent read endpoint so VM IP addresses can be
synced into NetBox.

Minimum privileges:

| Privilege              | Why it is needed                                         |
|------------------------|----------------------------------------------------------|
| `Datastore.Audit`      | List storages and read storage status.                   |
| `Sys.Audit`            | Read cluster status and node information.                |
| `VM.Audit`             | Read VM config, snapshots, backups, and replication.     |
| `VM.Monitor`           | Required by `agent network-get-interfaces` on PVE 8.     |
| `VM.GuestAgent.Audit`  | Required by `agent network-get-interfaces` on PVE >= 9.  |

Create or update a read-only role from any node:

```bash
pveum role add NetBoxReadOnly --privs \
  "Datastore.Audit,Sys.Audit,VM.Audit,VM.Monitor,VM.GuestAgent.Audit"

pveum role modify NetBoxReadOnly --privs \
  "Datastore.Audit,Sys.Audit,VM.Audit,VM.Monitor,VM.GuestAgent.Audit"
```

Then bind it to the user/token at the root path with propagation:

```bash
pveum acl modify / --users netbox@pam --roles NetBoxReadOnly --propagate 1
```

!!! warning "PVE 9 split out `VM.GuestAgent.*`"

    Proxmox VE 9 introduced separate `VM.GuestAgent.Audit`,
    `VM.GuestAgent.FileRead`, `VM.GuestAgent.FileWrite`,
    `VM.GuestAgent.FileSystemMgmt`, and `VM.GuestAgent.Unrestricted`
    privileges. A role created on PVE 8 (or copied from `PVEAuditor`) does
    **not** include `VM.GuestAgent.Audit`, and `agent network-get-interfaces`
    will return HTTP 403. Symptom: VMs sync but their IP addresses are missing
    from NetBox. The fix is to add `VM.GuestAgent.Audit` to the role.

## Runtime Session Behavior

- NetBox sessions are derived from the single stored NetBox endpoint.
- The NetBox endpoint `verify_ssl` value is reused by plugin-settings fetches, so self-signed NetBox certificates work consistently when verification is disabled.
- Proxmox sessions default to local database endpoint records.
- Proxmox session acquisition accepts only the local database endpoint source. Requests with `source=netbox` fail with HTTP 422 and `detail.reason=netbox_proxmox_credentials_unavailable`, because the plugin endpoint serializer intentionally never returns Proxmox passwords or token values.
- `ProxmoxSessionsDep` uses strict all-endpoint acquisition. The firewall summary and datacenter CPU-model aggregate reads opt into partial acquisition: healthy endpoint data keeps the existing top-level list body, while `X-Proxbox-Endpoint-Errors` provides the bounded failure count and up to 20 endpoint IDs without names or messages. All-endpoint failure remains an HTTP error.

## Authentication

All API requests (except bootstrap endpoints) require authentication via the `X-Proxbox-API-Key` header. Keys are stored in the SQLite database with bcrypt hashing.

See [Authentication](./authentication.md) for complete documentation on:

- Bootstrap flow for first-time setup
- Key registration and management
- Auth-exempt endpoints
- Brute-force protection

## Runtime Tunable Resolution

Most runtime tunables now resolve in the order **environment variable > `ProxboxPluginSettings` (NetBox plugin settings page) > built-in default**, via `proxbox_api/runtime_settings.py`. The settings cache TTL is 5 minutes, so changes made on the NetBox plugin settings page take effect on the next sync run without restarting the backend. Setting an environment variable still works as an override; leaving it unset means the plugin settings page is the authoritative source.

A handful of variables stay process-level only because they are read before the NetBox connection exists or are operator-only infrastructure: `PROXBOX_BIND_HOST`, `UVICORN_WORKERS`, `PROXBOX_DATABASE_PATH`, SQLite `DATABASE_URL`, `PROXBOX_ALLOW_FRESH_DATABASE_WITH_LEGACY`, `PROXBOX_RATE_LIMIT`, `PROXBOX_AUTH_LOCKOUT_THRESHOLD`, `PROXBOX_AUTH_LOCKOUT_SOURCE_THRESHOLD`, `PROXBOX_AUTH_LOCKOUT_WINDOW_SECONDS`, `PROXBOX_AUTH_LOCKOUT_MAX_BUCKETS`, `PROXBOX_AUTH_LOCKOUT_MAX_IN_FLIGHT`, `PROXBOX_AUTH_LOCKOUT_MAX_GLOBAL_IN_FLIGHT`, `PROXBOX_AUTH_LOCKOUT_VERIFICATION_MAX_SECONDS`, `PROXBOX_AUTH_MAX_ACTIVE_KEYS`, `PROXBOX_AUTH_LOCKOUT_HMAC_KEY` / `PROXBOX_AUTH_LOCKOUT_HMAC_KEY_FILE`, `PROXBOX_TRUSTED_PROXIES`, `PROXBOX_ENCRYPTION_KEY` / `PROXBOX_ENCRYPTION_KEY_FILE`, `PROXBOX_STRICT_STARTUP`, `PROXBOX_SKIP_NETBOX_BOOTSTRAP`, `PROXBOX_GENERATED_DIR`, `PROXBOX_RUNTIME_CODEGEN_ENABLED`, `PROXBOX_CORS_EXTRA_ORIGINS`, and `PROXBOX_GUEST_AGENT_TIMEOUT`. The rest map 1:1 to `ProxboxPluginSettings` fields and can be edited from the NetBox plugin settings page.

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `PROXBOX_DATABASE_PATH` | unset | Optional absolute operational SQLite path. Relative paths are refused and the service never falls back to its working directory. |
| `DATABASE_URL` | unset | Compatibility input for an absolute local SQLite URL, such as `sqlite:////var/lib/proxbox-api/database.db`. If set with `PROXBOX_DATABASE_PATH`, both must select the same file. Raw `?` delimiters and queries are refused. |
| `UVICORN_WORKERS` | image default `1`; production may override | Worker count used by the raw-image entrypoint. It must be explicitly `1` for the isolated fresh-database recovery override. |
| `PROXBOX_ALLOW_FRESH_DATABASE_WITH_LEGACY` | unset | Security-sensitive, exact-value `1` override for one audited startup of a deliberately fresh control plane while a different legacy database exists. Stop all workers, set `UVICORN_WORKERS=1`, isolate traffic, register the first API key, then remove the override and restore workers. A durable sibling marker prevents reuse. |
| `PROXBOX_NETBOX_TIMEOUT` | `120` | NetBox API client timeout in seconds. Applied to `netbox-sdk` config and underlying requests. |
| `PROXBOX_NETBOX_MAX_RETRIES` | `5` | Retry attempts for transient NetBox connection failures. |
| `PROXBOX_NETBOX_RETRY_DELAY` | `2.0` | Initial retry delay in seconds for NetBox retries. |
| `PROXBOX_NETBOX_MAX_CONCURRENT` | `1` | Maximum concurrent NetBox API requests. Keep low (1-2) to avoid exhausting NetBox's PostgreSQL connection pool. |
| `PROXBOX_VM_SYNC_MAX_CONCURRENCY` | `4` | Maximum number of concurrent Proxmox VM config fetches during VM and virtual-disk sync. |
| `PROXBOX_GUEST_AGENT_TIMEOUT` | `15` | Per-call timeout (seconds, range 1-600) for the QEMU guest-agent `network-get-interfaces` request. Interface-dense guests (many VRRP/alias interfaces) can be slow to enumerate; raise this if guest-agent interface fetches time out. Environment-only (no NetBox plugin setting); restart required after change. |
| `PROXBOX_CEPH_TASK_TIMEOUT` | `300` | Maximum total wait for a submitted Proxmox Ceph task (range 1-3600). Maps to `ProxboxPluginSettings.ceph_task_timeout`; one immutable value bounds every status call and sleep. |
| `PROXBOX_CEPH_TASK_POLL_INTERVAL` | `1` | Delay between Ceph task-status checks (range 0.1-60). Maps to `ProxboxPluginSettings.ceph_task_poll_interval` and is normalized to at most the task timeout. |
| `PROXBOX_CEPH_RUN_LEASE_SECONDS` | `360` | Renewable durable Ceph run lease (range 1-3600). Maps to `ProxboxPluginSettings.ceph_run_lease_seconds` and is persisted on each operation run so later settings changes cannot alter in-flight heartbeat or recovery behavior. Heartbeat cadence is independent of provider polling. |
| `PROXBOX_NETBOX_WRITE_CONCURRENCY` | `8` (VM sync, virtual disks) / `4` (snapshots) | Maximum number of concurrent NetBox write operations. Default varies by sync service. Task-history reconciliation uses bounded bulk requests instead of per-VM write dispatch. |
| `PROXBOX_PROXMOX_FETCH_CONCURRENCY` | `8` (most paths) / `4` (task-history) | Maximum number of concurrent Proxmox read operations. Default varies by sync service. |
| `PROXBOX_SESSION_ACQUIRE_CONCURRENCY` | `8` | Maximum concurrent Proxmox session opens for partial multi-endpoint acquisition. Maps to `ProxboxPluginSettings.session_acquire_concurrency` and is clamped to at least 1. |
| `PROXBOX_FETCH_MAX_CONCURRENCY` | `8` | Legacy fetch concurrency override used by some sync entrypoints. |
| `PROXBOX_RATE_LIMIT` | `300` | Maximum API requests per minute per IP address. |
| `PROXBOX_AUTH_LOCKOUT_THRESHOLD` | `5` | Failed attempts allowed per composite source/credential bucket. Valid range: 1-100; invalid values fail startup. |
| `PROXBOX_AUTH_LOCKOUT_SOURCE_THRESHOLD` | `50` | Failed attempts allowed across all presented credentials for one normalized source. Valid range: 1-100000. |
| `PROXBOX_AUTH_LOCKOUT_WINDOW_SECONDS` | `300` | Fixed failure/lockout window in seconds. Valid range: 1-86400; invalid values fail startup. |
| `PROXBOX_AUTH_LOCKOUT_MAX_BUCKETS` | `10000` | Maximum total durable failure rows, divided into independent credential/source partitions. Valid range: 2-1000000. Missing-key failures allocate only source rows. Admission always uses the normal per-source/global verification pool and does not depend on a free failure row. At saturation, the stalest safe expired row is evicted first; an unpersistable rejection fails closed and advances bounded aggregate accounting. |
| `PROXBOX_AUTH_LOCKOUT_MAX_IN_FLIGHT` | `32` | Separate per-bucket bcrypt verification concurrency. Valid range: 1-1024; exhaustion returns transient capacity pressure and never increments failures. |
| `PROXBOX_AUTH_LOCKOUT_MAX_GLOBAL_IN_FLIGHT` | `256` | Process-estate-wide bcrypt concurrency enforced atomically through shared reservations. Valid range: 1-4096; distinct source/key pairs cannot bypass it. |
| `PROXBOX_AUTH_LOCKOUT_VERIFICATION_MAX_SECONDS` | `180` | Absolute lifetime of an admitted bcrypt verifier. Valid range: 0.1-3600 seconds. Heartbeats cannot pass the persisted deadline; capacity is reclaimed and late results are discarded, though the underlying thread may consume CPU until bcrypt returns. |
| `PROXBOX_AUTH_MAX_ACTIVE_KEYS` | `32` | Maximum active API-key hashes one request may examine. Valid range: 1-1024. Authenticated create/reactivate calls cannot cross the cap. Startup warns on a legacy over-limit database and recovery authentication scans only the oldest bounded keys. |
| `PROXBOX_AUTH_LOCKOUT_HMAC_KEY` | unset | Optional explicit key for opaque lockout identities; minimum 32 bytes. When unset, proxbox-api atomically publishes a private sibling key file through a flushed/fsynced same-directory temporary file, `os.replace`, and parent-directory fsync. Keep the chosen source stable across credential-encryption-key rotation. |
| `PROXBOX_AUTH_LOCKOUT_HMAC_KEY_FILE` | `<database>.auth-lockout.key` | Optional path for the auto-created/read identity key. The file must have no group/other permissions and must share durable storage with the SQLite database. Once SQLite binds its non-secret fingerprint, startup pins the verified material in memory; missing/replaced material is fatal on the next startup and post-start file mutation cannot change live identities. Use offline `proxbox-auth-lockout rebind-key` recovery. |
| `PROXBOX_TRUSTED_PROXIES` | empty for raw/Granian/custom commands; `127.0.0.1/32` for bundled nginx topology | Comma-separated CIDRs/IPs for trusted reverse proxies. Invalid entries fail startup. Only requests from these peers may use `X-Forwarded-For`, and trust never bypasses authentication or lockout. The nginx image prepends its protected loopback hop only when launching bundled supervisor/nginx; custom commands retain the empty default. External reverse-proxy deployments must explicitly configure exact peer CIDRs and keep the application port private. Run Uvicorn/FastAPI CLI with `--no-proxy-headers`; shipped entrypoints already do so. |
| `PROXBOX_FEATURES` | (empty) | Comma-separated list of optional sidecar-only feature flags: `pbs`, `ceph`, `pdm`. When set, only the listed sidecar route groups are mounted and all core Proxmox/NetBox/sync routes are skipped. Leave unset (or empty) to mount all route groups. |
| `PROXBOX_ENSURE_NETBOX_OBJECTS` | `true` | When `false`, the NetBox bootstrap pass (custom fields, tags, etc.) is skipped at startup. Useful for read-only deployments or when NetBox is unavailable at boot. |
| `PROXBOX_ENABLE_CLOUD_IMAGE_EXECUTION` | unset | When set to `1`, `true`, or `yes`, remote SSH command execution is permitted inside the Cloud Image Build Pipeline (`routes/cloud/pipeline_scripts.py`). Off by default for security. Keep unset/false until a compatible netbox-packer release with endpoint-bound authorization is deployed and validated against the released proxbox-api contract; the local consumer-shaped fixture is producer-owned and does not clear that rollout hold. Enabling execution does not replace either endpoint write gate. |
| `PROXBOX_INTERFACE_BATCH_SIZE` | `5` | Number of VM interfaces synced per NetBox write batch. Reduce to lower write pressure. Mapped to `ProxboxPluginSettings.interface_batch_size`. |
| `PROXBOX_INTERFACE_BATCH_DELAY_MS` | `100` | Milliseconds to wait between interface write batches. Mapped to `ProxboxPluginSettings.interface_batch_delay_ms`. |
| `PROXBOX_BACKUP_BATCH_SIZE` | `5` | Backup sync batch size. Reduce to lower NetBox write pressure during backup sync. |
| `PROXBOX_BACKUP_BATCH_DELAY_MS` | `200` | Delay in milliseconds between backup batches; `0` disables the delay. |
| `PROXBOX_BULK_BATCH_SIZE` | `50` | Per-batch size for bulk VM-related sync requests (volumes, backups). |
| `PROXBOX_BULK_BATCH_DELAY_MS` | `500` | Delay in milliseconds between bulk batches; `0` disables the delay. |
| `PROXBOX_NETBOX_GET_CACHE_TTL` | `60` | TTL (seconds) for the in-memory NetBox GET response cache. Set `0` to disable caching. |
| `PROXBOX_NETBOX_GET_CACHE_MAX_ENTRIES` | `4096` | Maximum entries kept in the NetBox GET cache before LRU eviction kicks in. |
| `PROXBOX_NETBOX_GET_CACHE_MAX_BYTES` | `52428800` (50 MiB) | Maximum total bytes held in the NetBox GET cache before LRU eviction kicks in. |
| `PROXBOX_DEBUG_CACHE` | unset | When set to `1`, `true`, or `yes`, the NetBox GET cache emits per-hit/miss debug log lines. |
| `PROXBOX_NETBOX_OPENAPI_PERSIST` | `true` | Whether the resolved NetBox OpenAPI schema is cached on disk at `proxbox_api/generated/netbox/openapi.json`. Set to `0`/`false`/`no`/`off` to run schema resolution **fully in-memory** — the fetched document is kept in a process-local store instead of being written to (or read from) the filesystem (read-only filesystems, no-disk-write deployments). Maps to the `ProxboxPluginSettings.netbox_openapi_persist` plugin field; resolves env override > plugin setting > default. See [NetBox OpenAPI schema cache](#netbox-openapi-schema-cache) below. |
| `PROXBOX_NETBOX_SCHEMA_CONTRACT_TTL` | `3600` | Seconds that a resolved NetBox schema contract is reused before proxbox-api requests NetBox `/api/schema/` again. Set `0` to resolve the contract on every call. Environment variable only. |
| `hardware_discovery_sync_nic_macs` (plugin setting) | `false` | Plugin-only opt-in for native physical-NIC `dcim.MACAddress` and `primary_mac_address` reconciliation. Requires `hardware_discovery_enabled=true`; no environment override. A missing field from an older netbox-proxbox release is treated as `false`. |
| `PROXBOX_GENERATED_DIR` | `$XDG_DATA_HOME/proxbox/generated/proxmox` | Override output directory for the schema generator CLI (`proxbox-schema generate`). |
| `PROXBOX_RUNTIME_CODEGEN_ENABLED` | `false` | Development-only process opt-in. When false, the HTTP generation and route-refresh endpoints are absent, and route registration, schema discovery, and Pydantic rendering use bundled schemas only. Production must leave this disabled because provenance sidecars detect corruption but cannot authenticate files writable by the same operating-system user. |
| `PROXBOX_CORS_EXTRA_ORIGINS` | (empty) | Comma-separated extra CORS origins added to the runtime allowlist. |
| `PROXBOX_EXPOSE_INTERNAL_ERRORS` | unset | When set to `1`, `true`, or `yes`, HTTP 500 responses include internal exception details. |
| `PROXBOX_STRICT_STARTUP` | unset | When set to `1`, `true`, or `yes`, startup fails if generated Proxmox routes cannot be mounted. |
| `PROXBOX_SKIP_NETBOX_BOOTSTRAP` | unset | When set to `1`, `true`, or `yes`, skips creating the default NetBox client during app startup. |
| `PROXBOX_ENCRYPTION_KEY` | unset | Secret key for encrypting credentials and standalone browser-console relay state at rest. The browser relay fails closed when no key resolves, even if plaintext credential storage is enabled. See [Credential Encryption](#credential-encryption) below. |
| `PROXBOX_ENCRYPTION_KEY_FILE` | unset | Optional path to a local key file used only after the environment and plugin-setting sources are empty. Lets operators mount a process-level fallback secret; the default path is `<repo_root>/data/encryption.key`. |
| `PROXBOX_ALLOW_PLAINTEXT_CREDENTIALS` | unset | Explicitly permits credential writes when no encryption key is configured. Off by default: startup and non-credential operations remain available, but credential writes fail closed. Use only in isolated labs. |

### NetBox OpenAPI schema cache

To validate the payloads it builds, proxbox-api resolves a NetBox OpenAPI
contract at sync time (`proxbox_api/proxmox_to_netbox/netbox_schema.py`). The
resolution order is **live NetBox `/api/schema/` → on-disk cache → bundled
fallback contract**, and a successful live fetch is written to
`proxbox_api/generated/netbox/openapi.json` so that a later run can still
resolve the contract when NetBox does not answer.

The resolved contract is **reused inside the process**. A sync validates every
virtual machine against the contract, and NetBox's OpenAPI document is large
(about 16 MB on a production instance), so proxbox-api downloads it one time
and serves every later validation from memory:

- `PROXBOX_NETBOX_SCHEMA_CONTRACT_TTL` (default `3600` seconds) sets how long a
  resolved contract is reused. After it expires, the next validation fetches
  `/api/schema/` one time again. Set `0` to resolve the contract on every call.
- When NetBox does not answer, the contract comes from the cached document or
  from the bundled fallback contract. That result is reused for at most 60
  seconds, so a recovered NetBox is picked up quickly.
- Parallel sync workers wait for one download instead of each starting their
  own.
- Changing the configured NetBox endpoint discards the reused contract.
- The download and the validation run in worker threads, not on the event
  loop.
- After a NetBox upgrade, the new schema is picked up when the time to live
  expires or when proxbox-api restarts.

`PROXBOX_NETBOX_OPENAPI_PERSIST` (default `true`) controls that on-disk cache.
Setting it to a falsey value (`0`/`false`/`no`/`off`) makes schema resolution
run **fully in-memory**:

- The fetched schema is kept only in a process-local, in-memory store —
  `save`/`load` of the cache **never touch the filesystem**.
- The contract reuse described above still applies; only cross-restart
  persistence is lost (the schema is re-fetched after a restart).
- Use it for **read-only filesystems** or deployments that must not write any
  generated artifacts to disk.

This toggle is also editable from the **netbox-proxbox** plugin settings page
(the `netbox_openapi_persist` field). It resolves through the standard runtime
order — the `PROXBOX_NETBOX_OPENAPI_PERSIST` environment variable overrides the
plugin setting, which overrides the built-in default (`true`). Leaving it
enabled preserves the historical disk-cache behavior byte-for-byte.

### NetBox PostgreSQL Connection Pool

proxbox-api talks to NetBox over HTTP through the `netbox-sdk` async client.
Every proxbox-api worker holds at most `PROXBOX_NETBOX_MAX_CONCURRENT`
in-flight NetBox requests at a time.

#### Concurrency tunables

| Env var | Plugin key | Default | What it controls |
|---------|-----------|---------|-----------------|
| `PROXBOX_NETBOX_MAX_CONCURRENT` | `netbox_max_concurrent` | 1 | Maximum simultaneous NetBox HTTP requests per worker (GET + POST + PATCH combined). This is the primary knob for PostgreSQL connection usage. |
| `PROXBOX_NETBOX_WRITE_CONCURRENCY` | `netbox_write_concurrency` | 8 | Maximum simultaneous write-heavy per-VM sync operations per pass, bounded by a per-pass `asyncio.Semaphore`. |
| `PROXBOX_VM_SYNC_MAX_CONCURRENCY` | `vm_sync_max_concurrency` | 4 | Maximum concurrent Proxmox VM config fetches for the VM and virtual-disk stages (Proxmox-side, not NetBox-side). |
| `PROXBOX_NETBOX_MAX_RETRIES` | `netbox_max_retries` | 5 | Maximum retry attempts on transient NetBox errors. |
| `PROXBOX_NETBOX_RETRY_DELAY` | `netbox_retry_delay` | 2.0 s | Base delay between retries (exponential backoff). |
| `PROXBOX_NETBOX_GET_CACHE_TTL` | `netbox_get_cache_ttl` | 60 s | GET response cache TTL. Raising this reduces NetBox requests on read-heavy paths. Set `0` to disable. |

#### Peak connection formula

```
peak_connections ≈ PROXBOX_NETBOX_MAX_CONCURRENT × uvicorn_workers
                 + concurrent_sync_requests
```

Example: 4 uvicorn workers × `PROXBOX_NETBOX_MAX_CONCURRENT=1` = 4 concurrent
NetBox connections under a full-update. Keep the product well below NetBox's
`DATABASE['CONN_MAX_AGE']` / PostgreSQL `max_connections` ceiling to leave
headroom for the NetBox UI and other clients.

**Sizing guidance by cluster size:**

| Proxmox cluster size | Workers | `PROXBOX_NETBOX_MAX_CONCURRENT` | Notes |
|---|---|---|---|
| Small (< 100 VMs) | 1–2 | 1 (default) | Default settings work well |
| Medium (100–500 VMs) | 4 | 1–2 | Raise to 2 only with PgBouncer |
| Large (500+ VMs) | 4 | 1 (default) | Increase cache TTL instead; NetBox write concurrency is the bottleneck |

#### Handling `netbox_overwhelmed` errors

When NetBox's PostgreSQL connection pool is saturated, proxbox-api returns
`netbox_overwhelmed` errors. The retry logic applies exponential backoff (up to
30 seconds). To mitigate recurring errors:

1. **Reduce write concurrency** — Lower `PROXBOX_NETBOX_WRITE_CONCURRENCY` (e.g., `4`) so fewer VM operations hit NetBox simultaneously during a sync pass.
2. **Reduce max concurrent** — Keep `PROXBOX_NETBOX_MAX_CONCURRENT=1` (default) to serialize GET/POST/PATCH requests per worker.
3. **Extend cache TTL** — Use `PROXBOX_NETBOX_GET_CACHE_TTL=300`; a cache hit costs zero PostgreSQL connections.
4. **Add PgBouncer** — For installations with many concurrent clients, place PgBouncer in **transaction** pooling mode in front of PostgreSQL; set Django's `CONN_MAX_AGE=0` when PgBouncer transaction mode is active.

#### PgBouncer configuration

PgBouncer in **transaction** pooling mode is the recommended approach for
high-throughput environments:

```ini
; pgbouncer.ini
[databases]
netbox = host=127.0.0.1 port=5432 dbname=netbox pool_size=20 max_db_connections=30

[pgbouncer]
pool_mode = transaction
max_client_conn = 200
default_pool_size = 20
```

Corresponding NetBox `configuration.py`:

```python
DATABASE = {
    "HOST": "127.0.0.1",
    "PORT": "6432",   # PgBouncer port
    "NAME": "netbox",
    "USER": "netbox",
    "PASSWORD": "...",
    "CONN_MAX_AGE": 0,  # required with PgBouncer transaction mode
}
```

With PgBouncer fronting PostgreSQL you can safely raise
`PROXBOX_NETBOX_MAX_CONCURRENT` to 2–4 without exhausting the raw PostgreSQL
`max_connections`, because PgBouncer multiplexes many client connections onto a
smaller server-side pool.

## CORS Behavior

- Origins are populated from NetBox endpoint records plus default development origins.
- Methods are currently allowed for all (`allow_methods=["*"]`).

## Credential Encryption

proxbox-api stores NetBox API tokens and Proxmox passwords/token values in a local SQLite database. When an encryption key is configured, these fields are encrypted at rest using **Fernet** (AES-128-CBC with HMAC-SHA256).

The same key encrypts the complete private payload for
`POST /proxmox/console/browser-sessions`: upstream URL, ticket, authentication,
TLS policy, exact Origin binding, and guest selector. Only a SHA-256 digest of
the random one-use token and its timestamps remain outside the ciphertext.
Unlike legacy credential fields, browser-console relay state has no plaintext
compatibility mode and creation returns 503 until encryption is configured.
The public WebSocket path never contains this bearer token; the browser offers
it as exactly one `proxbox-token.<stream_token>` protocol alongside `binary`.
The upstream connection ignores ambient proxies and refuses redirects before a
second connection can replay the encrypted authorization or cookie value.
The service proves the configured Fernet key can encrypt and decrypt before it
requests the short-lived upstream Proxmox ticket.

### Key resolution order

proxbox-api resolves the encryption key using the following priority chain:

1. **`PROXBOX_ENCRYPTION_KEY` environment variable** — highest priority, takes effect immediately on startup.
2. **`ProxboxPluginSettings.encryption_key`** — retrieved through the private runtime authority bound to the default NetBox service client. Each plugin-root acquisition requires a new authorized runtime response. Ordinary metadata cannot select this source.
3. **Local key file** — `PROXBOX_ENCRYPTION_KEY_FILE`, or the default `<repo_root>/data/encryption.key`. Initial source selection may use this independently configured operator key when the plugin source is unavailable. It is not a fallback after a selected plugin source is revoked.
4. **None** — no source configured. Non-credential operations remain available, but credential writes are refused unless `PROXBOX_ALLOW_PLAINTEXT_CREDENTIALS` explicitly opts into lab-only plaintext storage. A `CRITICAL` warning is logged. A refused plugin authority is an error, not this state.

### Runtime settings authorization

The plugin runtime settings endpoint requires an active authenticated
superuser or the explicit per-user `can_access_sensitive_data=True` grant.
The grant defaults to `False`, and only active authenticated superusers can
grant or revoke it. Existing model view/change permissions and staff status
do not provide sensitive access.

Use an operator-provisioned, explicitly flagged non-superuser service account
when the backend must retrieve the plugin encryption key. Preserve its required
object permissions, including view access to the plugin settings row. Do not
create tokens through a browser export workflow or
substitute another user's token to obtain sensitive access. The grant does not
provide credential-provider reveal permission or infrastructure write authority.

The settings client requests `/api/plugins/proxbox/settings/runtime/` first.
Only HTTP 404 permits compatibility with `/api/plugins/proxbox/settings/`.
That metadata response never supplies an encryption key, even if an older
serializer includes one. HTTP 401, 403, transport failures, and other runtime
errors return no payload and do not trigger metadata fallback. Both requests
share one deadline for timeout allocation. Facade construction consumes that
allocation, and fallback receives only the remaining time. This does not bound
blocking wall-clock duration: synchronous DNS, construction, and response reads
can take longer. All ordinary settings results, caches, and
thread-local overrides remove the root key, including successful runtime results.

Ordinary runtime-policy reads also require the plugin model permission
`view_proxboxpluginsettings`. The client distinguishes HTTP 401/403 from
transient transport failures. If authorization is denied after a successful
read, the last known policy remains authoritative. If authorization is denied
before any successful read, SSRF-sensitive callers receive strict defaults
(`allow_private_ips=false` with no implicit allowed ranges), and `/health`
returns HTTP 503 with a secret-free instruction to grant
`view_proxboxpluginsettings`. A bounded waiter with no last known policy also
uses the strict SSRF fallback. While this cold-start denial keeps readiness at
HTTP 503, each readiness probe asks the existing process-wide single-flight for
a refresh. The ten-second failure cache rate-limits those attempts and the
readiness-specific request budget is one second. Granting the permission can
therefore restore readiness through probes alone, without application traffic
or a restart. Settings requests never follow redirects with
the NetBox token and reject response bodies larger than 4 MiB.

The private key authority uses immutable connection inputs from the default
NetBox service facade. It does not construct a new decrypting session to obtain
the root. Every plugin-backed encryption, decryption, Fernet acquisition, and
root-derived signing operation requires a fresh HTTP 200 runtime response with
a nonempty key. This response proves both the current sensitive-data grant and
view access to the exact settings row. There is no positive authorization cache
or batch coalescing. Each acquisition uses a two-second socket timeout and a
separate two-second result-acceptance window. An already-expired read does not
start, and a response completed after that window is rejected. These checks do
not interrupt synchronous DNS or an in-progress read. Blocking duration can
exceed two seconds. Cancelling an async caller does not terminate its worker.
Redirects, compressed responses, oversized bodies, malformed keys, and transport
failures are refused with a fixed error. Async consumers must move synchronous
authority work outside the event loop while retaining database-session ownership.

Client invalidation, changed connection inputs, and final lifespan-owner release
retire the bound generation and clear the associated derived key and Fernet
references. A delayed result cannot restore retired material. The selected
plugin source remains blocked until an explicit encryption-cache reset and
default-client reselection; it cannot silently switch to another NetBox endpoint,
an environment/local key, plaintext storage, or the development signing seed.
An endpoint update that changes no connection or credential field, such as the
netbox-proxbox plugin's endpoint push before every sync, is a no-op: it does not
re-encrypt, commit, or invalidate anything, so it cannot retire the selected
plugin source.
Independent operator-selected environment and local keys keep their own cache.

For cold startup, a NetBox service token encrypted under an unavailable plugin
root cannot authenticate the request needed to retrieve that same root. The
backend refuses this circular bootstrap before client construction. Provision an
independently available operator key through the deployment secret mechanism.
Do not use a stale root or another user's token as a bootstrap exception.

WARNING: The encryption key is an administrative credential. Protect it with
the deployment secret mechanism. Fresh checks prevent a new plugin-root
acquisition after revocation. They do not recall bytes already returned, erase
all Python memory copies, or cancel a cryptographic operation already admitted.
This source policy does not establish caller authorization for every backend
route. Revocation does not authorize deployment, key rotation, or a historical
data purge.

### Setting the key

Generate a secure key:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Then set it via environment variable:

```bash
export PROXBOX_ENCRYPTION_KEY="<paste key here>"
```

Or set it in the NetBox plugin settings page under **Encryption** → **Encryption key**.

### Encryption status attestation

`GET /admin/encryption/status` returns `configured` and `source` together with the key-rotation attestation consumed by netbox-proxbox. `attestation_version` is `1`. `active_key_source` truthfully identifies the source that supplied the active key (`env`, `plugin`, or `local`), or is `null` when no key is configured. Plugin key rotation accepts only the independent `env` and `local` sources; it rejects `plugin` and `null`. `encrypted_credentials_verified` is `true` only when every stored `enc:` credential decrypts with the active key. An empty encrypted-credential set is considered verified. The field is `false` when any ciphertext cannot be decrypted or ciphertext exists without an active key. The plugin additionally requires this field to be the boolean literal `true`. The response never contains key material or credential values.

### Backwards compatibility

If credentials were stored in plaintext before encryption was enabled, they continue to work — `decrypt_value` returns them unchanged when no `enc:` prefix is found. They are re-encrypted the next time the endpoint is saved.

If the encryption key changes after credentials were already encrypted, proxbox-api logs a warning and returns the raw ciphertext (unusable as a credential). Re-save each endpoint with the correct credentials after rotating the key.

## OpenTelemetry

All Python applications in this repository use `fastapi[standard]==0.168.3`, including the backend, Firecracker host agent, and standalone Proxmox mock. FastAPI records native HTTP traces, request metrics, validation/error logs, and WebSocket traces and logs. No collector endpoint is configured by this public project. Native automatic export is disabled by default. It requires explicit native opt-in and an operator-selected OTLP HTTP/protobuf endpoint before startup:

The backend supports `opentelemetry-api>=1.45.0,<1.46` and `opentelemetry-sdk>=1.45.0,<1.46`, the range accepted by its pinned `proxmox-sdk` release. The standalone mock supports `opentelemetry-api>=1.44.0` and `opentelemetry-sdk>=1.44.0`. They prefer the public logging namespaces of current releases and retain guarded compatibility with the legacy namespaces of older supported releases. The project does not import OpenTelemetry `_internal` modules. CI verifies the backend's declared 1.45.0 floor and the newest dependency versions allowed by package metadata. These wheel tests run independently of the lock file.

```sh
export FASTAPI_OTEL_AUTO_CONFIGURE=true
export OTEL_SERVICE_NAME=proxbox-api
export OTEL_EXPORTER_OTLP_ENDPOINT=https://collector.example.com
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
```

These are operator-provided examples, not application defaults. Endpoint configuration alone does not enable native automatic export. Alternatively, pass `telemetry={"auto_configure": True}` to the factory; an explicit false overrides `FASTAPI_OTEL_AUTO_CONFIGURE=true`. Existing caller-configured providers continue to support instrumentation without native auto-configuration. Select a distinct `OTEL_SERVICE_NAME` for separately deployed host-agent and mock processes. The base endpoint receives `/v1/traces`, `/v1/metrics`, and `/v1/logs`; standard signal-specific endpoint variables override the corresponding URL. `OTEL_TRACES_EXPORTER=none`, `OTEL_METRICS_EXPORTER=none`, and `OTEL_LOGS_EXPORTER=none` disable individual exports. Leaving endpoint variables unset performs no remote export. Protect any `OTEL_EXPORTER_OTLP_HEADERS` credentials with the deployment secret mechanism.

`OTEL_SDK_DISABLED=true` suppresses native automatic configuration and all four native controls (`auto_configure`, `tracing`, `metrics`, and `logs`) on an internal copy before application construction. The caller's mapping is unchanged. An explicitly selected or preexisting global SDK tracer, meter, or logger provider keeps its identity and caller ownership. The application does not emit request telemetry through those providers while the SDK is disabled. Privacy processors are still registered once on selected SDK tracer and logger providers so that later caller emissions use the application's scope-limited privacy policy. This registration does not enable native signals or create an implicit provider.

Each application factory accepts the optional keyword-only `telemetry` configuration dictionary. If another library already owns environment export, pass `telemetry={"auto_configure": False}` to avoid duplicate export; native request instrumentation continues using the configured providers. Pass explicit `tracer_provider`, `meter_provider`, and `logger_provider` entries when needed. The caller owns explicit provider shutdown; FastAPI flushes its own export components at lifespan exit. Do not add `FastAPIInstrumentor` or ASGI instrumentation around these applications. Global providers are process-shared, so mounted applications do not have guaranteed independent telemetry configuration.

Before FastAPI adds native exporters, the project registers SDK privacy processors. Spans retain route templates, method and status, but replace concrete paths and query strings with `REDACTED`. Native logs retain exception type, event and correlation while removing arbitrary exception messages and stack traces. Native exporters do not capture request bodies or headers. Existing providers are preserved. Span redaction runs when a FastAPI-scoped span starts, so an exporter processor that was installed earlier still receives the redacted finished span. Log processors run in registration order: install a caller-owned log exporter after application construction, or register `ExceptionPrivacyProcessor` before an earlier exporter. Records already observed by an earlier log exporter cannot be sanitized retroactively. Custom providers without the SDK processor interface also require caller-managed redaction. This protection does not change the existing operational logger or configure third-party instrumentation.

See [FastAPI OpenTelemetry](https://fastapi.tiangolo.com/advanced/opentelemetry/) for native signal and provider settings.
