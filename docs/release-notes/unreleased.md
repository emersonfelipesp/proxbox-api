# Unreleased

## LXC provisioning configuration

- `POST /cloud/lxc/provision` now accepts strictly validated explicit network,
  DNS, SSH public-key, `unprivileged`, and `onboot` configuration for
  administrator-managed containers.
- Proxmox VE 9.1+ OCI runtime environment entries can be supplied through the
  new `env` field. Do not store secrets there because Proxmox writes the values
  in plain text to the container configuration.
- Managed cloud networking remains authoritative and rejects caller-supplied
  network, nameserver, or search-domain fields before allocating a NetBox IP.
  Provisioning error responses and logs redact passwords, SSH keys, and OCI
  environment `KEY=value` pairs and values of four or more characters.
