# Unreleased

## Individual cluster synchronization in standalone deployments

`GET /sync/individual/cluster` now works when proxbox-api runs in its own
container or as a separate service, which is the documented Docker and Compose
setup. The route previously declared a dependency that imported the NetBox
Django settings module and the `netbox_proxbox` plugin package in-process.
Neither module exists in a standalone backend. Every single-cluster **Sync**
from the plugin therefore failed with HTTP 400 and the message
`Could not import PLUGINS CONFIG from configuration.py` before the handler ran.
The full update was not affected.

The route no longer uses that dependency. The settings snapshot it supplied was
never read by the cluster reconciler. NetBox and Proxmox access, endpoint
selection, and credential resolution are unchanged. The route also stops
advertising the unused `plugin_name` and `list_all` query parameters, which
`netbox-proxbox` never sent. A regression test resolves the route through
FastAPI with the NetBox runtime modules made unimportable, and a guard checks
that no mounted route depends on the local-only plugin configuration handlers.
