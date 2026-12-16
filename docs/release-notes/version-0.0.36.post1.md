# proxbox-api 0.0.36.post1

After a standalone Proxmox node joins a named cluster, discovery can generate a different default site. Applying that site to an existing cluster can exclude its hosts. Device synchronization now sends the generated site as a creation default and preserves the existing native scope. An explicit endpoint site still requests a placement change. The backend also explains cluster status failures in synchronization jobs and removes provider-specific assumptions from the systemd service route.

Install netbox-proxbox 0.0.34.post3 before enabling this backend in production. The plugin accepts the new `default_site` field. The SDK versions remain proxmox-sdk 0.0.16.post3 and netbox-sdk 0.0.13. No database migration is required.

Run synchronization twice. Confirm that the same cluster ID, host site and VM links persist. A scope conflict requires a review of explicit site placement. A genuine ownership conflict still requires a review of endpoint and tracking relations. Revert to the previous backend package if needed.
