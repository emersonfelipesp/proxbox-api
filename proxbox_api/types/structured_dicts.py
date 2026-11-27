"""TypedDict definitions for structured data types across the application."""

from __future__ import annotations

import ipaddress
from typing import Any, NotRequired, TypedDict


class ProxboxSettingsDict(TypedDict):
    """Settings structure for Proxbox configuration from NetBox plugin."""

    backend_log_file_path: str
    ssrf_protection_enabled: bool
    allow_private_ips: bool
    allowed_ip_ranges: list[ipaddress.IPv4Network | ipaddress.IPv6Network]
    blocked_ip_ranges: list[ipaddress.IPv4Network | ipaddress.IPv6Network]
    storage_download_allowed_hosts: list[str]
    encryption_key: str
    use_guest_agent_interface_name: bool
    node_device_name_template: NotRequired[str]
    proxbox_fetch_max_concurrency: int
    ignore_ipv6_link_local_addresses: bool
    primary_ip_preference: str
    netbox_timeout: NotRequired[int]
    netbox_max_concurrent: int
    netbox_max_retries: int
    netbox_retry_delay: float
    netbox_get_cache_ttl: float
    netbox_get_cache_max_entries: NotRequired[int]
    netbox_get_cache_max_bytes: NotRequired[int]
    netbox_write_concurrency: NotRequired[int]
    proxmox_fetch_concurrency: NotRequired[int]
    session_acquire_concurrency: NotRequired[int]
    backup_batch_size: NotRequired[int]
    backup_batch_delay_ms: NotRequired[int]
    bulk_batch_size: int
    bulk_batch_delay_ms: int
    interface_batch_size: int
    interface_batch_delay_ms: int
    vm_sync_max_concurrency: int
    reconciliation_engine: NotRequired[str]
    reconciliation_compare_strict: NotRequired[bool]
    ensure_netbox_objects: NotRequired[bool]
    delete_orphans: NotRequired[bool]
    debug_cache: NotRequired[bool]
    expose_internal_errors: NotRequired[bool]
    netbox_openapi_persist: NotRequired[bool]
    proxmox_timeout: NotRequired[int]
    proxmox_max_retries: NotRequired[int]
    proxmox_retry_backoff: NotRequired[float]
    default_role_qemu_id: NotRequired[int | None]
    default_role_lxc_id: NotRequired[int | None]
    hardware_discovery_enabled: NotRequired[bool]
    hardware_discovery_sync_nic_macs: NotRequired[bool]
    cloud_network_lock_enabled: NotRequired[bool]
    cloud_customer_prefix_id: NotRequired[int | None]
    cloud_customer_bridge: NotRequired[str]
    cloud_customer_vlan_tag: NotRequired[int | None]
    cloud_customer_gateway: NotRequired[str]
    ceph_task_timeout: NotRequired[float]
    ceph_task_poll_interval: NotRequired[float]
    ceph_run_lease_seconds: NotRequired[float]


class SyncResultDict(TypedDict):
    """Result structure for synchronization operations."""

    success: bool
    created: int
    updated: int
    deleted: int
    failed: int
    errors: list[str]
    warnings: NotRequired[list[str]]


class DevicePayloadDict(TypedDict, total=False):
    """Payload structure for device creation/update in NetBox."""

    name: str
    device_type: int
    device_role: int
    site: int
    status: str
    start_on_boot: NotRequired[str]
    serial: NotRequired[str]
    asset_tag: NotRequired[str]
    comments: NotRequired[str]
    tags: NotRequired[list[dict[str, Any]]]


class VMPayloadDict(TypedDict, total=False):
    """Payload structure for virtual machine creation/update in NetBox."""

    name: str
    status: str
    cluster: int
    vcpus: int
    memory: int
    disk: NotRequired[int]
    comments: NotRequired[str]
    tags: NotRequired[list[dict[str, Any]]]


class InterfacePayloadDict(TypedDict, total=False):
    """Payload structure for network interface creation/update."""

    name: str
    type: str
    device: NotRequired[int]
    virtual_machine: NotRequired[int]
    enabled: bool
    mtu: NotRequired[int]
    mac_address: NotRequired[str]
    tags: NotRequired[list[dict[str, Any]]]


class IPAddressPayloadDict(TypedDict, total=False):
    """Payload structure for IP address creation/update."""

    address: str
    status: str
    interface: NotRequired[int]
    virtual_machine_interface: NotRequired[int]
    description: NotRequired[str]
    tags: NotRequired[list[dict[str, Any]]]


class CacheEntryDict(TypedDict, total=False):
    """Structure for cache entries with TTL support.

    `value` is intentionally `Any`: the cache stores heterogeneous payloads
    (NetBox records, dicts, bytes, primitives) and the consumer narrows the
    type at the call site.
    """

    value: Any
    ttl: NotRequired[float]
    created_at: float


class StoragePayloadDict(TypedDict, total=False):
    """Payload structure for storage resource creation/update."""

    name: str
    type: str
    site: int
    description: NotRequired[str]
    comments: NotRequired[str]
    tags: NotRequired[list[dict[str, Any]]]


class ProxmoxDeviceDict(TypedDict, total=False):
    """Structure for Proxmox device/node data."""

    node: str
    status: str
    uptime: int
    cpu: float
    maxcpu: int
    memory: int
    maxmemory: int
    disk: int
    maxdisk: int


class ProxmoxVMDict(TypedDict, total=False):
    """Structure for Proxmox virtual machine data."""

    vmid: int
    name: str
    node: str
    status: str
    uptime: int
    netin: int
    netout: int
    diskread: int
    diskwrite: int
    cpu: float
    maxcpu: int
    memory: int
    maxmemory: int


class SyncPhaseResultDict(TypedDict):
    """Result of a single sync phase operation."""

    phase: str
    success: bool
    items_processed: int
    items_created: int
    items_updated: int
    items_failed: int
    errors: list[str]
    duration_seconds: float


__all__ = [
    "ProxboxSettingsDict",
    "SyncResultDict",
    "DevicePayloadDict",
    "VMPayloadDict",
    "InterfacePayloadDict",
    "IPAddressPayloadDict",
    "CacheEntryDict",
    "StoragePayloadDict",
    "ProxmoxDeviceDict",
    "ProxmoxVMDict",
    "SyncPhaseResultDict",
]
