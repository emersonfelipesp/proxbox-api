"""Typed Proxmox node network inspection and bridge VLAN-aware writes."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Annotated

from fastapi import APIRouter, Path, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from proxbox_api.constants import NODE_PATTERN
from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.routes.cloud.provision import _cloud_provision_gate
from proxbox_api.routes.cloud.qemu_templates import _endpoint_for_read
from proxbox_api.routes.proxmox_actions import _open_proxmox_session
from proxbox_api.services.proxmox_helpers import get_node_task_status
from proxbox_api.session.proxmox import ProxmoxSession
from proxbox_api.utils.async_compat import maybe_await

router = APIRouter()

_IFACE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,19}$"
_VLAN_TOKEN = re.compile(r"(?P<first>[0-9]{1,4})(?:-(?P<last>[0-9]{1,4}))?\Z")
_MAX_FAILURE_DETAIL = 512
_MAX_NETWORK_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_PENDING_DIFF_BYTES = 64 * 1024
_POLL_INTERVAL_SECONDS = 1.0
_PENDING_FIELD_NAMES = {
    "bridge-vlan-aware": "bridge_vlan_aware",
    "bridge-vids": "bridge_vids",
}
_IFACE_DECLARATION = re.compile(r"^iface\s+(?P<iface>\S+)\s+inet\s+\S+")


class NodeNetworkInterface(BaseModel):
    """One normalized Proxmox node network interface."""

    model_config = ConfigDict(extra="forbid")

    iface: str
    type: str
    active: bool | None = None
    bridge_ports: str | None = None
    bridge_vlan_aware: bool | None = None
    bridge_vids: str | None = None
    autostart: bool | None = None
    cidr: str | None = None
    comments: str | None = None


class PendingNetworkChange(BaseModel):
    """A staged network change that Proxmox reported for one interface."""

    model_config = ConfigDict(extra="forbid")

    iface: str
    fields: list[str]


class NodeNetworkResponse(BaseModel):
    """Live node network inventory and explicit staged changes."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int
    node: str
    interfaces: list[NodeNetworkInterface]
    pending: list[PendingNetworkChange]
    pending_diff: str | None = Field(default=None, max_length=_MAX_PENDING_DIFF_BYTES)
    has_pending: bool
    pending_diff_truncated: bool = False


class NodeNetworkPendingRevertResponse(BaseModel):
    """Result of discarding the staged Proxmox node network configuration."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int
    node: str
    discarded_diff: str | None = Field(default=None, max_length=_MAX_PENDING_DIFF_BYTES)
    had_pending: bool
    pending_diff_truncated: bool = False


class NodeNetworkVlanAwareRequest(BaseModel):
    """Validated bridge VLAN-aware change request."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int = Field(ge=1)
    vlan_aware: bool
    bridge_vids: str | None = None
    apply: bool = True
    wait: bool = False
    timeout_seconds: int = Field(default=300, ge=1, le=300)
    allow_other_pending: bool = False

    @field_validator("bridge_vids")
    @classmethod
    def validate_bridge_vids(cls, value: str | None) -> str | None:
        """Validate and normalize a Proxmox VLAN identifier or range list."""
        if value is None:
            return None
        tokens = value.split()
        if not tokens:
            raise ValueError("bridge_vids must contain a VLAN identifier or range")
        for token in tokens:
            match = _VLAN_TOKEN.fullmatch(token)
            if match is None:
                raise ValueError("bridge_vids must be a space-separated VLAN ID or range list")
            first = int(match.group("first"))
            last = int(match.group("last") or first)
            if not 2 <= first <= last <= 4094:
                raise ValueError("bridge_vids entries must be ordered and between 2 and 4094")
        return " ".join(tokens)


