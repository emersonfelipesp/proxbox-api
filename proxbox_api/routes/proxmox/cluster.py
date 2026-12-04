"""Proxmox cluster endpoints and cluster response schemas."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from proxbox_api.enum.proxmox import *
from proxbox_api.logger import logger
from proxbox_api.proxmox_async import resolve_async
from proxbox_api.routes.sync.branch_scope import NETBOX_BRANCH_SCOPE_DEPENDENCY
from proxbox_api.schemas.proxmox import *  # noqa: F401,F403
from proxbox_api.schemas.proxmox import (
    BaseClusterStatusSchema,
    ClusterNodeStatusSchema,
    ClusterStatusSchema,
    ClusterStatusSchemaList,
)
from proxbox_api.services.proxmox_helpers import (
    get_cluster_resources as get_typed_cluster_resources,
)
from proxbox_api.services.proxmox_helpers import (
    get_cluster_status as get_typed_cluster_status,
)
from proxbox_api.services.sync.backup_routines import sync_all_backup_routines
from proxbox_api.services.sync.guest_uid import (
    cluster_uid_from_status_items,
    extract_guest_uid,
)
from proxbox_api.session.netbox import NetBoxSessionDep
from proxbox_api.session.proxmox import ProxmoxSession, ProxmoxSessionsDep
from proxbox_api.utils.streaming import WebSocketSSEBridge, sse_stream_generator

router = APIRouter()

__all__ = [
    "BaseClusterStatusSchema",
    "ClusterNodeStatusSchema",
    "ClusterStatusSchema",
    "ClusterStatusSchemaList",
]


def _cluster_item_defaults(
    item_data: dict[str, object],
    *,
    cluster_name: str,
    node_count: int,
    mode: str,
    proxmox_object: ProxmoxSession | None = None,
    cluster_uid: str | None = None,
) -> dict[str, object]:
    """Normalize sparse Proxmox cluster payloads to the route schema."""
    name = str(item_data.get("name") or cluster_name)
    quorate = item_data.get("quorate")
    payload: dict[str, object] = {
        "id": item_data.get("id") or f"cluster/{name}",
        "name": name,
        "type": item_data.get("type") or "cluster",
        "nodes": int(item_data.get("nodes") or node_count),
        "quorate": bool(quorate) if quorate is not None else bool(node_count > 0),
        "version": int(item_data.get("version") or 0),
        "mode": mode,
        "cluster_uid": cluster_uid,
    }
    if proxmox_object is not None:
        payload["endpoint_name"] = getattr(proxmox_object, "endpoint_name", None)
        payload["db_endpoint_id"] = getattr(proxmox_object, "db_endpoint_id", None)
        payload.update(
            endpoint_source=getattr(proxmox_object, "endpoint_source", None),
            domain=getattr(proxmox_object, "domain", None),
            ip_address=getattr(proxmox_object, "ip_address", None),
            connected_host=getattr(proxmox_object, "connected_host", None),
            http_port=getattr(proxmox_object, "http_port", None),
        )
        payload["node_device_name_template"] = (
            getattr(proxmox_object, "node_device_name_template", None) or "{node}"
        )
        for field in (
            "site_id",
            "site_slug",
            "site_name",
            "tenant_id",
            "tenant_slug",
            "tenant_name",
        ):
            payload[field] = getattr(proxmox_object, field, None)
    return payload


def _node_item_defaults(item_data: dict[str, object]) -> dict[str, object]:
    """Normalize sparse Proxmox node payloads to the route schema."""
    name = str(item_data.get("name") or "")
    return {
        "id": item_data.get("id") or f"node/{name}",
        "name": name,
        "type": item_data.get("type") or "node",
        "ip": item_data.get("ip") or "",
        "level": item_data.get("level"),
        "local": bool(item_data.get("local") or False),
        "nodeid": int(item_data.get("nodeid") or 0),
        "online": bool(item_data.get("online") or False),
    }


def _parse_cluster_status(
    proxmox_object: ProxmoxSession,
    data: list[object],
) -> ClusterStatusSchema:
    """Normalize clustered and standalone status payloads, including PVE 9.3 identity."""

    node_list: list[ClusterNodeStatusSchema] = []
    cluster_item: dict[str, object] | None = None
    for item in data:
        item_data = item.model_dump(mode="python", by_alias=True, exclude_none=True)
        item_data["mode"] = proxmox_object.mode
        if item_data.get("type") == "node":
            node_list.append(ClusterNodeStatusSchema(**_node_item_defaults(item_data)))
        elif item_data.get("type") == "cluster":
            cluster_item = item_data

    cluster_payload = _cluster_item_defaults(
        cluster_item or {},
        cluster_name=proxmox_object.name,
        node_count=len(node_list),
        mode=proxmox_object.mode,
        proxmox_object=proxmox_object,
        cluster_uid=cluster_uid_from_status_items(data),
    )
    cluster = ClusterStatusSchema(**cluster_payload)
    cluster.node_list = node_list
    return cluster


# /proxmox/cluster/ API Endpoints
@router.get("/status", response_model=ClusterStatusSchemaList)
async def cluster_status(pxs: ProxmoxSessionsDep) -> ClusterStatusSchemaList:
    """
    ### Retrieve the status of clusters from multiple Proxmox sessions.

    **Args:**
    - **pxs (`ProxmoxSessionsDep`):** A list of Proxmox session dependencies.

    **Returns:**
    - **list (`ClusterStatusSchemaList`):** A list of dictionaries containing the status of each cluster.

    ### Example Response:
    ```json
    [
        'id': 'cluster',
        'name': 'Cluster-Name',
        'type': 'cluster',
        'mode': 'standalone',
        'nodes:' 2,
        'quorate': 1,
        'version': 1,
        'node_list': [
            {
                'id': 'node/node-name',
                'name': 'node-name',
                'type': 'node',
                'ip': '10.0.0.1',
                'level: '',
                'local': 1,
                'nodeid': 1,
                'online': 1
            },
            {
                'id': 'node/node-name2',
                'name': 'node-name2',
                'type': 'node',
                'ip': '10.0.0.2',
                'level: '',
                'local': 1,
                'nodeid': 1,
                'online': 1
            }
        ]
    ]
    ```
    """

    return ClusterStatusSchemaList(
        [
            _parse_cluster_status(
                proxmox_object=px,
                data=await get_typed_cluster_status(px),
            )
            for px in pxs
        ]
    )


ClusterStatusDep = Annotated[ClusterStatusSchemaList, Depends(cluster_status)]

# /proxmox/cluster/ API Endpoints


@router.get("/resources", response_model=ClusterResourcesList)
async def cluster_resources(
    pxs: ProxmoxSessionsDep,
    type: Annotated[
        ClusterResourcesType,
        Query(
            title="Proxmox Resource Type",
            description="Type of Proxmox resource to return (ex. 'vm' return QEMU Virtual Machines).",
        ),
    ] = None,
):
    """
    ### Fetches Proxmox cluster resources.

    This asynchronous function retrieves resources from a Proxmox cluster. It supports filtering by resource type.

    **Args:**
    - **pxs (`ProxmoxSessionsDep`):** Dependency injection for Proxmox sessions.
    - **type (`Annotated[ClusterResourcesType, Query]`):** Optional. The type of Proxmox resource to return. If not provided, all resources are returned.

    **Returns:**
    - **list:** A list of dictionaries containing the Proxmox cluster resources.
    """

    resource_type = type if isinstance(type, str) else None

    # Deduplicate resources *per cluster*, never globally.
    #
    # When multiple Proxmox endpoints are nodes of the SAME cluster, each one
    # returns the full cluster resource list, so the same VM/LXC must not be
    # submitted to NetBox twice. Those duplicates share the same cluster
    # identity (``px.name`` resolves to the cluster name), so a per-cluster set
    # collapses them correctly.
    #
    # Proxmox resource IDs (e.g. ``qemu/100``) are only unique *within* one
    # cluster. Two SEPARATE clusters can legitimately both own VMID 100, so a
    # single global ``seen`` set would silently drop the second cluster's
    # resource. Keying the dedup set by cluster identity keeps distinct clusters
    # independent while still collapsing same-cluster duplicates.
    cluster_resource_map: dict[str, list[dict]] = {}
    seen_resource_ids_by_cluster: dict[str, set[str]] = {}

    for px in pxs:
        resources = await get_typed_cluster_resources(px, resource_type=resource_type)
        cluster_name = px.name
        if cluster_name not in cluster_resource_map:
            cluster_resource_map[cluster_name] = []
            seen_resource_ids_by_cluster[cluster_name] = set()
        seen_resource_ids = seen_resource_ids_by_cluster[cluster_name]
        for resource in resources:
            resource_id: str = resource.id
            if resource_id in seen_resource_ids:
                continue
            seen_resource_ids.add(resource_id)
            resource_data = resource.model_dump(mode="python", by_alias=True, exclude_none=True)
            vm_uid = extract_guest_uid(resource)
            if vm_uid is not None:
                resource_data["uid"] = vm_uid
            else:
                resource_data.pop("uid", None)
            cluster_resource_map[cluster_name].append(resource_data)

    return [{name: items} for name, items in cluster_resource_map.items()]


ClusterResourcesDep = Annotated[ClusterResourcesList, Depends(cluster_resources)]


# Backup routines endpoint
@router.get("/backup", response_model=list[dict[str, object]])
async def cluster_backup(pxs: ProxmoxSessionsDep):
    """
    ### Retrieve backup job configurations from multiple Proxmox sessions.

    **Args:**
    - **pxs (`ProxmoxSessionsDep`):** A list of Proxmox session dependencies.

    **Returns:**
    - **list:** A list of backup job configurations from each cluster.
    """
    results = []

    for px in pxs:
        try:
            backup_jobs = await resolve_async(px.session.cluster.backup.get())
            for job in backup_jobs:
                job["cluster_name"] = px.name
                results.append(job)
        except Exception as error:
            logger.exception("Error fetching backup jobs for Proxmox cluster %s", px.name)
            results.append({"cluster_name": px.name, "error": str(error)})

    return results


@router.get(
    "/backup/stream",
    response_model=None,
    dependencies=[NETBOX_BRANCH_SCOPE_DEPENDENCY],
)
async def cluster_backup_stream(
    netbox_session: NetBoxSessionDep,
    pxs: ProxmoxSessionsDep,
):
    """Stream backup-routines sync progress and terminal status via SSE."""

    async def event_stream():
        bridge = WebSocketSSEBridge()

        async def _run_sync():
            try:
                return await sync_all_backup_routines(
                    netbox_session=netbox_session,
                    pxs=pxs,
                    bridge=bridge,
                )
            finally:
                await bridge.close()

        sync_task = asyncio.create_task(_run_sync())
        async for frame in sse_stream_generator(bridge, sync_task, "backup-routines"):
            yield frame

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
