"""Typed Proxmox cluster status, creation, and password-mediated join routes."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from ipaddress import IPv4Address
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.database import NestedNodeOperationRecord, ProxmoxEndpoint, get_async_sessionmaker
from proxbox_api.logger import logger
from proxbox_api.routes.cloud.nested_guest import (
    close_session,
    error_response,
    response_mapping,
    response_sequence,
)
from proxbox_api.routes.cloud.nested_operations import (
    admit_operation,
    cluster_scope,
    get_endpoint_operation,
    get_operation,
    update_operation,
)
from proxbox_api.routes.cloud.provision import _cloud_provision_gate
from proxbox_api.routes.cloud.qemu_templates import _endpoint_for_read
from proxbox_api.routes.proxmox_actions import _open_proxmox_session
from proxbox_api.services.proxmox_helpers import get_cluster_resources
from proxbox_api.session.proxmox import ProxmoxSession
from proxbox_api.utils.async_compat import maybe_await

router = APIRouter()

_CLUSTER_NAME_PATTERN = r"^[A-Za-z][A-Za-z0-9-]{0,14}$"


class ClusterNodeStatus(BaseModel):
    """One normalized node row from cluster/status."""

    model_config = ConfigDict(extra="forbid")

    name: str
    node_id: int | None = None
    address: str | None = None
    online: bool | None = None
    local: bool = False


class ClusterStatusResponse(BaseModel):
    """Normalized cluster or standalone endpoint status."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int
    cluster_name: str | None
    quorate: bool
    nodes: list[ClusterNodeStatus]
    standalone: bool
    api_version: int
    pve_version: str


class ClusterCreateRequest(BaseModel):
    """Validated cluster creation confirmation."""

    model_config = ConfigDict(extra="forbid")

    cluster_name: str = Field(pattern=_CLUSTER_NAME_PATTERN)
    link0: IPv4Address | None = None
    confirm_cluster_name: str = Field(pattern=_CLUSTER_NAME_PATTERN)

    @model_validator(mode="after")
    def confirm_name(self) -> "ClusterCreateRequest":
        if self.confirm_cluster_name != self.cluster_name:
            raise ValueError("confirm_cluster_name must equal cluster_name")
        return self


class ClusterJoinRequest(BaseModel):
    """Validated join target and peer cluster confirmation."""

    model_config = ConfigDict(extra="forbid")

    peer_endpoint_id: int = Field(ge=1)
    link0: IPv4Address | None = None
    confirm_cluster_name: str = Field(pattern=_CLUSTER_NAME_PATTERN)


