# proxbox-api 0.0.33.post2

## Summary

This post-release restores individual cluster synchronization when proxbox-api runs as a standalone
service, which is the documented Docker and Compose deployment. It adds no backend database
migration and no dependency change. The paired release is `netbox-proxbox 0.0.33.post2`. Deploy
this backend first.

## Release identity and compatibility

| Component | Release or contract |
| --- | --- |
| proxbox-api | `0.0.33.post2` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post1` (unchanged) |
| NetBox SDK | `netbox-sdk 0.0.13` (unchanged) |
| Python | 3.12 and 3.13 |
| Backend database migration | None |
| Companion plugin | `netbox-proxbox 0.0.33.post2` |

## Individual cluster synchronization in standalone deployments

`GET /sync/individual/cluster` failed on every request in standalone deployments. The plugin's
single-cluster **Sync** action reported HTTP 400 with the message
`Could not import PLUGINS CONFIG from configuration.py`, and the route handler never ran. The route
declared a dependency that imported the NetBox Django settings module and the `netbox_proxbox`
plugin package in the backend process. Those modules exist only inside a NetBox process. The full
update was not affected.

The route no longer uses that dependency. The settings snapshot that it supplied was never read by
the cluster reconciler. NetBox and Proxmox access, endpoint selection, and credential resolution
are unchanged.

- The route no longer advertises the unused `plugin_name` and `list_all` query parameters.
  `netbox-proxbox` never sent them.
- Regression tests resolve the route through FastAPI's dependency solver with the NetBox runtime
  modules made unimportable. A guard fails if any mounted route depends on the local-only plugin
  configuration handlers.
- The Docker end-to-end workflow has a new standalone qualification. It runs the backend
  container, a disposable NetBox with `netbox-proxbox`, and the HTTP Proxmox mock. It requires a
  dry run, a first sync that creates the cluster, and an idempotent repeat sync.
