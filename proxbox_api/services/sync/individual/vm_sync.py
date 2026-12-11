"""Individual Virtual Machine sync service."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from proxbox_api.enum.status_mapping import ProxmoxToNetBoxVMStatus
from proxbox_api.exception import ProxboxException
from proxbox_api.logger import logger
from proxbox_api.netbox_rest import (
    clear_rest_get_cache_for_path,
    rest_list_async,
    rest_reconcile_async,
)
from proxbox_api.netbox_version import detect_netbox_version, supports_virtual_machine_type
from proxbox_api.proxmox_to_netbox.description_metadata import (
    derive_description_and_comments,
)
from proxbox_api.proxmox_to_netbox.models import (
    NetBoxVirtualMachineCreateBody,
    ProxmoxVmConfigInput,
    proxmox_vm_name,
)
from proxbox_api.schemas.sync import SyncOverwriteFlags
from proxbox_api.services.name_collision import resolve_unique_vm_name
from proxbox_api.services.proxmox.tag_styles import fetch_tag_color_map
from proxbox_api.services.proxmox_helpers import (
    get_vm_config_individual,
    get_vm_resource_individual,
)
from proxbox_api.services.sync.device_ensure import _effective_cluster_site_id
from proxbox_api.services.sync.discovery_tags import (
    resolve_discovery_tag_id,
    vm_discovery_tag_slug,
)
from proxbox_api.services.sync.guest_uid import extract_guest_uid, fetch_cluster_uid
from proxbox_api.services.sync.individual.base import BaseIndividualSyncService
from proxbox_api.services.sync.individual.interface_sync import sync_interface_individual
from proxbox_api.services.sync.orphan_sweep import (
    clear_soft_delete_marker,
    reappeared_vm_status,
)
from proxbox_api.services.sync.role_resolution import (
    apply_role_snapshot_policy,
    persist_sync_state_with_role_compensation,
    resolve_snapshot_read,
)
from proxbox_api.services.sync.sync_state_reader import (
    SyncStateVMResolution,
    load_vm_last_synced_name,
    resolve_virtual_machine_by_sync_state,
)
from proxbox_api.services.sync.sync_state_writer import write_virtual_machine_sync_state
from proxbox_api.services.sync.tag_resolver import resolve_proxmox_tag_ids
from proxbox_api.services.sync.virtual_machines import build_virtual_machine_sync_state_fields
from proxbox_api.services.sync.vm_create import ensure_vm_platform
from proxbox_api.services.sync.vm_helpers import (
    _compute_vm_patchable_fields,
    iter_proxmox_net_config_items,
    normalize_current_virtual_machine_payload,
    record_id,
    relation_id,
    resolve_netbox_cluster_id_by_name,
    stamp_vm_last_run_id,
    to_mapping,
)
from proxbox_api.services.sync.vmid_helpers import extract_proxmox_session_endpoint_id


def _mb_from_bytes(value: object) -> int:
    """Convert bytes to megabytes."""
    try:
        as_int = int(value)
    except (TypeError, ValueError):
        return 0
    if as_int <= 0:
        return 0
    return as_int // (1024 * 1024)


def _status_value(value: object) -> str:
    """Normalize Proxmox VM status to NetBox VM status.

    Returns the wire value, not the Enum member: this result goes straight into
    a NetBox payload that is normalized again downstream.
    """
    return ProxmoxToNetBoxVMStatus.from_proxmox(value or "active").value


async def _resolve_individual_proxmox_tag_ids(
    nb: object,
    px: object,
    proxmox_config: object,
    overwrite_flags: SyncOverwriteFlags | None,
) -> list[int]:
    """Resolve Proxmox `tags` from a VM config into NetBox tag IDs.

    Returns an empty list when the overwrite flag is disabled, when the config
    has no tags, or when the resolver short-circuits on an empty input.
    """
    sync_proxmox_tags = overwrite_flags.overwrite_vm_proxmox_tags if overwrite_flags else True
    if not sync_proxmox_tags:
        return []
    raw_proxmox_tags = proxmox_config.get("tags") if isinstance(proxmox_config, dict) else None
    if not raw_proxmox_tags:
        return []
    color_map = await fetch_tag_color_map(px)
    return await resolve_proxmox_tag_ids(nb, raw_proxmox_tags, color_map=color_map)


async def _apply_name_collision_resolution(
    nb: object,
    *,
    cluster_id: int,
    cluster_name: str,
    vmid: int,
    netbox_vm_payload: dict,
    endpoint_id: int | None,
    cluster_uid: str | None = None,
    vm_uid: str | None = None,
) -> None:
    """Resolve VM name collisions in-place on `netbox_vm_payload`.

    Fetches existing VMs in the NetBox cluster, builds the used-name set and
    vmid lookup, strips this VM's current name to keep idempotency, then
    delegates to `resolve_unique_vm_name` and updates the payload's `name`
    when a rename is needed.
    """
    cluster_vms = await rest_list_async(
        nb,
        "/api/virtualization/virtual-machines/",
        query={"cluster_id": cluster_id, "limit": 0},
    )
    used_names_in_cluster, existing_vm_by_vmid = _build_cluster_vm_name_state(cluster_vms)

    sidecar_existing = await _resolve_sidecar_existing_vm_for_name_collision(
        nb,
        cluster_id=cluster_id,
        cluster_name=cluster_name,
        vmid=vmid,
        netbox_vm_payload=netbox_vm_payload,
        endpoint_id=endpoint_id,
        cluster_uid=cluster_uid,
        vm_uid=vm_uid,
    )
    if sidecar_existing:
        existing_vm_by_vmid[vmid] = sidecar_existing

    if existing_vm_by_vmid.get(vmid):
        current_name = existing_vm_by_vmid[vmid].get("name")
        if isinstance(current_name, str):
            used_names_in_cluster.discard(current_name)

    last_synced_proxmox_name: str | None = None
    existing_vm_id = record_id(existing_vm_by_vmid.get(vmid))
    if existing_vm_id is not None:
        last_synced_proxmox_name = await load_vm_last_synced_name(nb, existing_vm_id)

    candidate_name = str(netbox_vm_payload.get("name") or "")
    if not candidate_name:
        return
    resolution = await resolve_unique_vm_name(
        nb,
        netbox_cluster_id=cluster_id,
        proxmox_cluster_name=cluster_name,
        candidate=candidate_name,
        proxmox_vmid=vmid,
        used_names_in_cluster=used_names_in_cluster,
        existing_vm_by_vmid=existing_vm_by_vmid,
        last_synced_proxmox_name=last_synced_proxmox_name,
    )
    if resolution.resolved_name != candidate_name:
        logger.info(
            "name_collision (individual): cluster=%s vmid=%s %r -> %r (suffix=%s, operator=%s)",
            cluster_name,
            vmid,
            resolution.original_name,
            resolution.resolved_name,
            resolution.suffix_index,
            resolution.operator_renamed,
        )
        netbox_vm_payload["name"] = resolution.resolved_name


def _build_cluster_vm_name_state(
    cluster_vms: object,
) -> tuple[set[str], dict[int, dict[str, object]]]:
    used_names_in_cluster: set[str] = set()
    existing_vm_by_vmid: dict[int, dict[str, object]] = {}
    for vm in cluster_vms or []:
        vm_dict = to_mapping(vm)
        vm_name = vm_dict.get("name")
        if isinstance(vm_name, str) and vm_name:
            used_names_in_cluster.add(vm_name)
    return used_names_in_cluster, existing_vm_by_vmid


async def _resolve_sidecar_existing_vm_for_name_collision(
    nb: object,
    *,
    cluster_id: int,
    cluster_name: str,
    vmid: int,
    netbox_vm_payload: dict,
    endpoint_id: int | None,
    cluster_uid: str | None = None,
    vm_uid: str | None = None,
) -> dict[str, object] | None:
    try:
        existing_resolution = await resolve_virtual_machine_by_sync_state(
            nb,
            proxmox_vm_id=vmid,
            endpoint_id=endpoint_id,
            cluster_id=cluster_id,
            cluster_uid=cluster_uid,
            vm_uid=vm_uid,
        )
    except Exception as exc:  # noqa: BLE001 - collision handling remains best effort
        logger.debug(
            "Sidecar VM lookup for individual name collision failed: "
            "cluster=%s vmid=%s endpoint_id=%s error=%s",
            cluster_name,
            vmid,
            endpoint_id,
            exc,
        )
        return None
    if existing_resolution is None:
        return None
    resolved_existing = to_mapping(existing_resolution.record)
    return resolved_existing or None


async def _lookup_existing_vm_for_dry_run(
    nb: object,
    *,
    cluster_name: str,
    vmid: int,
    endpoint_id: int | None = None,
    cluster_uid: str | None = None,
    vm_uid: str | None = None,
) -> object | None:
    """Resolve an existing VM for dry-run output without guessing ambiguous vmids."""
    cluster_id = await resolve_netbox_cluster_id_by_name(nb, cluster_name)
    existing = await resolve_virtual_machine_by_sync_state(
        nb,
        proxmox_vm_id=vmid,
        endpoint_id=endpoint_id,
        cluster_id=cluster_id,
        cluster_uid=cluster_uid,
        vm_uid=vm_uid,
    )
    return existing.record if existing is not None else None


def _build_netbox_vm_payload(
    resource: dict,
    config: dict,
    cluster_id: int,
    device_id: int | None,
    role_id: int | None,
    tag_ids: list[int],
    virtual_machine_type_id: int | None = None,
    site_id: int | None = None,
    platform_id: int | None = None,
) -> dict:
    """Build NetBox VM payload from Proxmox resource and config."""
    vm_type = str(resource.get("type", "qemu")).lower()
    if vm_type not in ("qemu", "lxc"):
        vm_type = "qemu"

    maxcpu = int(resource.get("maxcpu") or 0)
    maxmem = resource.get("maxmem")
    maxdisk = resource.get("maxdisk")

    # Right after a clone the new VM is not yet in Proxmox /cluster/resources, so
    # ``maxcpu`` is 0. NetBox rejects vcpus=0 (DecimalField MinValueValidator 0.01;
    # null is allowed). Fall back to the VM config's cores*sockets, which is
    # reliably present post-clone, and send null only when neither is known.
    config_cores = int(config.get("cores") or 0) if config else 0
    config_sockets = int(config.get("sockets") or 1) if config else 1
    vcpus_value = maxcpu or (config_cores * config_sockets) or None

    memory_mb = _mb_from_bytes(maxmem)
    disk_mb = _mb_from_bytes(maxdisk)

    status = _status_value(resource.get("status", "stopped"))
    node = resource.get("node", "unknown")

    # Same rule as the bulk builder: the Proxmox note is the description, the
    # placeholder is only the fallback, and the full note goes to ``comments``.
    # Deriving it here rather than inline is what keeps the three VM payload builders
    # from drifting apart again.
    description_text, comments_text = derive_description_and_comments(
        config.get("description") if isinstance(config, dict) else None,
        fallback=f"Synced from Proxmox node {node}",
    )

    payload: dict[str, object] = {
        "name": proxmox_vm_name(resource, config) or f"vm-{resource['vmid']}",
        "status": status,
        **(
            {
                "start_on_boot": (
                    "on" if ProxmoxVmConfigInput.model_validate(config).start_at_boot else "off"
                )
            }
            if config
            else {}
        ),
        "cluster": cluster_id,
        "device": device_id,
        "site": site_id,
        "role": role_id,
        "vcpus": vcpus_value,
        "memory": memory_mb,
        "disk": disk_mb,
        "tags": tag_ids,
        "description": description_text,
    }
    if comments_text is not None:
        payload["comments"] = comments_text
    if virtual_machine_type_id is not None:
        payload["virtual_machine_type"] = virtual_machine_type_id
    if platform_id is not None:
        payload["platform"] = platform_id
    return payload


async def _require_vm_resource(px: object, node: str, vm_type: str, vmid: int) -> dict:
    """Fetch the cluster resource row or raise so no placeholder values are written."""
    try:
        resource = await get_vm_resource_individual(px, node, vm_type, vmid)
    except Exception as exc:
        raise ProxboxException(
            message=(
                f"Failed to fetch Proxmox resource for {vm_type} vmid={vmid} on node {node}; "
                "refusing to write placeholder values to NetBox."
            ),
            python_exception=str(exc),
        ) from exc
    if not resource:
        raise ProxboxException(
            message=(
                f"Proxmox resource for {vm_type} vmid={vmid} on node {node} was not found "
                "or could not be read; refusing to write placeholder values to NetBox."
            ),
        )
    return dict(resource)


async def _individual_vm_tag_ids(
    nb: object,
    px: object,
    *,
    proxmox_config: dict[str, object],
    overwrite_flags: SyncOverwriteFlags | None,
    vm_type: str,
    existing_vms: list[object],
    base_tag_ids: list[int],
) -> list[int]:
    """Merge managed, discovery, Proxmox, and existing operator tags."""

    existing_tag_ids: list[int] = []
    if existing_vms:
        raw_record = existing_vms[0]
        raw_tags = (
            raw_record.get("tags")
            if isinstance(raw_record, dict)
            else getattr(raw_record, "tags", None)
        ) or []
        for tag in raw_tags:
            tag_id = tag.get("id") if isinstance(tag, dict) else tag
            try:
                existing_tag_ids.append(int(tag_id))
            except (TypeError, ValueError):
                continue
    else:
        discovery_id = await resolve_discovery_tag_id(nb, vm_discovery_tag_slug(vm_type))
        if discovery_id is not None:
            base_tag_ids.append(discovery_id)
    proxmox_tag_ids = await _resolve_individual_proxmox_tag_ids(
        nb, px, proxmox_config, overwrite_flags
    )
    return sorted(set(base_tag_ids) | set(existing_tag_ids) | set(proxmox_tag_ids))


async def _persist_individual_vm_state(
    nb: object,
    *,
    virtual_machine: object,
    proxmox_resource: dict[str, object],
    proxmox_config: dict[str, object],
    now: datetime,
    cluster_name: str,
    px_url: str | None,
    endpoint_id: int | None,
    cluster_uid: str | None,
    vm_uid: str | None,
    overwrite_flags: SyncOverwriteFlags | None,
    role_decision: object,
    existing_record: dict[str, object] | None,
    snapshot_read: object | None,
    run_id: str,
) -> None:
    """Persist the VM sidecar, role compensation evidence, and run marker."""

    virtual_machine_id = (
        virtual_machine.get("id")
        if isinstance(virtual_machine, dict)
        else getattr(virtual_machine, "id", None)
    )
    sync_state_fields = build_virtual_machine_sync_state_fields(
        proxmox_resource=proxmox_resource,
        proxmox_config=proxmox_config,
        last_updated=now,
        cluster_name=cluster_name,
        proxmox_url=px_url,
        endpoint_id=endpoint_id,
        cluster_uid=cluster_uid,
        vm_uid=vm_uid,
    )
    write_snapshot = bool(getattr(role_decision, "write_snapshot", False))
    snapshot_value = getattr(role_decision, "snapshot_value", None)
    await persist_sync_state_with_role_compensation(
        nb,
        persistence=write_virtual_machine_sync_state(
            nb,
            virtual_machine_id=virtual_machine_id,
            custom_fields=sync_state_fields,
            overwrite_custom_fields=(
                overwrite_flags is None or overwrite_flags.overwrite_vm_custom_fields
            ),
            proxmox_vm_name=proxmox_vm_name(proxmox_resource, proxmox_config),
            proxmox_last_synced_role_id=(snapshot_value if write_snapshot else None),
        ),
        virtual_machine_id=(int(virtual_machine_id) if virtual_machine_id is not None else None),
        previous_role_id=(
            relation_id(existing_record.get("role")) if existing_record is not None else None
        ),
        previous_snapshot_id=(
            getattr(snapshot_read, "snapshot_id", None) if snapshot_read is not None else None
        ),
        expected_snapshot_id=(snapshot_value if write_snapshot else None),
        role_write_applied=bool(getattr(role_decision, "write_role", False)),
    )
    await stamp_vm_last_run_id(nb, virtual_machine, run_id)


@dataclass(frozen=True, slots=True)
class _IndividualVMContext:
    cluster_id: int
    device_id: int | None
    role_id: int | None
    vm_type_id: int | None
    site_id: int | None
    px_url: str | None
    existing_resolution: SyncStateVMResolution | None


@dataclass(frozen=True, slots=True)
class _IndividualVMPlan:
    payload: dict[str, object]
    patchable_fields: set[str]
    supports_vm_type: bool
    role_decision: object
    existing_record: dict[str, object] | None
    snapshot_read: object | None


async def _resolve_individual_vm_context(
    nb: object,
    px: object,
    service: BaseIndividualSyncService,
    *,
    cluster_name: str,
    node: str,
    vm_type: str,
    vmid: int,
    endpoint_id: int | None,
    cluster_uid: str | None,
    vm_uid: str | None,
) -> _IndividualVMContext:
    dependencies = await service._get_or_create_vm_dependencies(cluster_name, node, vm_type)
    cluster, _cluster_type, _manufacturer, _device_type, _node_role, site = dependencies[:6]
    device, vm_role, vm_type_obj = dependencies[6:]
    cluster_id = int(getattr(cluster, "id", 0) or 0)
    px_domain = getattr(px, "domain", None) or getattr(px, "ip_address", None) or ""
    clear_rest_get_cache_for_path(nb, "/api/virtualization/virtual-machines/")
    existing_resolution = await resolve_virtual_machine_by_sync_state(
        nb,
        proxmox_vm_id=vmid,
        endpoint_id=endpoint_id,
        cluster_id=cluster_id,
        fail_on_ambiguous=True,
        cluster_uid=cluster_uid,
        vm_uid=vm_uid,
    )
    return _IndividualVMContext(
        cluster_id=cluster_id,
        device_id=int(getattr(device, "id", 0) or 0) if device else None,
        role_id=int(getattr(vm_role, "id", 0) or 0) if vm_role else None,
        vm_type_id=int(getattr(vm_type_obj, "id", 0) or 0) if vm_type_obj else None,
        site_id=_effective_cluster_site_id(
            cluster,
            fallback_site_id=getattr(site, "id", None),
        ),
        px_url=(f"https://{px_domain}:{getattr(px, 'http_port', 8006)}" if px_domain else None),
        existing_resolution=existing_resolution,
    )


async def _build_individual_vm_plan(
    nb: object,
    px: object,
    *,
    context: _IndividualVMContext,
    cluster_name: str,
    vm_type: str,
    vmid: int,
    proxmox_resource: dict[str, object],
    proxmox_config: dict[str, object],
    endpoint_id: int | None,
    cluster_uid: str | None,
    vm_uid: str | None,
    overwrite_flags: SyncOverwriteFlags | None,
    tag_ids: list[int],
) -> _IndividualVMPlan:
    existing_vms = (
        [context.existing_resolution.record] if context.existing_resolution is not None else []
    )
    merged_tag_ids = await _individual_vm_tag_ids(
        nb,
        px,
        proxmox_config=proxmox_config,
        overwrite_flags=overwrite_flags,
        vm_type=vm_type,
        existing_vms=existing_vms,
        base_tag_ids=tag_ids,
    )
    platform_id = await ensure_vm_platform(
        nb,
        ostype=proxmox_config.get("ostype"),
        tag_refs=[],
    )
    payload = _build_netbox_vm_payload(
        resource=proxmox_resource,
        config=proxmox_config,
        cluster_id=context.cluster_id,
        device_id=context.device_id,
        role_id=context.role_id,
        tag_ids=merged_tag_ids,
        virtual_machine_type_id=context.vm_type_id,
        site_id=context.site_id,
        platform_id=platform_id,
    )
    supports_vm_type = supports_virtual_machine_type(await detect_netbox_version(nb))
    existing_record = (
        to_mapping(context.existing_resolution.record)
        if context.existing_resolution is not None
        else None
    )
    if (
        existing_record
        and existing_record.get("name")
        and not proxmox_vm_name(proxmox_resource, proxmox_config)
    ):
        payload["name"] = existing_record["name"]
    await _apply_name_collision_resolution(
        nb,
        cluster_id=context.cluster_id,
        cluster_name=cluster_name,
        vmid=vmid,
        netbox_vm_payload=payload,
        endpoint_id=endpoint_id,
        cluster_uid=cluster_uid,
        vm_uid=vm_uid,
    )
    snapshot_read = (
        await resolve_snapshot_read(nb, existing_record) if existing_record is not None else None
    )
    payload, patchable_fields, role_decision = apply_role_snapshot_policy(
        existing_record=existing_record,
        existing_snapshot_id=getattr(snapshot_read, "snapshot_id", None),
        desired_payload=payload,
        patchable_fields=_compute_vm_patchable_fields(
            overwrite_flags,
            supports_virtual_machine_type_field=supports_vm_type,
        ),
        overwrite_vm_role=(
            overwrite_flags.overwrite_vm_role if overwrite_flags is not None else True
        ),
        snapshot_read_verified=getattr(snapshot_read, "verified", True),
    )
    return _IndividualVMPlan(
        payload=payload,
        patchable_fields=patchable_fields,
        supports_vm_type=supports_vm_type,
        role_decision=role_decision,
        existing_record=existing_record,
        snapshot_read=snapshot_read,
    )


async def _reconcile_individual_vm(
    nb: object,
    *,
    context: _IndividualVMContext,
    plan: _IndividualVMPlan,
) -> object:
    return await rest_reconcile_async(
        nb,
        "/api/virtualization/virtual-machines/",
        lookup={"id": 0},
        payload=plan.payload,
        schema=NetBoxVirtualMachineCreateBody,
        patchable_fields=plan.patchable_fields,
        current_normalizer=lambda record: normalize_current_virtual_machine_payload(
            record,
            supports_virtual_machine_type_field=plan.supports_vm_type,
        ),
        strict_lookup=True,
        existing_record=(
            context.existing_resolution.record if context.existing_resolution is not None else None
        ),
    )


def _individual_vm_result(
    *,
    virtual_machine: object,
    proxmox_resource: dict[str, object],
    cluster_name: str,
    node: str,
    created: bool,
) -> dict[str, object]:
    action = "created" if created else "updated"
    return {
        "object_type": "vm",
        "action": action,
        "proxmox_resource": proxmox_resource,
        "netbox_object": (
            virtual_machine.serialize() if hasattr(virtual_machine, "serialize") else None
        ),
        "dry_run": False,
        "dependencies_synced": [
            {
                "object_type": "cluster",
                "name": cluster_name,
                "cluster_name": cluster_name,
                "action": action,
            },
            {"object_type": "node", "name": node, "cluster_name": cluster_name, "action": action},
        ],
        "error": None,
    }


async def _sync_vm_individual_live(
    nb: object,
    px: object,
    service: BaseIndividualSyncService,
    *,
    cluster_name: str,
    node: str,
    vm_type: str,
    vmid: int,
    proxmox_resource: dict[str, object],
    proxmox_config: dict[str, object],
    now: datetime,
    endpoint_id: int | None,
    cluster_uid: str | None,
    vm_uid: str | None,
    overwrite_flags: SyncOverwriteFlags | None,
    tag_ids: list[int],
    run_id: str,
) -> dict[str, object]:
    """Reconcile one non-dry-run guest after its live inputs are loaded."""

    context = await _resolve_individual_vm_context(
        nb,
        px,
        service,
        cluster_name=cluster_name,
        node=node,
        vm_type=vm_type,
        vmid=vmid,
        endpoint_id=endpoint_id,
        cluster_uid=cluster_uid,
        vm_uid=vm_uid,
    )
    plan = await _build_individual_vm_plan(
        nb,
        px,
        context=context,
        cluster_name=cluster_name,
        vm_type=vm_type,
        vmid=vmid,
        proxmox_resource=proxmox_resource,
        proxmox_config=proxmox_config,
        endpoint_id=endpoint_id,
        cluster_uid=cluster_uid,
        vm_uid=vm_uid,
        overwrite_flags=overwrite_flags,
        tag_ids=tag_ids,
    )
    virtual_machine = await _reconcile_individual_vm(nb, context=context, plan=plan)
    await clear_soft_delete_marker(
        nb,
        virtual_machine,
        restored_status=reappeared_vm_status(plan.payload.get("status")),
    )
    await _persist_individual_vm_state(
        nb,
        virtual_machine=virtual_machine,
        proxmox_resource=proxmox_resource,
        proxmox_config=proxmox_config,
        now=now,
        cluster_name=cluster_name,
        px_url=context.px_url,
        endpoint_id=endpoint_id,
        cluster_uid=cluster_uid,
        vm_uid=vm_uid,
        overwrite_flags=overwrite_flags,
        role_decision=plan.role_decision,
        existing_record=plan.existing_record,
        snapshot_read=plan.snapshot_read,
        run_id=run_id,
    )
    return _individual_vm_result(
        virtual_machine=virtual_machine,
        proxmox_resource=proxmox_resource,
        cluster_name=cluster_name,
        node=node,
        created=context.existing_resolution is None,
    )


@dataclass(frozen=True, slots=True)
class _IndividualVMSource:
    resource: dict[str, object]
    config: dict[str, object]
    cluster_uid: str | None
    vm_uid: str | None


async def _load_individual_vm_source(
    px: object,
    *,
    node: str,
    vm_type: str,
    vmid: int,
    now: datetime,
) -> _IndividualVMSource:
    try:
        config = await get_vm_config_individual(px, node, vm_type, vmid)
    except Exception as exc:
        logger.warning(
            "Failed to fetch Proxmox config for %s/%s vmid=%s: %s",
            node,
            vm_type,
            vmid,
            exc,
        )
        raise ProxboxException(
            message=(
                f"Failed to fetch Proxmox config for {vm_type} vmid={vmid} on node {node}; "
                "refusing to sync with empty config to avoid overwriting NetBox values."
            ),
            python_exception=str(exc),
        ) from exc
    raw_resource = await _require_vm_resource(px, node, vm_type, vmid)
    vm_uid = extract_guest_uid(raw_resource)
    resource = {
        "vmid": vmid,
        "name": raw_resource.get("name"),
        "node": raw_resource.get("node") or node,
        "type": raw_resource.get("type") or vm_type,
        "status": raw_resource.get("status") or "unknown",
        "maxcpu": raw_resource.get("maxcpu") or 0,
        "maxmem": raw_resource.get("maxmem") or 0,
        "maxdisk": raw_resource.get("maxdisk") or 0,
        "config": config,
        "proxmox_last_updated": now.isoformat(),
        **({"uid": vm_uid} if vm_uid else {}),
    }
    return _IndividualVMSource(
        resource=resource,
        config=config,
        cluster_uid=await fetch_cluster_uid(px),
        vm_uid=vm_uid,
    )


async def _individual_vm_dry_run_result(
    nb: object,
    *,
    source: _IndividualVMSource,
    cluster_name: str,
    node: str,
    vmid: int,
    endpoint_id: int | None,
) -> dict[str, object]:
    existing_vm = await _lookup_existing_vm_for_dry_run(
        nb,
        cluster_name=cluster_name,
        vmid=vmid,
        endpoint_id=endpoint_id,
        cluster_uid=source.cluster_uid,
        vm_uid=source.vm_uid,
    )
    netbox_object = (
        existing_vm.serialize()
        if existing_vm is not None and hasattr(existing_vm, "serialize")
        else None
    )
    return {
        "object_type": "vm",
        "action": "dry_run",
        "proxmox_resource": source.resource,
        "netbox_object": netbox_object,
        "dry_run": True,
        "dependencies_synced": [
            {"object_type": "cluster", "name": cluster_name, "cluster_name": cluster_name},
            {"object_type": "node", "name": node, "cluster_name": cluster_name},
        ],
        "error": None,
    }


async def sync_vm_individual(
    nb: object,
    px: object,
    tag: object,
    cluster_name: str,
    node: str,
    vm_type: str,
    vmid: int,
    dry_run: bool = False,
    overwrite_flags: SyncOverwriteFlags | None = None,
    run_id: str | None = None,
) -> dict:
    """Sync a single Virtual Machine from Proxmox to NetBox.

    Auto-creates cluster, device (node), and VM role if they don't exist.

    Args:
        nb: NetBox async session.
        px: Single Proxmox session.
        tag: ProxboxTagDep object.
        cluster_name: Name of the cluster.
        node: Proxmox node name.
        vm_type: 'qemu' or 'lxc'.
        vmid: Proxmox VM ID.
        dry_run: If True, return what would be synced without making changes.
        overwrite_flags: Per-field overwrite gates for existing VM updates.
        run_id: Optional UUID stamped on the VM's typed sync-state sidecar.
            When omitted, a fresh UUID is generated. Pass a shared UUID to make
            related individual syncs share the same stamp.

    Returns:
        IndividualSyncResponse dict.
    """
    effective_run_id = run_id or str(uuid.uuid4())
    service = BaseIndividualSyncService(nb, px, tag, overwrite_flags=overwrite_flags)
    now = datetime.now(timezone.utc)
    endpoint_id = extract_proxmox_session_endpoint_id(px)

    tag_id = int(getattr(tag, "id", 0) or 0)
    tag_ids = [tag_id] if tag_id > 0 else []

    source = await _load_individual_vm_source(
        px,
        node=node,
        vm_type=vm_type,
        vmid=vmid,
        now=now,
    )

    if dry_run:
        return await _individual_vm_dry_run_result(
            nb,
            source=source,
            cluster_name=cluster_name,
            node=node,
            vmid=vmid,
            endpoint_id=endpoint_id,
        )

    try:
        return await _sync_vm_individual_live(
            nb,
            px,
            service,
            cluster_name=cluster_name,
            node=node,
            vm_type=vm_type,
            vmid=vmid,
            proxmox_resource=source.resource,
            proxmox_config=source.config,
            now=now,
            endpoint_id=endpoint_id,
            cluster_uid=source.cluster_uid,
            vm_uid=source.vm_uid,
            overwrite_flags=overwrite_flags,
            tag_ids=tag_ids,
            run_id=effective_run_id,
        )
    except Exception as error:
        return {
            "object_type": "vm",
            "action": "error",
            "proxmox_resource": source.resource,
            "netbox_object": None,
            "dry_run": False,
            "dependencies_synced": [],
            "error": str(error),
        }


async def sync_vm_with_related(
    nb: object,
    px: object,
    tag: object,
    cluster_name: str,
    node: str,
    vm_type: str,
    vmid: int,
    dry_run: bool = False,
    sync_interfaces: bool = True,
    sync_task_history: bool = True,
    overwrite_flags: SyncOverwriteFlags | None = None,
    run_id: str | None = None,
) -> dict:
    """Sync a VM with its related objects (interfaces, task history) in parallel.

    Args:
        nb: NetBox async session.
        px: Single Proxmox session.
        tag: ProxboxTagDep object.
        cluster_name: Name of the cluster.
        node: Proxmox node name.
        vm_type: 'qemu' or 'lxc'.
        vmid: Proxmox VM ID.
        dry_run: If True, don't make changes.
        sync_interfaces: Whether to sync interfaces.
        sync_task_history: Whether to sync task history.
        run_id: Optional UUID stamped on the VM's typed sync-state sidecar.

    Returns:
        Dict with VM result and related sync results.
    """
    from proxbox_api.services.sync.individual.task_history_sync import sync_task_history_individual

    vm_result = await sync_vm_individual(
        nb,
        px,
        tag,
        cluster_name,
        node,
        vm_type,
        vmid,
        dry_run,
        overwrite_flags=overwrite_flags,
        run_id=run_id,
    )

    related_results: list[dict] = []
    related_dependencies: list[dict] = []

    tasks_to_gather: list[tuple[str, object]] = []

    if sync_interfaces:
        try:
            vm_config = await get_vm_config_individual(px, node, vm_type, vmid)
        except Exception:
            vm_config = {}
        interface_names = [key for key, _value in iter_proxmox_net_config_items(vm_config)]
        if not interface_names and vm_type == "qemu":
            interface_names = ["net0"]
        for interface_name in interface_names:
            tasks_to_gather.append(
                (
                    "interface",
                    sync_interface_individual(
                        nb,
                        px,
                        tag,
                        node,
                        vm_type,
                        vmid,
                        interface_name,
                        auto_create_vm=False,
                        dry_run=dry_run,
                        overwrite_flags=overwrite_flags,
                    ),
                )
            )

    if sync_task_history:
        tasks_to_gather.append(
            (
                "task_history",
                sync_task_history_individual(
                    nb,
                    px,
                    tag,
                    node,
                    vm_type,
                    vmid,
                    upid=None,
                    auto_create_vm=False,
                    cluster_name=cluster_name,
                    dry_run=dry_run,
                ),
            )
        )

    if tasks_to_gather:
        results = await asyncio.gather(
            *(coroutine for _kind, coroutine in tasks_to_gather),
            return_exceptions=True,
        )
        for (kind, _coroutine), result in zip(tasks_to_gather, results, strict=False):
            if isinstance(result, Exception):
                related_results.append({"object_type": kind, "error": str(result)})
            else:
                related_results.append(result)
                if isinstance(result, dict):
                    related_dependencies.extend(result.get("dependencies_synced", []))

    return {
        "vm": vm_result,
        "related": related_results,
        "dependencies_synced": related_dependencies,
    }
