# proxbox-api 0.0.33.post3

## Summary

This post-release aligns the backend with the request and response contract of the NetBox plugin.
A field-by-field comparison of the two projects found points where one side sent or stored a value
that the other side did not read. It adds no backend database migration and no dependency change.
The paired release is `netbox-proxbox 0.0.33.post4`. Deploy this backend first.

## Release identity and compatibility

| Component | Release or contract |
| --- | --- |
| proxbox-api | `0.0.33.post3` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post1` (unchanged) |
| NetBox SDK | `netbox-sdk 0.0.13` (unchanged) |
| Python | 3.12 and 3.13 |
| Backend database migration | None |
| Companion plugin | `netbox-proxbox 0.0.33.post4` |

## Storage retention fields

Storage synchronization read the plugin fields `prune_backups` and `max_protected_backups` through
hyphenated aliases that the plugin REST API does not emit. Both values were always read as empty,
so each synchronization wrote them again. The backend now reads the names that the plugin emits.
The state model also declared a `backups` relation that the plugin does not expose. That relation
is removed.

## NetBox branch scope on every synchronization route

When a NetBox branch is active, the plugin sends `netbox_branch_schema_id` on every synchronization
request. Only some routes activated the branch. On the other routes the writes went to the main
schema. One request-scoped dependency now activates the branch for the complete response cycle,
including writes made while a server-sent event response streams. Every synchronization route and
every individual synchronization route uses it. A request without the parameter is unchanged.

## Strict parent-scoped lookups

Individual storage synchronization, individual snapshot synchronization, and the SDN route-map and
prefix-list synchronization now look up existing plugin records with a strict, parent-scoped
filter. A record of another endpoint or cluster with the same name is not selected and is not
rewritten.

## Intent apply payload fields

`POST /intent/apply` ignored `memory`, `description`, `swap`, and the LXC `name` key from the
plugin, so an intent update reported `skipped` and changed nothing. The payload models now accept
`memory` as an alias of `memory_mib` and, for LXC, `name` as an alias of `hostname`. `description`
is applied on create and update, LXC `swap` on create and update, and LXC `rootfs` and QEMU `iso`
on create. A provided `disk_gb` or an unknown key is named in the result message as
`Not applied (unsupported fields): …`. See
[Apply payload fields](../api/service-routes.md#apply-payload-fields).

## Upgrade

1. Deploy `proxbox-api 0.0.33.post3`.
2. Upgrade the plugin to `netbox-proxbox 0.0.33.post4`.

No configuration change is necessary.
