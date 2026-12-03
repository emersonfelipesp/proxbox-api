"""Virtual disk sync routes."""

# FastAPI Imports
import asyncio

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from proxbox_api.dependencies import (
    NetBoxSessionDep,  # NetBox Session
    ProxboxTagDep,  # Proxbox Tag
)

# NetBox compatibility wrappers
from proxbox_api.routes.proxmox.cluster import (
    ClusterResourcesDep,
    ClusterStatusDep,
)  # Cluster Status and Resources
from proxbox_api.routes.sync.branch_scope import NETBOX_BRANCH_SCOPE_DEPENDENCY
from proxbox_api.services.sync.virtual_disks import (
    create_virtual_disks as sync_virtual_disks,
)
from proxbox_api.services.sync.vm_filter import SelectionMode
from proxbox_api.services.sync.vm_helpers import parse_selected_netbox_vm_ids
from proxbox_api.session.proxmox import ProxmoxSessionsDep  # Sessions
from proxbox_api.utils.streaming import WebSocketSSEBridge, sse_stream_generator

router = APIRouter()


@router.get("/virtual-disks/create")
async def create_virtual_disks(
    netbox_session: NetBoxSessionDep,
    pxs: ProxmoxSessionsDep,
    cluster_status: ClusterStatusDep,
    cluster_resources: ClusterResourcesDep,
    tag: ProxboxTagDep,
    websocket=None,
    use_css: bool = False,
    use_websocket: bool = False,
    netbox_vm_ids: str | None = Query(
        default=None,
        title="NetBox VM IDs",
        description="Comma-separated list of NetBox VM IDs to sync. When provided, only these VMs will be synced.",
    ),
    fetch_max_concurrency: int | None = Query(
        default=None,
        title="Fetch max concurrency",
        description="Optional override for the number of concurrent Proxmox VM config fetches.",
    ),
):
    """
    Syncs virtual disks for existing Virtual Machines in NetBox.

    Resolves NetBox VMs through typed sync-state sidecars, fetches their disk
    configuration from Proxmox, and creates or updates Virtual Disk objects.
    """
    try:
        netbox_vm_id_list = parse_selected_netbox_vm_ids(netbox_vm_ids)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    result = await sync_virtual_disks(
        netbox_session=netbox_session,
        pxs=pxs,
        cluster_status=cluster_status,
        cluster_resources=cluster_resources,
        tag=tag,
        websocket=websocket,
        use_websocket=use_websocket,
        use_css=use_css,
        netbox_vm_ids=netbox_vm_id_list,
        fetch_max_concurrency=fetch_max_concurrency,
        selection_mode=SelectionMode.LENIENT,
    )
    return result


@router.get(
    "/virtual-disks/create/stream",
    response_model=None,
    dependencies=[NETBOX_BRANCH_SCOPE_DEPENDENCY],
)
async def create_virtual_disks_stream(
    netbox_session: NetBoxSessionDep,
    pxs: ProxmoxSessionsDep,
    cluster_status: ClusterStatusDep,
    cluster_resources: ClusterResourcesDep,
    tag: ProxboxTagDep,
    netbox_vm_ids: str | None = Query(
        default=None,
        title="NetBox VM IDs",
        description="Comma-separated list of NetBox VM IDs to sync. When provided, only these VMs will be synced.",
    ),
    fetch_max_concurrency: int | None = Query(
        default=None,
        title="Fetch max concurrency",
        description="Optional override for the number of concurrent Proxmox VM config fetches.",
    ),
):
    try:
        netbox_vm_id_list = parse_selected_netbox_vm_ids(netbox_vm_ids)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    async def event_stream():
        bridge = WebSocketSSEBridge()

        async def _run_sync():
            try:
                return await sync_virtual_disks(
                    netbox_session=netbox_session,
                    pxs=pxs,
                    cluster_status=cluster_status,
                    cluster_resources=cluster_resources,
                    tag=tag,
                    websocket=bridge,
                    use_websocket=True,
                    use_css=False,
                    netbox_vm_ids=netbox_vm_id_list,
                    fetch_max_concurrency=fetch_max_concurrency,
                    selection_mode=SelectionMode.LENIENT,
                )
            finally:
                await bridge.close()

        sync_task = asyncio.create_task(_run_sync())
        started_msg = (
            "Starting virtual disks synchronization."
            if not netbox_vm_id_list
            else f"Starting virtual disks synchronization for {len(netbox_vm_id_list)} VM(s)."
        )
        async for frame in sse_stream_generator(
            bridge, sync_task, "virtual-disks", started_message=started_msg
        ):
            yield frame

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/{netbox_vm_id}/virtual-disks/create/stream",
    response_model=None,
    dependencies=[NETBOX_BRANCH_SCOPE_DEPENDENCY],
)
async def create_virtual_disks_for_vm_stream(
    netbox_vm_id: int,
    netbox_session: NetBoxSessionDep,
    pxs: ProxmoxSessionsDep,
    cluster_status: ClusterStatusDep,
    cluster_resources: ClusterResourcesDep,
    tag: ProxboxTagDep,
    fetch_max_concurrency: int | None = Query(
        default=None,
        title="Fetch max concurrency",
        description="Optional override for the number of concurrent Proxmox VM config fetches.",
    ),
):
    """Sync virtual disks for a single NetBox VM identified by its primary key."""
    vm_record = await netbox_session.virtualization.virtual_machines.get(id=netbox_vm_id)
    if vm_record is None:
        raise HTTPException(
            status_code=404,
            detail=f"Virtual machine id={netbox_vm_id} was not found in NetBox.",
        )

    async def event_stream():
        bridge = WebSocketSSEBridge()

        async def _run_sync():
            try:
                return await sync_virtual_disks(
                    netbox_session=netbox_session,
                    pxs=pxs,
                    cluster_status=cluster_status,
                    cluster_resources=cluster_resources,
                    tag=tag,
                    websocket=bridge,
                    use_websocket=True,
                    use_css=False,
                    netbox_vm_id=netbox_vm_id,
                    fetch_max_concurrency=fetch_max_concurrency,
                    selection_mode=SelectionMode.STRICT,
                )
            finally:
                await bridge.close()

        sync_task = asyncio.create_task(_run_sync())
        async for frame in sse_stream_generator(
            bridge,
            sync_task,
            "virtual-disks",
            started_message=f"Starting virtual disks sync for VM id={netbox_vm_id}.",
        ):
            yield frame

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