class ClusterMutationResponse(BaseModel):
    """Accepted cluster mutation without credential material."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int
    cluster_name: str
    action: str
    operation_id: str | None = None
    state: Literal["running", "recovery_required"] = "running"
    task_upid: str | None = None


class ClusterOperationStatus(BaseModel):
    """Durable cluster mutation and reconciliation state."""

    model_config = ConfigDict(extra="forbid")

    operation_id: str
    endpoint_id: int
    peer_endpoint_id: int | None = None
    cluster_name: str
    kind: Literal["cluster_join", "cluster_create"]
    state: Literal["running", "recovery_required", "succeeded", "acknowledged", "failed"]
    task_upid: str | None = None
    created_at: float
    updated_at: float


class ClusterOperationAcknowledgeRequest(BaseModel):
    """Explicit confirmation for closing human-repaired recovery state."""

    model_config = ConfigDict(extra="forbid")

    confirm_operation_id: str = Field(min_length=36, max_length=36)


def _scalar(payload: object) -> object:
    root = getattr(payload, "root", payload)
    if isinstance(root, Mapping) and set(root) == {"data"}:
        return root["data"]
    if isinstance(payload, Mapping) and set(payload) == {"data"}:
        return payload["data"]
    return root


def _api_version(payload: object) -> int | None:
    try:
        value = int(_scalar(payload))
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def _cluster_rows(payload: object) -> list[dict[str, object]] | None:
    root = getattr(payload, "root", payload)
    if isinstance(root, Mapping) and isinstance(root.get("data"), list):
        root = root["data"]
    if not isinstance(root, list):
        return None
    rows = response_sequence(root)
    return rows if len(rows) == len(root) else None


def _normalized_nodes(rows: list[dict[str, object]]) -> list[ClusterNodeStatus]:
    nodes: list[ClusterNodeStatus] = []
    for row in rows:
        if row.get("type") != "node" or not isinstance(row.get("name"), str):
            continue
        node_id = row.get("nodeid")
        nodes.append(
            ClusterNodeStatus(
                name=str(row["name"]),
                node_id=node_id if isinstance(node_id, int) else None,
                address=str(row["ip"]) if row.get("ip") is not None else None,
                online=bool(row["online"]) if row.get("online") is not None else None,
                local=bool(row.get("local")),
            )
        )
    return nodes


def _cluster_name(rows: list[dict[str, object]]) -> str | None:
    for row in rows:
        if row.get("type") == "cluster" and isinstance(row.get("name"), str):
            return str(row["name"])
    return None


def _quorate(rows: list[dict[str, object]], *, standalone: bool) -> bool:
    for row in rows:
        if row.get("type") == "cluster":
            return bool(row.get("quorate"))
    return standalone


def _local_node(nodes: list[ClusterNodeStatus]) -> str | None:
    local = next((node.name for node in nodes if node.local), None)
    if local:
        return local
    return nodes[0].name if len(nodes) == 1 else None


async def _read_api_version(proxmox: ProxmoxSession) -> int | JSONResponse:
    try:
        payload = await maybe_await(proxmox.session.cluster.config.apiversion.get())
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(
            502, "cluster_api_version_failed", "Cluster API version could not be read."
        )
    value = _api_version(payload)
    if value is None:
        return error_response(
            502, "cluster_api_version_invalid", "Cluster API version was invalid."
        )
    return value


async def _read_cluster_status(
    proxmox: ProxmoxSession,
) -> tuple[list[dict[str, object]], list[ClusterNodeStatus]] | JSONResponse:
    try:
        payload = await maybe_await(proxmox.session.cluster.status.get())
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(502, "cluster_status_failed", "Cluster status could not be read.")
    rows = _cluster_rows(payload)
    if rows is None:
        return error_response(502, "cluster_status_invalid", "Cluster status was invalid.")
    nodes = _normalized_nodes(rows)
    if not nodes:
        return error_response(502, "cluster_nodes_missing", "Cluster status contained no nodes.")
    return rows, nodes


async def _read_pve_version(
    proxmox: ProxmoxSession,
    node: str,
) -> str | JSONResponse:
    try:
        payload = await maybe_await(proxmox.session.nodes(node).status.get())
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(
            502, "pve_version_failed", "The Proxmox VE version could not be read."
        )
    value = response_mapping(payload).get("pveversion")
    if not isinstance(value, str) or not value:
        return error_response(502, "pve_version_invalid", "The Proxmox VE version was invalid.")
    return value


async def _status_snapshot(
    proxmox: ProxmoxSession,
    endpoint_id: int,
) -> ClusterStatusResponse | JSONResponse:
    cluster = await _read_cluster_status(proxmox)
    if isinstance(cluster, JSONResponse):
        return cluster
    rows, nodes = cluster
    local_node = _local_node(nodes)
    if local_node is None:
        return error_response(502, "local_node_ambiguous", "The local Proxmox node was ambiguous.")
    api_version = await _read_api_version(proxmox)
    if isinstance(api_version, JSONResponse):
        return api_version
    pve_version = await _read_pve_version(proxmox, local_node)
    if isinstance(pve_version, JSONResponse):
        return pve_version
    name = _cluster_name(rows)
    standalone = name is None
    return ClusterStatusResponse(
        endpoint_id=endpoint_id,
        cluster_name=name,
        quorate=_quorate(rows, standalone=standalone),
        nodes=nodes,
        standalone=standalone,
        api_version=api_version,
        pve_version=pve_version,
    )


def _pve_major(version: str) -> int | None:
    match = re.search(r"(?:pve-manager/)?(?P<major>[0-9]+)(?:\.|/)", version)
    return int(match.group("major")) if match else None


def _totem_mapping(value: object) -> Mapping[str, object] | None:
    totem = value
    if hasattr(totem, "model_dump"):
        totem = totem.model_dump(mode="python", by_alias=True, exclude_none=True)
    return totem if isinstance(totem, Mapping) else None


def _join_node(values: Mapping[str, object]) -> Mapping[str, object] | None:
    preferred = values.get("preferred_node") or values.get("preferred-node")
    nodelist = values.get("nodelist")
    if not isinstance(nodelist, list):
        return None
    for item in nodelist:
        row = response_mapping(item)
        if row.get("name") == preferred:
            return row
    return response_mapping(nodelist[0]) if len(nodelist) == 1 else None


def _join_details(payload: object) -> tuple[str, str, str] | None:
    values = response_mapping(payload)
    totem = _totem_mapping(values.get("totem"))
    selected = _join_node(values)
    if totem is None or selected is None:
        return None
    cluster_name = totem.get("cluster_name") or totem.get("cluster-name") or totem.get("name")
    fingerprint = selected.get("pve_fp") or selected.get("pve-fp")
    address = selected.get("pve_addr") or selected.get("pve-addr")
    if not all(isinstance(item, str) and item for item in (cluster_name, fingerprint, address)):
        return None
    return str(cluster_name), str(fingerprint), str(address)


async def _joining_guest_refusal(proxmox: ProxmoxSession) -> JSONResponse | None:
    try:
        resources = await get_cluster_resources(proxmox, resource_type="vm")
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(502, "guest_inventory_failed", "Guest inventory could not be read.")
    guests = [
        row
        for row in resources
        if response_mapping(row).get("type") in {"qemu", "lxc"}
        or getattr(row, "type", None) in {"qemu", "lxc"}
    ]
    if guests:
        return error_response(
            status.HTTP_409_CONFLICT,
            "joining_node_has_guests",
            "The joining node must not contain any QEMU or LXC guests.",
            guest_count=len(guests),
        )
    return None


@router.get("/cluster/{endpoint_id}/status", response_model=ClusterStatusResponse)
async def get_cluster_status(
    endpoint_id: int,
    session: SessionDep,
) -> ClusterStatusResponse | JSONResponse:
    """Read normalized cluster and local PVE status."""
    endpoint = await _endpoint_for_read(session, endpoint_id)
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(
            502, "proxmox_session_failed", "The Proxmox session could not be opened."
        )
    try:
        return await _status_snapshot(proxmox, endpoint_id)
    finally:
        await close_session(proxmox)


@router.post("/cluster/{endpoint_id}/create", response_model=ClusterMutationResponse)
async def create_cluster(
    endpoint_id: int,
    request: ClusterCreateRequest,
    session: SessionDep,
    actor: Annotated[
        str,
        Header(alias="X-Proxbox-Actor", min_length=1, max_length=255),
    ],
) -> ClusterMutationResponse | JSONResponse:
    """Create a cluster only on a proven standalone endpoint."""
    endpoint = await _cloud_provision_gate(session, endpoint_id)
    if isinstance(endpoint, JSONResponse):
        return endpoint
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(
            502, "proxmox_session_failed", "The Proxmox session could not be opened."
        )
    try:
        snapshot = await _status_snapshot(proxmox, endpoint_id)
        if isinstance(snapshot, JSONResponse):
            return snapshot
        if not snapshot.standalone:
            return error_response(
                409, "endpoint_already_clustered", "The endpoint is already clustered."
            )
        payload: dict[str, object] = {"clustername": request.cluster_name}
        if request.link0 is not None:
            payload["link0"] = str(request.link0)
        admission = await admit_operation(
            session,
            endpoint_id=endpoint_id,
            kind="cluster_create",
            actor=actor,
            scopes=[cluster_scope(endpoint_id)],
            node=_local_node(snapshot.nodes),
            cluster_name=request.cluster_name,
        )
        if admission.operation is None:
            return _cluster_operation_conflict(admission.blocking_operation_id)
        return await _dispatch_cluster_create(
            session,
            proxmox,
            admission.operation,
            payload,
        )
    finally:
        await close_session(proxmox)


def _cluster_operation_conflict(operation_id: str | None) -> JSONResponse:
    return error_response(
        409,
        "cluster_operation_active",
        "A cluster operation already owns one of the requested endpoints.",
        operation_id=operation_id,
    )


async def _dispatch_cluster_create(
    session: SessionDep,
    proxmox: ProxmoxSession,
    operation: NestedNodeOperationRecord,
    payload: dict[str, object],
) -> ClusterMutationResponse | JSONResponse:
    try:
        result = await maybe_await(proxmox.session.cluster.config.post(**payload))
    except asyncio.CancelledError:
        await _mark_cluster_recovery_after_cancellation(operation.id, "dispatch_cancelled")
        raise
    except Exception as error:  # noqa: BLE001 - never expose credential-bearing detail
        logger.warning(
            "Cluster create failed for endpoint_id=%s (%s)",
            operation.endpoint_id,
            type(error).__name__,
        )
        await update_operation(
            session,
            operation,
            state="recovery_required",
            result_summary={"recovery_reason": "dispatch_response_lost"},
        )
        return _cluster_dispatch_failed(operation, "cluster_create_failed")
    return await _record_cluster_dispatch(session, operation, result, action="create")


async def _mark_cluster_recovery(operation_id: str, reason: str) -> None:
    async with get_async_sessionmaker()() as session:
        operation = await get_operation(session, operation_id)
        if operation is not None:
            await update_operation(
                session,
                operation,
                state="recovery_required",
                result_summary={"recovery_reason": reason},
            )


async def _mark_cluster_recovery_after_cancellation(operation_id: str, reason: str) -> None:
    task = asyncio.create_task(_mark_cluster_recovery(operation_id, reason))
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    task.result()


def _cluster_dispatch_failed(
    operation: NestedNodeOperationRecord,
    reason: str,
) -> JSONResponse:
    return error_response(
        502,
        reason,
        "The cluster request may have been accepted; reconcile the durable operation.",
        operation_id=operation.id,
        state="recovery_required",
    )


async def _record_cluster_dispatch(
    session: SessionDep,
    operation: NestedNodeOperationRecord,
    result: object,
    *,
    action: Literal["create", "join"],
) -> ClusterMutationResponse | JSONResponse:
    task_value = _scalar(result)
    if not isinstance(task_value, str) or not task_value:
        await update_operation(
            session,
            operation,
            state="recovery_required",
            result_summary={"recovery_reason": "dispatch_response_invalid"},
        )
        return _cluster_dispatch_failed(operation, f"cluster_{action}_response_invalid")
    task_upid = task_value if task_value.startswith("UPID:") else None
    if task_upid is not None:
        operation = await update_operation(session, operation, task_upid=task_upid)
    return ClusterMutationResponse(
        endpoint_id=operation.endpoint_id,
        cluster_name=str(operation.cluster_name),
        action=action,
        operation_id=operation.id,
        state="running",
        task_upid=task_upid,
    )


async def _open_join_sessions(
    joining_endpoint: ProxmoxEndpoint,
    peer_endpoint: ProxmoxEndpoint,
) -> tuple[ProxmoxSession, ProxmoxSession] | JSONResponse:
    try:
        joining = await _open_proxmox_session(joining_endpoint)
        try:
            peer = await _open_proxmox_session(peer_endpoint)
        except Exception:
            await close_session(joining)
            raise
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(
            502, "proxmox_session_failed", "A Proxmox session could not be opened."
        )
    return joining, peer


async def _validate_joining_node(
    joining: ProxmoxSession,
    endpoint_id: int,
) -> ClusterStatusResponse | JSONResponse:
    snapshot = await _status_snapshot(joining, endpoint_id)
    if isinstance(snapshot, JSONResponse):
        return snapshot
    if not snapshot.standalone:
        return error_response(
            409,
            "joining_endpoint_already_clustered",
            "The joining endpoint is already clustered.",
        )
    refusal = await _joining_guest_refusal(joining)
    return refusal or snapshot


def _compatibility_refusal(
    joining: ClusterStatusResponse,
    peer: ClusterStatusResponse,
    confirm_cluster_name: str,
) -> JSONResponse | None:
    if peer.standalone or peer.cluster_name is None:
        return error_response(409, "peer_not_clustered", "The peer endpoint is not in a cluster.")
    if confirm_cluster_name != peer.cluster_name:
        return error_response(
            409,
            "confirm_cluster_name_mismatch",
            "The confirmed name differs from the peer cluster.",
        )
    if joining.api_version != peer.api_version:
        return error_response(
            409,
            "cluster_api_version_mismatch",
            "Cluster API versions do not match.",
        )
    joining_major = _pve_major(joining.pve_version)
    peer_major = _pve_major(peer.pve_version)
    if joining_major is None or peer_major is None or joining_major != peer_major:
        return error_response(
            409,
            "pve_major_version_mismatch",
            "Proxmox VE major versions do not match.",
        )
    return None


async def _join_authority(
    peer: ProxmoxSession,
    peer_endpoint: ProxmoxEndpoint,
    peer_status: ClusterStatusResponse,
    confirm_cluster_name: str,
) -> tuple[str, str, str, str] | JSONResponse:
    try:
        join_info = await maybe_await(peer.session.cluster.config.join.get())
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(
            502,
            "peer_join_info_failed",
            "Peer join information could not be read.",
        )
    details = _join_details(join_info)
    if details is None:
        return error_response(502, "peer_join_info_invalid", "Peer join information was invalid.")
    actual_name, fingerprint, address = details
    if actual_name != peer_status.cluster_name or confirm_cluster_name != actual_name:
        return error_response(
            409,
            "peer_cluster_name_changed",
            "The peer cluster name changed during join preparation.",
        )
    try:
        password = peer_endpoint.get_decrypted_password()
    except Exception:  # noqa: BLE001 - credential errors must remain secret-free
        return error_response(
            502,
            "peer_password_read_failed",
            "The stored peer password credential could not be read.",
        )
    if not password:
        return error_response(
            409,
            "peer_password_required",
            "A stored password credential is required for cluster join; an API token alone is insufficient.",
        )
    return actual_name, fingerprint, address, password


async def _dispatch_join(
    session: SessionDep,
    joining: ProxmoxSession,
    *,
    operation: NestedNodeOperationRecord,
    authority: tuple[str, str, str, str],
    link0: IPv4Address | None,
) -> ClusterMutationResponse | JSONResponse:
    actual_name, fingerprint, address, password = authority
    payload: dict[str, object] = {
        "hostname": address,
        "fingerprint": fingerprint,
        "password": password,
    }
    if link0 is not None:
        payload["link0"] = str(link0)
    try:
        result = await maybe_await(joining.session.cluster.config.join.post(**payload))
    except asyncio.CancelledError:
        await _mark_cluster_recovery_after_cancellation(operation.id, "dispatch_cancelled")
        raise
    except Exception as error:  # noqa: BLE001 - never expose the password or upstream detail
        logger.warning(
            "Cluster join failed for endpoint_id=%s (%s)",
            operation.endpoint_id,
            type(error).__name__,
        )
        await update_operation(
            session,
            operation,
            state="recovery_required",
            result_summary={"recovery_reason": "dispatch_response_lost"},
        )
        return _cluster_dispatch_failed(operation, "cluster_join_failed")
    finally:
        password = ""
        payload.pop("password", None)
    return await _record_cluster_dispatch(session, operation, result, action="join")


@router.post("/cluster/{endpoint_id}/join", response_model=ClusterMutationResponse)
async def join_cluster(
    endpoint_id: int,
    request: ClusterJoinRequest,
    session: SessionDep,
    actor: Annotated[
        str,
        Header(alias="X-Proxbox-Actor", min_length=1, max_length=255),
    ],
) -> ClusterMutationResponse | JSONResponse:
    """Join a guest-free standalone node using the peer's stored password."""
    if request.peer_endpoint_id == endpoint_id:
        return error_response(
            409, "peer_endpoint_same_as_joining", "The peer must be a different endpoint."
        )
    joining_endpoint = await _cloud_provision_gate(session, endpoint_id)
    if isinstance(joining_endpoint, JSONResponse):
        return joining_endpoint
    peer_endpoint = await _endpoint_for_read(session, request.peer_endpoint_id)
    sessions = await _open_join_sessions(joining_endpoint, peer_endpoint)
    if isinstance(sessions, JSONResponse):
        return sessions
    joining, peer = sessions
    try:
        joining_status = await _validate_joining_node(joining, endpoint_id)
        if isinstance(joining_status, JSONResponse):
            return joining_status
        peer_status = await _status_snapshot(peer, request.peer_endpoint_id)
        if isinstance(peer_status, JSONResponse):
            return peer_status
        refusal = _compatibility_refusal(
            joining_status,
            peer_status,
            request.confirm_cluster_name,
        )
        if refusal is not None:
            return refusal
        authority = await _join_authority(
            peer,
            peer_endpoint,
            peer_status,
            request.confirm_cluster_name,
        )
        if isinstance(authority, JSONResponse):
            return authority
        admission = await admit_operation(
            session,
            endpoint_id=endpoint_id,
            peer_endpoint_id=request.peer_endpoint_id,
            kind="cluster_join",
            actor=actor,
            scopes=[
                cluster_scope(endpoint_id),
                cluster_scope(request.peer_endpoint_id),
            ],
            node=_local_node(joining_status.nodes),
            cluster_name=request.confirm_cluster_name,
        )
        if admission.operation is None:
            return _cluster_operation_conflict(admission.blocking_operation_id)
        return await _dispatch_join(
            session,
            joining,
            operation=admission.operation,
            authority=authority,
            link0=request.link0,
        )
    finally:
        await close_session(peer)
        await close_session(joining)


