# proxbox-api 0.0.37

## Breaking requirements

Upgrade to NetBox 4.7.0 or later and Python 3.14 before installing this release. The backend requires Python 3.14.x. Check that your netbox-proxbox installation supports NetBox 4.7 and provides at least the 0.0.34.post3 API contract. The backend pins proxmox-sdk 0.0.17, netbox-sdk 0.0.15, FastAPI 0.168.3 and SQLModel 0.0.51. No database migration is required by this backend release.

## Cluster metrics

Set `PROXBOX_OTEL_METRICS_HOST` on the backend to the DNS name of your HTTPS collector. An authorized operator can call `PUT /proxmox/metrics/otel/servers/proxbox-otel?endpoint_id=15` with `X-Proxbox-Actor` and a JSON body containing `expected_cluster`, `expected_address` and `confirm: true`. Replace the example endpoint ID with the intended endpoint. Check write access, the endpoint address, cluster identity and quorum first. The operation creates the fixed server with certificate verification on port 443 at `/v1/metrics` and reads back the configuration. A matching server is unchanged. Resolve conflicting settings separately.

Verify incoming samples at the collector. An API success confirms configuration only. Rolling back the backend leaves the cluster exporter in place. Disable it separately through an authorized management workflow if necessary.

## Other changes

NetBox connections preserve URL subpaths. Administrative logs have bounded retention, and synchronization avoids expanding object graphs. The offline image uses a fresh Python 3.14 environment and copies only the SSH client tools from the earlier image. CI checks the extracted release archive with networking disabled.