class NodeNetworkVlanAwareResponse(BaseModel):
    """Result of one bridge VLAN-aware change request."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int
    node: str
    iface: str
    before: NodeNetworkInterface
    after: NodeNetworkInterface
    changed: bool
    applied: bool
    staged_only_applied: bool = False
    upid: str | None = None
    task_status: str | None = None
    exitstatus: str | None = None


def _bounded_detail(error: object) -> str:
    detail = str(error).replace("\r", " ").replace("\n", " ")[:_MAX_FAILURE_DETAIL].strip()
    return detail or "The Proxmox request failed."


def _error_response(status_code: int, reason: str, message: str, **details: object) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"reason": reason, "message": message, **details},
    )


def _upstream_status(error: Exception) -> int | None:
    for name in ("status_code", "status"):
        value = getattr(error, name, None)
        if isinstance(value, int) and 400 <= value <= 599:
            return value
    return None


def _proxmox_error(error: Exception, *, operation: str, node: str) -> JSONResponse:
    upstream_status = _upstream_status(error)
    if upstream_status == status.HTTP_403_FORBIDDEN:
        return _error_response(
            status.HTTP_403_FORBIDDEN,
            "proxmox_permission_denied",
            f"Proxmox requires Sys.Modify on /nodes/{node} for this operation.",
            upstream_status=upstream_status,
            upstream_detail=_bounded_detail(error),
        )
    response_status = (
        upstream_status if upstream_status in {400, 404, 409} else status.HTTP_502_BAD_GATEWAY
    )
    return _error_response(
        response_status,
        f"proxmox_{operation}_failed",
        "The Proxmox network request failed.",
        upstream_status=upstream_status,
        upstream_detail=_bounded_detail(error),
    )


def _network_rows(payload: object) -> list[Mapping[str, object]] | None:
    value = payload.get("data") if isinstance(payload, Mapping) else payload
    if not isinstance(value, list):
        return None
    return [row for row in value if isinstance(row, Mapping)]


def _bool_value(value: object) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return None


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _interface(row: Mapping[str, object]) -> NodeNetworkInterface | None:
    iface = row.get("iface")
    interface_type = row.get("type")
    if not isinstance(iface, str) or not isinstance(interface_type, str):
        return None
    return NodeNetworkInterface(
        iface=iface,
        type=interface_type,
        active=_bool_value(row.get("active")),
        bridge_ports=_optional_string(row.get("bridge_ports")),
        bridge_vlan_aware=_bool_value(row.get("bridge_vlan_aware")),
        bridge_vids=_optional_string(row.get("bridge_vids")),
        autostart=_bool_value(row.get("autostart")),
        cidr=_optional_string(row.get("cidr")),
        comments=_optional_string(row.get("comments")),
    )


def _pending_diff(attributes: object) -> str | None:
    if not isinstance(attributes, Mapping):
        return None
    value = attributes.get("changes")
    return value if isinstance(value, str) and value else None


def _exposed_diff(value: str | None) -> tuple[str | None, bool]:
    if value is None:
        return None, False
    encoded = value.encode("utf-8")
    if len(encoded) <= _MAX_PENDING_DIFF_BYTES:
        return value, False
    return encoded[:_MAX_PENDING_DIFF_BYTES].decode("utf-8", errors="ignore"), True


def _changed_diff_line(line: str) -> tuple[str, str] | None:
    if not line or line[0] not in "+-" or line.startswith(("+++", "---")):
        return None
    return line[0], line[1:]


def _pending_field(content: str) -> str | None:
    stripped = content.strip()
    if not stripped:
        return None
    key = stripped.split(maxsplit=1)[0]
    return _PENDING_FIELD_NAMES.get(key, key.replace("-", "_"))


def _pending_changes(diff: str | None) -> list[PendingNetworkChange]:
    fields_by_iface: dict[str, set[str]] = {}
    current_iface = "*"
    for line in (diff or "").splitlines():
        if line.startswith("@@"):
            current_iface = "*"
        content = line[1:] if line.startswith((" ", "+", "-")) else line
        declaration = _IFACE_DECLARATION.match(content.strip())
        if declaration is not None:
            current_iface = declaration.group("iface")
        changed = _changed_diff_line(line)
        if changed is None:
            continue
        field = "iface" if declaration is not None else _pending_field(changed[1])
        if field is not None:
            fields_by_iface.setdefault(current_iface, set()).add(field)
    return [
        PendingNetworkChange(iface=iface, fields=sorted(fields))
        for iface, fields in sorted(fields_by_iface.items())
    ]


async def _read_network(proxmox: ProxmoxSession, node: str) -> object:
    return await maybe_await(
        proxmox.session.nodes(node).network.get_envelope_bounded(_MAX_NETWORK_RESPONSE_BYTES)
    )


async def _close_session(proxmox: ProxmoxSession) -> None:
    try:
        await proxmox.aclose()
    except Exception:  # noqa: BLE001 - cleanup must not replace the route result
        return


def _inventory(
    payload: object,
) -> (
    tuple[
        list[NodeNetworkInterface],
        list[PendingNetworkChange],
        str | None,
        bool,
    ]
    | None
):
    data = getattr(payload, "data", payload)
    rows = _network_rows(data)
    if rows is None:
        return None
    interfaces = [item for row in rows if (item := _interface(row)) is not None]
    interfaces.sort(key=lambda item: item.iface)
    diff = _pending_diff(getattr(payload, "attributes", None))
    exposed_diff, truncated = _exposed_diff(diff)
    return interfaces, _pending_changes(diff), exposed_diff, truncated


def _find_interface(
    interfaces: list[NodeNetworkInterface],
    iface: str,
) -> NodeNetworkInterface | None:
    return next((item for item in interfaces if item.iface == iface), None)


def _update_payload(
    current: NodeNetworkInterface,
    request: NodeNetworkVlanAwareRequest,
) -> dict[str, object]:
    payload: dict[str, object] = {"type": "bridge"}
    if bool(current.bridge_vlan_aware) != request.vlan_aware:
        payload["bridge_vlan_aware"] = request.vlan_aware
    if request.bridge_vids is not None and current.bridge_vids != request.bridge_vids:
        payload["bridge_vids"] = request.bridge_vids
    return payload


def _project_after(
    current: NodeNetworkInterface,
    request: NodeNetworkVlanAwareRequest,
) -> NodeNetworkInterface:
    changes: dict[str, object] = {"bridge_vlan_aware": request.vlan_aware}
    if request.bridge_vids is not None:
        changes["bridge_vids"] = request.bridge_vids
    return current.model_copy(update=changes)


def _extract_upid(result: object) -> str | None:
    if isinstance(result, str):
        candidate = result
    elif isinstance(result, Mapping):
        candidate = result.get("data")
    else:
        candidate = None
    return candidate if isinstance(candidate, str) and candidate.startswith("UPID:") else None


def _task_value(task: object, name: str) -> str | None:
    value = task.get(name) if isinstance(task, Mapping) else getattr(task, name, None)
    return str(value) if value is not None else None


async def _wait_for_task(
    proxmox: ProxmoxSession,
    *,
    node: str,
    upid: str,
    timeout_seconds: int,
) -> tuple[str, str | None]:
    async def poll() -> tuple[str, str | None]:
        while True:
            task = await get_node_task_status(proxmox, node, upid)
            task_status = _task_value(task, "status") or "unknown"
            exitstatus = _task_value(task, "exitstatus")
            if task_status == "stopped":
                return task_status, exitstatus
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)

    return await asyncio.wait_for(poll(), timeout=float(timeout_seconds))


@router.get("/nodes/{node}/network", response_model=NodeNetworkResponse)
async def list_node_network(
    node: Annotated[str, Path(min_length=1, max_length=255, pattern=NODE_PATTERN)],
    session: SessionDep,
    endpoint_id: Annotated[int, Query(ge=1)],
) -> NodeNetworkResponse | JSONResponse:
    """List one node's network interfaces and explicit staged changes."""
    endpoint = await _endpoint_for_read(session, endpoint_id)
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception as error:  # noqa: BLE001 - normalize the credential-bearing boundary
        return _proxmox_error(error, operation="session", node=node)
    try:
        try:
            inventory = _inventory(await _read_network(proxmox, node))
        except Exception as error:  # noqa: BLE001 - normalize the SDK boundary
            return _proxmox_error(error, operation="network_read", node=node)
        if inventory is None:
            return _error_response(
                status.HTTP_502_BAD_GATEWAY,
                "proxmox_network_invalid",
                "Proxmox returned an invalid node network response.",
            )
        interfaces, pending, pending_diff, pending_diff_truncated = inventory
        return NodeNetworkResponse(
            endpoint_id=endpoint_id,
            node=node,
            interfaces=interfaces,
            pending=pending,
            pending_diff=pending_diff,
            has_pending=pending_diff is not None,
            pending_diff_truncated=pending_diff_truncated,
        )
    finally:
        await _close_session(proxmox)