def _cluster_operation_response(
    operation: NestedNodeOperationRecord,
) -> ClusterOperationStatus:
    return ClusterOperationStatus(
        operation_id=operation.id,
        endpoint_id=operation.endpoint_id,
        peer_endpoint_id=operation.peer_endpoint_id,
        cluster_name=str(operation.cluster_name),
        kind=operation.kind,  # type: ignore[arg-type]
        state=operation.state,  # type: ignore[arg-type]
        task_upid=operation.task_upid,
        created_at=operation.created_at,
        updated_at=operation.updated_at,
    )


async def _operation_snapshot(
    session: SessionDep,
    endpoint_id: int,
) -> ClusterStatusResponse | JSONResponse:
    try:
        endpoint = await _endpoint_for_read(session, endpoint_id)
        proxmox = await _open_proxmox_session(endpoint)
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(502, "proxmox_session_failed", "A Proxmox session could not open.")
    try:
        return await _status_snapshot(proxmox, endpoint_id)
    finally:
        await close_session(proxmox)


async def _reconcile_create_operation(
    session: SessionDep,
    operation: NestedNodeOperationRecord,
) -> NestedNodeOperationRecord:
    snapshot = await _operation_snapshot(session, operation.endpoint_id)
    if isinstance(snapshot, JSONResponse):
        return await update_operation(session, operation, state="recovery_required")
    if snapshot.cluster_name == operation.cluster_name and snapshot.quorate:
        return await update_operation(session, operation, state="succeeded", release=True)
    if snapshot.standalone and operation.state == "running":
        return operation
    return await update_operation(session, operation, state="recovery_required")


