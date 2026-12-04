"""Typed QEMU disk inventory and move routes."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from proxbox_api.constants import NODE_PATTERN
from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.routes.cloud.provision import _cloud_provision_gate
from proxbox_api.routes.cloud.qemu_templates import _endpoint_for_read
from proxbox_api.routes.intent.dispatchers.common import mapping_from_response
from proxbox_api.routes.proxmox_actions import _open_proxmox_session
from proxbox_api.services.proxmox_helpers import get_node_task_status
from proxbox_api.session.proxmox import ProxmoxSession
from proxbox_api.utils.async_compat import maybe_await

router = APIRouter()

_DISK_KEY_PATTERN = re.compile(
    r"(?P<kind>scsi|virtio|sata|ide|efidisk|tpmstate|unused)(?P<index>[0-9]+)\Z"
)
_MOVABLE_DISK_PATTERN = r"^(?:scsi|virtio|sata|ide|efidisk|tpmstate)[0-9]+$"
_STORAGE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
_POLL_INTERVAL_SECONDS = 1.0
_MAX_FAILURE_DETAIL = 512


class QemuDisk(BaseModel):
    """One parsed QEMU disk configuration entry."""

    model_config = ConfigDict(extra="forbid")

    disk: str
    volume_id: str
    storage: str
    format: Literal["raw", "qcow2"] | None = None
    size: str | None = None
    movable: bool = True
    refusal_reason: str | None = None


class QemuDiskListResponse(BaseModel):
    """Live QEMU disk inventory for one VM."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int
    node: str
    vmid: int
    template: bool
    disks: list[QemuDisk]


class QemuDiskMoveRequest(BaseModel):
    """Validated request for one Proxmox QEMU ``move_disk`` task."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int = Field(ge=1)
    node: str = Field(min_length=1, max_length=255, pattern=NODE_PATTERN)
    disk: str = Field(pattern=_MOVABLE_DISK_PATTERN)
    target_storage: str = Field(min_length=1, max_length=64, pattern=_STORAGE_PATTERN)
    format: Literal["raw", "qcow2"] | None = None
    delete_source: bool = True
    wait: bool = False
    timeout_seconds: int = Field(default=300, ge=1, le=900)


class QemuDiskMoveResponse(BaseModel):
    """Accepted or completed QEMU disk move task."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int
    node: str
    vmid: int
    disk: str
    source_storage: str
    target_storage: str
    upid: str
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


def _proxmox_error(error: Exception, *, operation: str) -> JSONResponse:
    upstream_status = _upstream_status(error)
    if upstream_status == status.HTTP_404_NOT_FOUND:
        response_status = status.HTTP_404_NOT_FOUND
    elif upstream_status is not None and 400 <= upstream_status < 500:
        response_status = status.HTTP_409_CONFLICT
    else:
        response_status = status.HTTP_502_BAD_GATEWAY
    return _error_response(
        response_status,
        f"proxmox_{operation}_failed",
        _bounded_detail(error),
        upstream_status=upstream_status,
    )


def _config_mapping(payload: object) -> dict[str, object] | None:
    value = mapping_from_response(payload)
    if not isinstance(value, Mapping):
        return None
    return {str(key): item for key, item in value.items()}


def _option_value(options: list[str], name: str) -> str | None:
    prefix = f"{name}="
    for option in options:
        normalized = option.strip()
        if normalized.lower().startswith(prefix):
            return normalized[len(prefix) :]
    return None


def _disk_format(volume_id: str, options: list[str]) -> Literal["raw", "qcow2"] | None:
    configured = (_option_value(options, "format") or "").lower()
    if configured in {"raw", "qcow2"}:
        return cast(Literal["raw", "qcow2"], configured)
    lowered = volume_id.lower()
    if lowered.endswith(".qcow2"):
        return "qcow2"
    if lowered.endswith(".raw"):
        return "raw"
    return None