@router.delete(
    "/nodes/{node}/network/pending",
    response_model=NodeNetworkPendingRevertResponse,
)
async def revert_pending_node_network(
    node: Annotated[str, Path(min_length=1, max_length=255, pattern=NODE_PATTERN)],
    session: SessionDep,
    endpoint_id: Annotated[int, Query(ge=1)],
) -> NodeNetworkPendingRevertResponse | JSONResponse:
    """Discard the staged Proxmox node network configuration."""
    endpoint = await _cloud_provision_gate(session, endpoint_id)
    if isinstance(endpoint, JSONResponse):
        return endpoint
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception as error:  # noqa: BLE001 - normalize the credential-bearing boundary
        return _proxmox_error(error, operation="session", node=node)
    try:
        return await _revert_pending_with_session(
            proxmox,
            node=node,
            endpoint_id=endpoint_id,
        )
    finally:
        await _close_session(proxmox)


@router.post(
    "/nodes/{node}/network/{iface}/vlan-aware",
    response_model=NodeNetworkVlanAwareResponse,
)
async def set_node_bridge_vlan_aware(
    node: Annotated[str, Path(min_length=1, max_length=255, pattern=NODE_PATTERN)],
    iface: Annotated[str, Path(min_length=2, max_length=20, pattern=_IFACE_PATTERN)],
    request: NodeNetworkVlanAwareRequest,
    session: SessionDep,
) -> NodeNetworkVlanAwareResponse | JSONResponse:
    """Stage and optionally apply one bridge VLAN-aware setting."""
    endpoint = await _cloud_provision_gate(session, request.endpoint_id)
    if isinstance(endpoint, JSONResponse):
        return endpoint
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception as error:  # noqa: BLE001 - normalize the credential-bearing boundary
        return _proxmox_error(error, operation="session", node=node)
    try:
        return await _set_vlan_aware_with_session(
            proxmox,
            node=node,
            iface=iface,
            request=request,
        )
    finally:
        await _close_session(proxmox)


