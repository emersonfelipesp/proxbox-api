# proxbox-api 0.0.33.post1

## Summary

This post-release adds a typed, audited route that downloads an ISO image into Proxmox storage from
a URL, the equivalent of the Proxmox "Download from URL" action. It also keeps node-interface
synchronization running when one node of a Proxmox cluster is offline.

The release adds no backend database migration. The paired release is `netbox-proxbox 0.0.33.post1`,
which carries the `storage_download_allowed_hosts` plugin setting this route reads. Deploy this
backend first.

## Release identity and compatibility

| Component | Release or contract |
| --- | --- |
| proxbox-api | `0.0.33.post1` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post1` (unchanged) |
| NetBox SDK | `netbox-sdk 0.0.13` (unchanged) |
| Python | 3.12 and 3.13 |
| Backend database migration | None |
| Companion plugin | `netbox-proxbox 0.0.33.post1` |

## Typed Proxmox ISO download route

`POST /cloud/storage/download-url` starts a certificate-verified Proxmox ISO download on one
persisted Proxmox endpoint and returns the Proxmox task UPID, node, storage, filename, and
resulting volume ID. The runtime-generated Proxmox proxy stays read-only: its `download-url` POST
rejected every request, so this typed route is the supported way to start a download.

- The request is validated strictly: an absolute HTTPS URL without userinfo and without a port
  other than 443, an `.iso` filename without path separators or `..`, a lowercase hexadecimal
  checksum whose length matches `sha256` or `sha512`, and no extra fields.
- The endpoint write gate applies.
- The URL hostname must appear exactly in the `storage_download_allowed_hosts` setting of
  `netbox-proxbox`. An empty list disables downloads. Plugin settings are cached for up to five
  minutes, so a removal from the list can take that long to apply here.
- The configured SSRF ranges apply, and Proxmox always verifies the source certificate.
- Errors use stable reason codes (`download_host_not_allowed`, `download_allowlist_unavailable`,
  `download_url_rejected`, `proxmox_session_unavailable`, `proxmox_download_failed`,
  `proxmox_invalid_response`) with bounded detail and redacted URL query strings. The audit log
  records only the URL host.

The allowlist reduces, but does not remove, the time-of-check to time-of-use window between URL
validation and the later fetch by the Proxmox host. Add only trusted vendor hosts without open
redirects.

## Offline cluster nodes in node-interface synchronization

When one member of a Proxmox cluster was offline, Proxmox answered its node-network request with
HTTP 595, and the network-interfaces stage of a full update failed for every node in the cluster.
Node-interface synchronization now skips nodes that the cluster status reports as offline and
records a structured `node_offline` stage warning, so the remaining nodes, VM interfaces, and guest
IP addresses still synchronize. Contributed by the community.
