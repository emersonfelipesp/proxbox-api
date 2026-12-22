# Unreleased

## NetBox under a URL sub-path

The NetBox endpoint has a new optional `base_path` field for a NetBox that is
served under a URL sub-path (its `BASE_PATH` setting), for example
`https://example.com/netbox/`. The default is empty, so existing installations
need no change.

Pagination links and cluster identity URLs are compared with the exact
`<base_path>/api/...` path. Update and delete requests no longer add the prefix
twice.