async def _set_vlan_aware_with_session(
    proxmox: ProxmoxSession,
    *,
    node: str,
    iface: str,
    request: NodeNetworkVlanAwareRequest,
) -> NodeNetworkVlanAwareResponse | JSONResponse:
    try:
        inventory = _inventory(await _read_network(proxmox, node))
    except Exception as error:  # noqa: BLE001 - normalize the SDK boundary
        return _proxmox_error(error, operation="network_read", node=node)
    if inventory is None:
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "proxmox_network_invalid",
            "Proxmox returned an invalid node network response.",
        )
    interfaces, pending, _pending_diff_value, _pending_diff_truncated = inventory
    current = _find_interface(interfaces, iface)
    refusal = _interface_refusal(current, iface=iface)
    if refusal is not None:
        return refusal
    assert current is not None
    payload = _update_payload(current, request)
    pending_refusal = _pending_refusal(pending, request=request, iface=iface)
    if pending_refusal is not None:
        return pending_refusal
    target_staged = _target_has_pending(pending, iface)
    if len(payload) == 1:
        if request.apply and target_staged:
            return await _apply_and_respond(
                proxmox,
                node=node,
                iface=iface,
                request=request,
                before=current,
                after=current,
                staged_only_applied=True,
            )
        return _change_response(current, current, request=request, node=node, iface=iface)
    update_error = await _stage_update(proxmox, node=node, iface=iface, payload=payload)
    if update_error is not None:
        return update_error
    after = _project_after(current, request)
    return await _apply_and_respond(
        proxmox,
        node=node,
        iface=iface,
        request=request,
        before=current,
        after=after,
    )


def _interface_refusal(
    interface: NodeNetworkInterface | None,
    *,
    iface: str,
) -> JSONResponse | None:
    if interface is None:
        return _error_response(
            status.HTTP_404_NOT_FOUND,
            "network_interface_not_found",
            "The requested network interface does not exist.",
            iface=iface,
        )
    if interface.type != "bridge":
        return _error_response(
            status.HTTP_409_CONFLICT,
            "network_interface_not_bridge",
            "The requested network interface is not a Linux bridge.",
            iface=iface,
            interface_type=interface.type,
        )
    return None


def _pending_refusal(
    pending: list[PendingNetworkChange],
    *,
    request: NodeNetworkVlanAwareRequest,
    iface: str,
) -> JSONResponse | None:
    related_fields = {"bridge_vlan_aware", "bridge_vids"}
    unrelated = sorted(
        {
            item.iface
            for item in pending
            if item.iface != iface or not set(item.fields).issubset(related_fields)
        }
    )
    if request.apply and unrelated and not request.allow_other_pending:
        return _error_response(
            status.HTTP_409_CONFLICT,
            "other_pending_network_changes",
            "Other staged network changes must be reviewed before apply.",
            pending_ifaces=unrelated,
        )
    return None


def _target_has_pending(pending: list[PendingNetworkChange], iface: str) -> bool:
    return any(item.iface == iface for item in pending)