def _join_reconciled(
    operation: NestedNodeOperationRecord,
    joining: ClusterStatusResponse,
    peer: ClusterStatusResponse,
) -> bool:
    peer_members = {node.name for node in peer.nodes}
    return bool(
        operation.node
        and operation.node in peer_members
        and peer.cluster_name == operation.cluster_name
        and peer.quorate
        and joining.cluster_name == operation.cluster_name
        and joining.quorate
    )


async def _reconcile_join_operation(
    session: SessionDep,
    operation: NestedNodeOperationRecord,
) -> NestedNodeOperationRecord:
    joining = await _operation_snapshot(session, operation.endpoint_id)
    peer = await _operation_snapshot(session, int(operation.peer_endpoint_id or 0))
    if isinstance(joining, JSONResponse) or isinstance(peer, JSONResponse):
        return await update_operation(session, operation, state="recovery_required")
    if _join_reconciled(operation, joining, peer):
        return await update_operation(session, operation, state="succeeded", release=True)
    if joining.standalone and operation.state == "running":
        return operation
    return await update_operation(session, operation, state="recovery_required")


async def _reconcile_cluster_operation(
    session: SessionDep,
    operation: NestedNodeOperationRecord,
) -> NestedNodeOperationRecord:
    if operation.state not in {"running", "recovery_required"}:
        return operation
    if operation.kind == "cluster_create":
        return await _reconcile_create_operation(session, operation)
    return await _reconcile_join_operation(session, operation)


