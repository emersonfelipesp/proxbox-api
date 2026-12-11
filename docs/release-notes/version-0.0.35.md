# proxbox-api 0.0.35

## Summary

This release adds strictly validated LXC provisioning options, preserves LXC
address prefixes during runtime synchronization, and prevents synchronization
from rewriting existing NetBox VLAN records by default. It also aligns the E2E
matrix with the Python 3.13 support floor.

The compatible published plugin is `netbox-proxbox 0.0.34.post1`. The plugin
release that follows this backend release moves the reciprocal pairing
declaration to proxbox-api `0.0.35`.

## Release identity and compatibility

| Component | Release or contract |
| --- | --- |
| proxbox-api | `0.0.35` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post3` |
| NetBox SDK | `netbox-sdk 0.0.13` |
| Python | `>=3.13,<3.14` |
| Backend database change | None |
| Compatible published plugin | `netbox-proxbox 0.0.34.post1` |

Python 3.12 remains unsupported. Installations that use Python 3.12 must move
to Python 3.13 before they upgrade.

## Configurable LXC provisioning

`POST /cloud/lxc/provision` now accepts explicit network, DNS, SSH public-key,
`unprivileged`, and `onboot` configuration for administrator-managed
containers. Network configuration validates the bridge, IP address, optional
gateway, optional VLAN tag, and firewall flag. DNS servers, the search domain,
and SSH public keys are bounded and validated before any upstream write.

Proxmox VE 9.1 and later OCI runtime environment entries can be supplied with
the new `env` field. Do not put secrets in this field. Proxmox stores these
values as plain text in the container configuration.

Managed cloud networking remains authoritative. A request that uses managed
networking cannot also supply an explicit network, nameserver, or search
domain, and the service rejects that conflict before allocating a NetBox IP.
Provisioning errors and logs redact passwords, SSH keys, and OCI environment
`KEY=value` pairs and values of four or more characters.

## Safe VLAN reconciliation

Interface synchronization no longer rewrites an existing NetBox VLAN merely
because the same VID appears in Proxmox. By default, synchronization links the
interface to the existing VLAN without changing its name, status, or tags. A
missing VLAN is still created as `VLAN <vid>`.

The new `overwrite_vlan` synchronization flag defaults to `false`. Set it to
`true` only when proxbox-api should manage the name, status, and tags of
existing VLANs. The flag is applied consistently to node networking, legacy
node-interface synchronization, VM interfaces, bulk VM VLAN reconciliation,
and the individual interface route. Older plugins that do not send the flag
receive the safe create-only behavior.

The shared VLAN resolver replaces duplicate VM-interface logic. The
`sync_vm_interfaces` cyclomatic complexity fell from 37 to 17 without changing
the interface-selection contract.

## LXC runtime address preservation

Proxmox can return LXC IPv4 and IPv6 prefix lengths as decimal strings.
Synchronization now normalizes those values at the shared guest-interface
boundary before address aggregation, key generation, and stale-address
cleanup. Existing subnet-qualified NetBox addresses therefore remain matched
and are not deleted as stale records. Integer prefixes, QEMU guest-agent
responses, and legacy Proxmox 8 `inet` and `inet6` CIDR payloads remain
compatible.

## Published plugin contract and CI matrix

The checked reverse contract uses the real NetBox OpenAPI from the immutable
published netbox-proxbox `0.0.34.post1` appliance. It verifies every plugin
path, method, query filter, and writable request-body key used by proxbox-api.
The forward contract checks every CLI route and plugin backend path from the
published plugin source. The release retains all 331 published backend HTTP
operations. It removes no schema and adds only optional LXC and VLAN contract
fields.

The Docker E2E matrix now covers the official NetBox `v4.6.0` through
`v4.6.6` images. NetBox 4.5 images were removed because they run Python 3.12
and cannot install the Python 3.13-only published plugin. This changes CI
coverage selection only; it does not broaden or lower the runtime Python
support policy.

The mounted operation set is unchanged. Its regenerated inventory updates only
source-provenance digests for the reviewed synchronization and provisioning
changes.

## Upgrade and rollback

1. Move every Python 3.12 installation to Python 3.13.
2. Deploy `proxbox-api 0.0.35` and restart the service.
3. Confirm `/health` and the existing synchronization workflows.
4. Keep `netbox-proxbox 0.0.34.post1` until its following reciprocal pairing
   release is available.
5. Leave `overwrite_vlan=false` unless proxbox-api is intentionally the
   authority for existing VLAN names, statuses, and tags.

No database migration is required. Before rolling back to `0.0.34`, stop
interface synchronization or otherwise protect operator-managed VLAN records:
that earlier version restores the old behavior that can rewrite existing VLAN
names, statuses, and tags. Stop sending the new LXC provisioning fields before
the rollback because `0.0.34` does not accept them.