async def _stage_update(
    proxmox: ProxmoxSession,
    *,
    node: str,
    iface: str,
    payload: dict[str, object],
) -> JSONResponse | None:
    try:
        await maybe_await(proxmox.session.nodes(node).network(iface).put(**payload))
    except Exception as error:  # noqa: BLE001 - PUT is never retried
        return _proxmox_error(error, operation="network_update", node=node)
    return None


async def _revert_pending_with_session(
    proxmox: ProxmoxSession,
    *,
    node: str,
    endpoint_id: int,
) -> NodeNetworkPendingRevertResponse | JSONResponse:
    try:
        inventory = _inventory(await _read_network(proxmox, node))
    except Exception as error:  # noqa: BLE001 - normalize the SDK boundary
        return _proxmox_error(error, operation="network_read", node=node)
    if inventory is None:
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "proxmox_network_invalid",
            "Proxmox returned an invalid node network response.",
        )
    _interfaces, _pending, pending_diff, pending_diff_truncated = inventory
    try:
        await maybe_await(proxmox.session.nodes(node).network.delete())
    except Exception as error:  # noqa: BLE001 - DELETE is never retried
        return _proxmox_error(error, operation="network_revert", node=node)
    return NodeNetworkPendingRevertResponse(
        endpoint_id=endpoint_id,
        node=node,
        discarded_diff=pending_diff,
        had_pending=pending_diff is not None,
        pending_diff_truncated=pending_diff_truncated,
    )


def _change_response(
    before: NodeNetworkInterface,
    after: NodeNetworkInterface,
    *,
    request: NodeNetworkVlanAwareRequest,
    node: str,
    iface: str,
    applied: bool = False,
    staged_only_applied: bool = False,
    upid: str | None = None,
    task_status: str | None = None,
    exitstatus: str | None = None,
) -> NodeNetworkVlanAwareResponse:
    return NodeNetworkVlanAwareResponse(
        endpoint_id=request.endpoint_id,
        node=node,
        iface=iface,
        before=before,
        after=after,
        changed=before != after,
        applied=applied,
        staged_only_applied=staged_only_applied,
        upid=upid,
        task_status=task_status,
        exitstatus=exitstatus,
    )


async def _apply_and_respond(
    proxmox: ProxmoxSession,
    *,
    node: str,
    iface: str,
    request: NodeNetworkVlanAwareRequest,
    before: NodeNetworkInterface,
    after: NodeNetworkInterface,
    staged_only_applied: bool = False,
) -> NodeNetworkVlanAwareResponse | JSONResponse:
    if not request.apply:
        return _change_response(before, after, request=request, node=node, iface=iface)
    try:
        result = await maybe_await(proxmox.session.nodes(node).network.put())
    except Exception as error:  # noqa: BLE001 - apply PUT is never retried
        return _proxmox_error(error, operation="network_apply", node=node)
    upid = _extract_upid(result)
    if upid is None:
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "proxmox_invalid_response",
            "Proxmox did not return a valid network apply task UPID.",
        )
    task = await _optional_task_result(
        proxmox,
        node=node,
        upid=upid,
        request=request,
    )
    if isinstance(task, JSONResponse):
        return task
    task_status, exitstatus = task
    return _change_response(
        before,
        after,
        request=request,
        node=node,
        iface=iface,
        applied=True,
        staged_only_applied=staged_only_applied,
        upid=upid,
        task_status=task_status,
        exitstatus=exitstatus,
    )


async def _optional_task_result(
    proxmox: ProxmoxSession,
    *,
    node: str,
    upid: str,
    request: NodeNetworkVlanAwareRequest,
) -> tuple[str | None, str | None] | JSONResponse:
    if not request.wait:
        return None, None
    try:
        task_status, exitstatus = await _wait_for_task(
            proxmox,
            node=node,
            upid=upid,
            timeout_seconds=request.timeout_seconds,
        )
    except TimeoutError:
        return _error_response(
            status.HTTP_504_GATEWAY_TIMEOUT,
            "proxmox_task_timeout",
            "The Proxmox network apply task did not finish before the timeout.",
            upid=upid,
        )
    except Exception as error:  # noqa: BLE001 - normalize task polling failures
        return _proxmox_error(error, operation="task_status", node=node)
    if exitstatus in (None, "OK") or (exitstatus or "").startswith("WARNINGS"):
        return task_status, exitstatus
    return _error_response(
        status.HTTP_502_BAD_GATEWAY,
        "proxmox_task_failed",
        "The Proxmox network apply task failed.",
        upid=upid,
        task_status=task_status,
        exitstatus=exitstatus,
    )
