# proxbox-api 0.0.34

## Summary

This release expands the typed Proxmox service contract for disk, node network, and nested-node operations. It also fixes compatibility with current OpenTelemetry releases and the published NetBox plugin contract.

The compatible published plugin is `netbox-proxbox 0.0.33.post7`. The plugin release that follows this backend release moves the reciprocal pairing declaration to proxbox-api `0.0.34`.

## Release identity and compatibility

| Component | Release or contract |
| --- | --- |
| proxbox-api | `0.0.34` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post3` |
| NetBox SDK | `netbox-sdk 0.0.13` |
| Python | `>=3.13,<3.14` |
| Backend database change | 2 service-created operation tables; no manual migration |
| Compatible published plugin | `netbox-proxbox 0.0.33.post7` |

Python 3.12 is no longer supported. Installations that use Python 3.12 must move to Python 3.13 before they upgrade.

## QEMU disk and node network operations

New typed routes list QEMU disks and submit bounded disk moves. New node network routes return normalized interfaces and their pending state. They also stage and apply guarded VLAN-aware bridge changes and revert pending changes.

An apply request uses an already staged matching change without a duplicate update. The service refuses an unrelated pending change by default. Proxmox endpoints that contain only a domain name now resolve correctly.

## Nested Proxmox node lifecycle

New typed routes clone a template without Cloud-Init and edit QEMU CPU and network hardware. Guest-agent routes read and write guest identity. Package routes list versions, start upgrades, and report durable operation status.

Cluster routes report status, create a cluster, join a peer, report operation status, and acknowledge failed operations. The service requires exact VMID, cluster name, and operation identifier confirmations. All writes still require the cloud provision gate and a Proxmox endpoint with writes allowed.

Cluster join requires a stored password credential on the peer endpoint. An API token alone is refused. Peer credentials, cluster fingerprints, and rendered guest files are never stored, logged, or returned.

## Operation storage and rollback

The service creates `nested_node_operation` and `nested_node_operation_lease` at startup. No manual migration is necessary. The tables store durable status and enforce one active operation for each guest or endpoint.

An earlier release leaves these tables in place and unused. Before a rollback, use the operation status routes and let all `running` operations finish. An earlier release cannot observe or acknowledge these operations.

## Published plugin contract alignment

Individual backup synchronization now normalizes backup subtypes. Replication synchronization validates job types before a plugin write. SDN fabric synchronization reads the connected plugin's advertised `fabric_type` choices with an `OPTIONS` probe before it skips an unsupported protocol.

A request for a NetBox-sourced Proxmox session now fails with HTTP 422. The plugin keeps passwords and token values write-only and has no credential-reveal route.

`GET /admin/encryption/status` now returns `attestation_version`, `active_key_source`, and `encrypted_credentials_verified`. These fields support plugin key rotation without exposing key material or credential values.

The checked contract uses the published netbox-proxbox `0.0.33.post7` OpenAPI. It verifies plugin paths, methods, query filters, and the request body keys for backups, SDN fabrics, SDN bindings, and replication jobs.

## Reliability and dependency updates

Firewall IP set entry routes encode a CIDR as one Proxmox path segment and reject unsafe keys. The SDN collector and plugin synchronization paths are split into smaller functions without a behavior change.

Fresh unlocked installations now work with current OpenTelemetry releases. Telemetry uses public logging namespaces where they exist and guarded compatibility fallbacks for supported earlier releases. The declared OpenTelemetry floor is 1.44.0, and CI tests both that floor and the highest unlocked resolution on CPython 3.13.14.

The release pins `proxmox-sdk 0.0.16.post3`. It does not release or change proxmox-sdk.

## Upgrade

1. Move every Python 3.12 installation to Python 3.13.
2. Deploy `proxbox-api 0.0.34`.
3. Restart the service and confirm that the operation tables are present.
4. Keep `netbox-proxbox 0.0.33.post7` until its following pairing release is available.

No manual database migration is necessary.
