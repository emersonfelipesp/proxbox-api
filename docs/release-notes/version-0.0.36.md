# proxbox-api 0.0.36

## Summary

This release fixes LXC provisioning when Proxmox completes a create or start
task with warnings. It also applies the Proxmox UI-compatible nesting default
to unprivileged containers.

The compatible published plugin is `netbox-proxbox 0.0.34.post1`. The plugin
release that follows this backend release moves the reciprocal pairing
declaration to proxbox-api `0.0.36`.

## Release identity and compatibility

| Component | Release or contract |
| --- | --- |
| proxbox-api | `0.0.36` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post3` |
| NetBox SDK | `netbox-sdk 0.0.13` |
| Python | `>=3.13,<3.14` |
| Backend database change | None |
| Compatible published plugin | `netbox-proxbox 0.0.34.post1` |

Python 3.12 remains unsupported. Installations that use Python 3.12 must move
to Python 3.13 before they upgrade.

## Successful LXC warning completion

Proxmox can complete an LXC task with `exitstatus=WARNINGS: <n>`. This status
means that the task succeeded with one or more warnings. Earlier proxbox-api
versions treated that status as a failure. A container could be created, but
the provision route returned HTTP 502 before it submitted or verified the
start task.

The LXC create and start waits now use one task-success rule. They accept
`OK`, an absent exit status, and an exact `WARNINGS: <n>` status. A warning
completion is written to the warning log with only the operation, node, and
status. Request bodies, passwords, SSH keys, environment values, credentials,
and session data are not logged. Other terminal status strings remain errors.

The provision workflow now waits for the returned start UPID. When the
container is created but its start task fails or times out, the route logs the
condition and returns the created container with its start task ID. It does not
release the managed IP lease, because the container exists and still holds
that address. Check the container state in Proxmox before you retry.

## Nesting default for unprivileged containers

`POST /cloud/lxc/provision` adds an optional `nesting` boolean. The route sends
`features=nesting=1` only when `unprivileged` is `true` and `nesting` is not
`false`. An omitted field therefore enables nesting for unprivileged
containers. This matches the Proxmox UI default and supports systemd 256 or
later in Debian 13 unprivileged containers.

Set `nesting` to `false` to omit the feature explicitly. A request that sets
`nesting` to `true` without `unprivileged=true` is rejected with HTTP 422,
because nesting on a privileged container weakens host isolation. Privileged
requests that omit the field remain unchanged. The field is additive and does
not require a database migration.

## Validation and security

Unit tests cover warning completion and real failures for both create and
start. They also cover each nesting state and the start-UPID wait. The existing
secret-redaction, managed-network lease-release, plugin-contract, and complete
core regression suites remain release gates.

The release retains all published backend operations. It removes no request or
response field. The compatible plugin contract remains
`netbox-proxbox 0.0.34.post1`.

## Upgrade and rollback

1. Deploy `proxbox-api 0.0.36` and restart the service.
2. Confirm that `/health` reports version `0.0.36`.
3. Keep `netbox-proxbox 0.0.34.post1` until its following reciprocal pairing
   release is available.
4. Send `nesting=false` only when the container workload must not use nesting.

No database migration is required. A rollback to `0.0.35` removes the new
field and restores the earlier warning-status behavior. Stop sending `nesting`
before that rollback. Review any failed LXC request manually because an earlier
version can leave a container that Proxmox created before proxbox-api returned
an error.
