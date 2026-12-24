"""Ownership-safe IP address reconciliation helpers."""

from __future__ import annotations

import ipaddress
from datetime import datetime
from typing import Literal

from proxbox_api.logger import logger
from proxbox_api.netbox_rest import rest_list_async, rest_reconcile_async
from proxbox_api.proxmox_to_netbox.models import NetBoxIpAddressSyncState
from proxbox_api.schemas.sync import SyncOverwriteFlags


def ip_address_patchable_fields(
    overwrite_flags: SyncOverwriteFlags | None,
) -> frozenset[str]:
    """Return IP fields allowed to change on an existing NetBox record."""
    if overwrite_flags is None:
        return frozenset({"status", "tags", "dns_name"})
    fields: set[str] = set()
    if overwrite_flags.overwrite_ip_status:
        fields.add("status")
    if overwrite_flags.overwrite_ip_tags:
        fields.add("tags")
    if overwrite_flags.overwrite_ip_address_dns_name:
        fields.add("dns_name")
    return frozenset(fields)


def _ip_address_current_normalizer(record: dict) -> dict:
    """Shared normalizer for ip-address reconcile drift comparison."""
    return {
        "address": record.get("address"),
        "assigned_object_type": record.get("assigned_object_type"),
        "assigned_object_id": record.get("assigned_object_id"),
        "status": record.get("status"),
        "dns_name": record.get("dns_name"),
        "tags": record.get("tags"),
    }


def _record_field(record: object, key: str, default: object = None) -> object:
    """Read a field from a NetBox record that may be a dict or a RestRecord."""
    if isinstance(record, dict):
        return record.get(key, default)
    serialize = getattr(record, "serialize", None)
    if callable(serialize):
        try:
            return serialize().get(key, default)
        except Exception:
            pass
    return getattr(record, key, default)


def _relation_id_or_none(value: object) -> int | None:
    if isinstance(value, dict):
        value = value.get("id")
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _host_address(ip_addr: str) -> str:
    """Return the host portion of a CIDR (drops the mask).

    NetBox's ``address`` filter is exact-CIDR, so querying ``1.2.3.4/24`` will
    NOT match an existing ``1.2.3.4/32`` record. Looking up adoptable records by
    host (mask-agnostic) lets us adopt a pre-existing address regardless of its
    stored mask — e.g. an operator-seeded ``/32`` — instead of failing to create
    a duplicate under ENFORCE_GLOBAL_UNIQUE.
    """
    host = ip_addr.strip().split("/", 1)[0].split("%", 1)[0]
    try:
        return ipaddress.ip_address(host).compressed
    except ValueError:
        return host


_SHARED_IP_ROLES = frozenset({"anycast", "vip", "vrrp", "carp", "hsrp", "glbp"})


def is_shared_ip(record: object) -> bool:
    """NetBox controls floating addresses even when a guest currently owns one."""
    role = _record_field(record, "role")
    if isinstance(role, dict):
        role = role.get("value")
    return _record_field(record, "assigned_object_type") == "ipam.fhrpgroup" or (
        isinstance(role, str) and role in _SHARED_IP_ROLES
    )


def is_global_ip(record: object) -> bool:
    """Proxmox reports addresses without a NetBox VRF."""
    return _record_field(record, "vrf") is None


async def _reconcile_interface_ip(
    nb,
    *,
    ip_addr: str,
    interface_id: int,
    tag_refs: list[dict],
    now: datetime,
    dns_name: str | None,
    interface_name: str,
    assigned_object_type: str = "virtualization.vminterface",
    interface_lookup_field: str = "vminterface_id",
    overwrite_flags: SyncOverwriteFlags | None = None,
) -> int | Literal["shared"] | None:
    """Reconcile a single interface IP without stealing another object's address.

    Ownership is resolved before any write:

    * reuse a record already assigned to this interface,
    * adopt a record that is currently unassigned, or
    * create a new record scoped to this interface.

    A record assigned to a different object is never reused or reassigned.
    Return the persisted ID, "shared" for an intentional skip, or None on failure.
    """
    interface_id = int(interface_id)
    payload = {
        "address": ip_addr,
        "assigned_object_type": assigned_object_type,
        "assigned_object_id": interface_id,
        "status": "active",
        "dns_name": dns_name or "",
        "tags": tag_refs,
    }

    try:
        existing = await rest_list_async(
            nb,
            "/api/ipam/ip-addresses/",
            query={"address": _host_address(ip_addr), "vrf_id": "null", "limit": 50},
        )
    except Exception as list_exc:
        logger.warning("Skipping IP %s: ownership lookup failed: %s", ip_addr, list_exc)
        return None

    existing = [record for record in existing or [] if is_global_ip(record)]
    if any(is_shared_ip(record) for record in existing):
        return "shared"

    own_record: object | None = None
    adoptable_record: object | None = None
    for record in existing:
        assigned_type = _record_field(record, "assigned_object_type")
        assigned_id = _relation_id_or_none(_record_field(record, "assigned_object_id"))
        if assigned_type == assigned_object_type and assigned_id == interface_id:
            own_record = record
            break
        if adoptable_record is None and assigned_type in (None, "") and assigned_id is None:
            adoptable_record = record

    target = own_record or adoptable_record
    # The address (host and prefix length) is Proxmox-owned identity, not an
    # operator-managed field, so a prefix change on a record we own or adopt is
    # always reconciled. Assignment fields change only when adopting.
    patchable_fields = set(ip_address_patchable_fields(overwrite_flags)) | {"address"}
    if dns_name is None:
        patchable_fields.discard("dns_name")
    if target is adoptable_record and target is not None:
        patchable_fields.update({"assigned_object_type", "assigned_object_id"})
    try:
        record_id = (
            _relation_id_or_none(_record_field(target, "id")) if target is not None else None
        )
        if record_id is not None:
            # Reconcile the specific record we own/adopt by id. For an owned
            # record the assignment already matches; for an unassigned record
            # the assignment fields are patched, adopting it onto this interface.
            reconciled = await rest_reconcile_async(
                nb,
                "/api/ipam/ip-addresses/",
                lookup={"id": record_id},
                payload=payload,
                schema=NetBoxIpAddressSyncState,
                current_normalizer=_ip_address_current_normalizer,
                patchable_fields=frozenset(patchable_fields),
                strict_lookup=True,
            )
        else:
            # No reusable record exists. Create one scoped to this interface; the
            # strict, interface-scoped lookup means the reconcile fallback can
            # never match a foreign address and reassign it.
            reconciled = await rest_reconcile_async(
                nb,
                "/api/ipam/ip-addresses/",
                lookup={"address": ip_addr, interface_lookup_field: interface_id, "vrf_id": "null"},
                payload=payload,
                schema=NetBoxIpAddressSyncState,
                current_normalizer=_ip_address_current_normalizer,
                patchable_fields=frozenset(patchable_fields),
                strict_lookup=True,
            )
    except Exception as ip_exc:
        logger.warning(
            "Failed to sync IP %s for interface %s: %s",
            ip_addr,
            interface_name,
            ip_exc,
        )
        return None

    return _relation_id_or_none(_record_field(reconciled, "id"))