@router.get("/cluster/operations/{operation_id}", response_model=ClusterOperationStatus)
async def get_cluster_operation(
    operation_id: str,
    session: SessionDep,
    endpoint_id: Annotated[int, Query(ge=1)],
    actor: Annotated[
        str,
        Header(alias="X-Proxbox-Actor", min_length=1, max_length=255),
    ],
) -> ClusterOperationStatus | JSONResponse:
    """Reconcile one endpoint-bound durable cluster operation."""
    gated = await _cloud_provision_gate(session, endpoint_id)
    if isinstance(gated, JSONResponse):
        return gated
    _ = actor
    operation = await get_endpoint_operation(session, operation_id, endpoint_id)
    if operation is None or operation.kind not in {"cluster_create", "cluster_join"}:
        return error_response(404, "cluster_operation_not_found", "The operation was not found.")
    operation = await _reconcile_cluster_operation(session, operation)
    return _cluster_operation_response(operation)


@router.post(
    "/cluster/operations/{operation_id}/acknowledge",
    response_model=ClusterOperationStatus,
)
async def acknowledge_cluster_operation(
    operation_id: str,
    request: ClusterOperationAcknowledgeRequest,
    session: SessionDep,
    endpoint_id: Annotated[int, Query(ge=1)],
    actor: Annotated[
        str,
        Header(alias="X-Proxbox-Actor", min_length=1, max_length=255),
    ],
) -> ClusterOperationStatus | JSONResponse:
    """Close human-repaired recovery state without making a Proxmox write."""
    gated = await _cloud_provision_gate(session, endpoint_id)
    if isinstance(gated, JSONResponse):
        return gated
    _ = actor
    if request.confirm_operation_id != operation_id:
        return error_response(
            409,
            "confirm_operation_id_mismatch",
            "confirm_operation_id must equal the operation in the route.",
        )
    operation = await get_endpoint_operation(session, operation_id, endpoint_id)
    if operation is None or operation.kind not in {"cluster_create", "cluster_join"}:
        return error_response(404, "cluster_operation_not_found", "The operation was not found.")
    if operation.state != "recovery_required":
        return error_response(
            409,
            "cluster_operation_not_recovery_required",
            "Only a recovery_required operation can be acknowledged.",
        )
    operation = await update_operation(
        session,
        operation,
        state="acknowledged",
        result_summary={"acknowledged_by": actor[:255]},
        release=True,
    )
    return _cluster_operation_response(operation)