def _config_flag(value: object) -> bool:
    """Interpret Proxmox integer and string configuration flags."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    return isinstance(value, str) and value.strip().lower() in {"1", "true", "yes", "on"}


def _disk_config_parts(value: object) -> tuple[str, list[str]] | None:
    """Return a data-volume identifier and options from one config value."""
    if not isinstance(value, str):
        return None
    volume_id, *options = [part.strip() for part in value.split(",")]
    if not volume_id or volume_id.lower() == "none":
        return None
    if any(option.lower() == "media=cdrom" for option in options):
        return None
    return volume_id, options


def _volume_storage(volume_id: str) -> str | None:
    """Extract a validated Proxmox storage name from a volume identifier."""
    storage, separator, volume = volume_id.partition(":")
    if not separator or not volume or re.fullmatch(_STORAGE_PATTERN, storage) is None:
        return None
    return storage


def _parse_disk(key: str, value: object, *, template: bool) -> QemuDisk | None:
    match = _DISK_KEY_PATTERN.fullmatch(key)
    if match is None:
        return None
    parts = _disk_config_parts(value)
    if parts is None:
        return None
    volume_id, options = parts
    storage = _volume_storage(volume_id)
    if storage is None:
        return None
    unused = match.group("kind") == "unused"
    refusal_reason = "template_disk" if template else "unused_disk" if unused else None
    return QemuDisk(
        disk=key,
        volume_id=volume_id,
        storage=storage,
        format=_disk_format(volume_id, options),
        size=_option_value(options, "size"),
        movable=refusal_reason is None,
        refusal_reason=refusal_reason,
    )


def _disk_inventory(payload: object) -> tuple[bool, list[QemuDisk]] | None:
    config = _config_mapping(payload)
    if config is None:
        return None
    template = _config_flag(config.get("template"))
    disks = [
        disk
        for key, value in config.items()
        if (disk := _parse_disk(key, value, template=template)) is not None
    ]
    disks.sort(key=lambda disk: disk.disk)
    return template, disks


def _task_value(task: object, name: str) -> str | None:
    if isinstance(task, Mapping):
        value = task.get(name)
    else:
        value = getattr(task, name, None)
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


async def _read_config(proxmox: ProxmoxSession, *, node: str, vmid: int) -> object:
    return await maybe_await(proxmox.session.nodes(node).qemu(vmid).config.get())


async def _close_session(proxmox: ProxmoxSession) -> None:
    try:
        await proxmox.aclose()
    except Exception:  # noqa: BLE001 - cleanup must not replace the route result
        return


@router.get("/vm/{vmid}/disks", response_model=QemuDiskListResponse)
async def list_qemu_disks(
    vmid: int,
    session: SessionDep,
    endpoint_id: Annotated[int, Query(ge=1)],
    node: Annotated[str, Query(min_length=1, max_length=255, pattern=NODE_PATTERN)],
) -> QemuDiskListResponse | JSONResponse:
    """List live data disks from one QEMU VM configuration."""

    endpoint = await _endpoint_for_read(session, endpoint_id)
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception as error:  # noqa: BLE001 - normalize the credential-bearing boundary
        return _proxmox_error(error, operation="session")
    try:
        try:
            inventory = _disk_inventory(await _read_config(proxmox, node=node, vmid=vmid))
        except Exception as error:  # noqa: BLE001 - normalize the SDK boundary
            return _proxmox_error(error, operation="config_read")
        if inventory is None:
            return _error_response(
                status.HTTP_502_BAD_GATEWAY,
                "proxmox_config_invalid",
                "Proxmox returned an invalid QEMU configuration.",
            )
        template, disks = inventory
        return QemuDiskListResponse(
            endpoint_id=endpoint_id,
            node=node,
            vmid=vmid,
            template=template,
            disks=disks,
        )
    finally:
        await _close_session(proxmox)


@router.post("/vm/{vmid}/disks/move", response_model=QemuDiskMoveResponse)
async def move_qemu_disk(
    vmid: int,
    req: QemuDiskMoveRequest,
    session: SessionDep,
) -> QemuDiskMoveResponse | JSONResponse:
    """Move one QEMU disk through the Proxmox ``move_disk`` API."""

    endpoint = await _cloud_provision_gate(session, req.endpoint_id)
    if isinstance(endpoint, JSONResponse):
        return endpoint
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception as error:  # noqa: BLE001 - normalize the credential-bearing boundary
        return _proxmox_error(error, operation="session")
    try:
        disk = await _disk_for_move(proxmox, req=req, vmid=vmid)
        if isinstance(disk, JSONResponse):
            return disk
        upid = await _start_disk_move(proxmox, req=req, vmid=vmid)
        if isinstance(upid, JSONResponse):
            return upid
        task = await _move_task_result(proxmox, req=req, upid=upid)
        if isinstance(task, JSONResponse):
            return task
        task_status, exitstatus = task
        return QemuDiskMoveResponse(
            endpoint_id=req.endpoint_id,
            node=req.node,
            vmid=vmid,
            disk=req.disk,
            source_storage=disk.storage,
            target_storage=req.target_storage,
            upid=upid,
            task_status=task_status,
            exitstatus=exitstatus,
        )
    finally:
        await _close_session(proxmox)


async def _disk_for_move(
    proxmox: ProxmoxSession,
    *,
    req: QemuDiskMoveRequest,
    vmid: int,
) -> QemuDisk | JSONResponse:
    """Read and authorize the requested live disk before the POST."""
    try:
        inventory = _disk_inventory(await _read_config(proxmox, node=req.node, vmid=vmid))
    except Exception as error:  # noqa: BLE001 - normalize the SDK boundary
        return _proxmox_error(error, operation="config_read")
    if inventory is None:
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "proxmox_config_invalid",
            "Proxmox returned an invalid QEMU configuration.",
        )
    disk = next((item for item in inventory[1] if item.disk == req.disk), None)
    refusal = _move_refusal(disk, template=inventory[0], target_storage=req.target_storage)
    if refusal is not None:
        return refusal
    assert disk is not None
    return disk


async def _start_disk_move(
    proxmox: ProxmoxSession,
    *,
    req: QemuDiskMoveRequest,
    vmid: int,
) -> str | JSONResponse:
    """Submit the single non-retried Proxmox move_disk POST."""
    payload: dict[str, object] = {
        "disk": req.disk,
        "storage": req.target_storage,
        "delete": 1 if req.delete_source else 0,
    }
    if req.format is not None:
        payload["format"] = req.format
    try:
        result = await maybe_await(
            proxmox.session.nodes(req.node).qemu(vmid).move_disk.post(**payload)
        )
    except Exception as error:  # noqa: BLE001 - POST is never retried
        return _proxmox_error(error, operation="disk_move")
    upid = _extract_upid(result)
    if upid is not None:
        return upid
    return _error_response(
        status.HTTP_502_BAD_GATEWAY,
        "proxmox_invalid_response",
        "Proxmox did not return a valid move task UPID.",
    )


async def _move_task_result(
    proxmox: ProxmoxSession,
    *,
    req: QemuDiskMoveRequest,
    upid: str,
) -> tuple[str | None, str | None] | JSONResponse:
    """Return the optional final task state for a move request."""
    if not req.wait:
        return None, None
    try:
        task_status, exitstatus = await _wait_for_task(
            proxmox,
            node=req.node,
            upid=upid,
            timeout_seconds=req.timeout_seconds,
        )
    except TimeoutError:
        return _error_response(
            status.HTTP_504_GATEWAY_TIMEOUT,
            "proxmox_task_timeout",
            "The Proxmox disk move task did not finish before the timeout.",
            upid=upid,
        )
    except Exception as error:  # noqa: BLE001 - normalize task polling failures
        return _proxmox_error(error, operation="task_status")
    if _task_succeeded(exitstatus):
        return task_status, exitstatus
    return _error_response(
        status.HTTP_502_BAD_GATEWAY,
        "proxmox_task_failed",
        "The Proxmox disk move task failed.",
        upid=upid,
        task_status=task_status,
        exitstatus=exitstatus,
    )


def _task_succeeded(exitstatus: str | None) -> bool:
    """Treat Proxmox ``OK`` and ``WARNINGS: <n>`` exit statuses as success."""
    return exitstatus in (None, "OK") or (exitstatus or "").startswith("WARNINGS")


def _move_refusal(
    disk: QemuDisk | None,
    *,
    template: bool,
    target_storage: str,
) -> JSONResponse | None:
    if disk is None:
        return _error_response(
            status.HTTP_404_NOT_FOUND,
            "qemu_disk_not_found",
            "The requested QEMU disk does not exist or is not movable.",
        )
    if template or not disk.movable:
        return _error_response(
            status.HTTP_409_CONFLICT,
            "qemu_disk_not_movable",
            "The requested QEMU disk cannot be moved.",
            refusal_reason=disk.refusal_reason or "template_disk",
        )
    if disk.storage == target_storage:
        return _error_response(
            status.HTTP_409_CONFLICT,
            "qemu_disk_already_on_target",
            "The requested QEMU disk is already on the target storage.",
        )
    return None


def _extract_upid(result: object) -> str | None:
    if isinstance(result, str):
        candidate = result
    elif isinstance(result, Mapping):
        data = result.get("data")
        candidate = data if isinstance(data, str) else None
    else:
        candidate = None
    return candidate if candidate and candidate.startswith("UPID:") else None
