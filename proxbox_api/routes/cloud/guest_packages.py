"""Bounded QEMU guest package inspection and tracked Debian upgrades."""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from proxbox_api.constants import NODE_PATTERN
from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.database import NestedNodeOperationRecord, get_async_sessionmaker
from proxbox_api.routes.cloud.nested_guest import (
    GuestExecResult,
    close_session,
    error_response,
    guest_agent_get,
    guest_exec_status,
    is_debian_family,
    poll_guest_pid,
    read_guest_file,
    require_agent_ping,
    require_running,
    resolve_qemu_node,
    run_guest_argv,
    start_guest_argv,
)
from proxbox_api.routes.cloud.nested_operations import (
    admit_operation,
    get_endpoint_operation,
    get_operation,
    guest_scope,
    update_operation,
)
from proxbox_api.routes.cloud.provision import _cloud_provision_gate
from proxbox_api.routes.cloud.qemu_templates import _endpoint_for_read
from proxbox_api.routes.proxmox_actions import _open_proxmox_session
from proxbox_api.services.image_factory.logs import scrub_text
from proxbox_api.session.proxmox import ProxmoxSession

router = APIRouter()

_VERSIONS_ARGV = ["pveversion", "--verbose"]
_APT_UPDATE_ARGV = ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "update"]
_APT_UPGRADE_ARGV = [
    "env",
    "DEBIAN_FRONTEND=noninteractive",
    "apt-get",
    "--yes",
    "--option",
    "Dpkg::Options::=--force-confold",
    "dist-upgrade",
]
_REBOOT_REQUIRED_PATH = "/var/run/reboot-required"
_MAX_VERSION_OUTPUT_BYTES = 65_536
_MAX_OUTPUT_TAIL_BYTES = 16_384
_MAX_VERSION_ROWS = 256
GUEST_UPGRADE_OBSERVATION_TIMEOUT_SECONDS = 2 * 60 * 60


class GuestPackageVersion(BaseModel):
    """One parsed package/version row from pveversion."""

    model_config = ConfigDict(extra="forbid")

    name: str
    version: str


class GuestPackageVersionsResponse(BaseModel):
    """Bounded pveversion inventory."""

    model_config = ConfigDict(extra="forbid")

    vmid: int
    node: str
    packages: list[GuestPackageVersion]


class GuestPackageUpgradeRequest(BaseModel):
    """Explicit VMID confirmation for a package upgrade."""

    model_config = ConfigDict(extra="forbid")

    confirm_vmid: int = Field(ge=100, le=999_999_999)


class GuestPackageUpgradeAccepted(BaseModel):
    """Accepted tracked upgrade operation."""

    model_config = ConfigDict(extra="forbid")

    operation_id: str
    vmid: int
    state: Literal["running"] = "running"


class GuestPackageUpgradeStatus(BaseModel):
    """Current bounded state of one tracked guest package upgrade."""

    model_config = ConfigDict(extra="forbid")

    operation_id: str
    vmid: int
    node: str
    state: Literal["running", "recovery_required", "succeeded", "failed"]
    exit_code: int | None = None
    output_tail: str = ""
    reboot_required: bool | None = None


_background_tasks: set[asyncio.Task[None]] = set()
_operation_tasks: dict[str, asyncio.Task[None]] = {}


def _bounded_tail(value: str, limit: int = _MAX_OUTPUT_TAIL_BYTES) -> str:
    """Return a UTF-8-safe redacted byte tail."""
    safe = scrub_text(value)
    encoded = safe.encode("utf-8", errors="replace")
    return encoded[-limit:].decode("utf-8", errors="replace")


def parse_pve_versions(output: str) -> list[GuestPackageVersion]:
    """Parse bounded name/version rows from fixed pveversion output."""
    bounded = output.encode("utf-8", errors="replace")[:_MAX_VERSION_OUTPUT_BYTES]
    text = bounded.decode("utf-8", errors="replace")
    rows: list[GuestPackageVersion] = []
    for line in text.splitlines()[:_MAX_VERSION_ROWS]:
        name, separator, version = line.partition(":")
        if not separator or not name.strip() or not version.strip():
            continue
        rows.append(GuestPackageVersion(name=name.strip(), version=version.strip()))
    return rows


async def _require_debian_guest(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
) -> JSONResponse | None:
    refusal = await require_running(proxmox, node=node, vmid=vmid)
    if refusal is not None:
        return refusal
    refusal = await require_agent_ping(proxmox, node=node, vmid=vmid)
    if refusal is not None:
        return refusal
    try:
        osinfo = await guest_agent_get(proxmox, node=node, vmid=vmid, command="get-osinfo")
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(409, "guest_os_query_failed", "The guest OS could not be identified.")
    if not is_debian_family(osinfo):
        return error_response(
            409,
            "guest_os_not_debian_family",
            "Package operations require a Debian-family guest.",
        )
    return None


def _appended_output(operation: NestedNodeOperationRecord, result: GuestExecResult) -> str:
    return _bounded_tail("\n".join((operation.output_tail, result.stdout, result.stderr)))


async def _detect_reboot_required(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
) -> bool:
    try:
        await read_guest_file(
            proxmox,
            node=node,
            vmid=vmid,
            path=_REBOOT_REQUIRED_PATH,
        )
    except Exception:  # noqa: BLE001 - a missing marker is the expected false case
        return False
    return True


async def _load_persisted_operation(operation_id: str) -> NestedNodeOperationRecord:
    async with get_async_sessionmaker()() as session:
        operation = await get_operation(session, operation_id)
        if operation is None:
            raise RuntimeError("upgrade_operation_missing")
        return operation


async def _persist_upgrade_step(
    operation_id: str,
    *,
    pid: int,
    stage: str,
) -> NestedNodeOperationRecord:
    async with get_async_sessionmaker()() as session:
        operation = await get_operation(session, operation_id)
        if operation is None:
            raise RuntimeError("upgrade_operation_missing")
        return await update_operation(
            session,
            operation,
            state="running",
            guest_pid=pid,
            result_summary={"stage": stage},
        )


async def _persist_upgrade_result(
    operation_id: str,
    result: GuestExecResult,
    *,
    terminal: bool,
) -> NestedNodeOperationRecord:
    async with get_async_sessionmaker()() as session:
        operation = await get_operation(session, operation_id)
        if operation is None:
            raise RuntimeError("upgrade_operation_missing")
        if result.exit_code is None:
            summary = dict(operation.result_summary)
            summary["recovery_reason"] = "guest_exit_code_invalid"
            return await update_operation(
                session,
                operation,
                state="recovery_required",
                output_tail=_appended_output(operation, result),
                result_summary=summary,
            )
        success = result.exit_code == 0
        return await update_operation(
            session,
            operation,
            state=("succeeded" if success else "failed") if terminal else "running",
            clear_guest_pid=True,
            exit_code=result.exit_code,
            output_tail=_appended_output(operation, result),
            release=terminal,
        )


async def _persist_upgrade_recovery(operation_id: str, reason: str) -> None:
    async with get_async_sessionmaker()() as session:
        operation = await get_operation(session, operation_id)
        if operation is None:
            return
        summary = dict(operation.result_summary)
        summary["recovery_reason"] = reason
        await update_operation(
            session,
            operation,
            state="recovery_required",
            result_summary=summary,
        )


async def _persist_upgrade_recovery_after_cancellation(operation_id: str, reason: str) -> None:
    task = asyncio.create_task(_persist_upgrade_recovery(operation_id, reason))
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    task.result()


async def _persist_reboot_required(operation_id: str, required: bool) -> None:
    async with get_async_sessionmaker()() as session:
        operation = await get_operation(session, operation_id)
        if operation is not None:
            await update_operation(session, operation, reboot_required=required)


async def _run_upgrade(proxmox: ProxmoxSession, operation_id: str) -> None:
    try:
        operation = await _load_persisted_operation(operation_id)
        steps = (("apt_update", _APT_UPDATE_ARGV), ("dist_upgrade", _APT_UPGRADE_ARGV))
        for stage, argv in steps:
            pid = await start_guest_argv(
                proxmox,
                node=operation.node,
                vmid=operation.vmid,
                argv=list(argv),
            )
            operation = await _persist_upgrade_step(operation_id, pid=pid, stage=stage)
            result = await poll_guest_pid(
                proxmox,
                node=str(operation.node),
                vmid=int(operation.vmid or 0),
                pid=pid,
                timeout_seconds=GUEST_UPGRADE_OBSERVATION_TIMEOUT_SECONDS,
            )
            terminal = result.exit_code != 0 or stage == "dist_upgrade"
            operation = await _persist_upgrade_result(operation_id, result, terminal=terminal)
            if result.exit_code != 0:
                return
        required = await _detect_reboot_required(
            proxmox,
            node=str(operation.node),
            vmid=int(operation.vmid or 0),
        )
        await _persist_reboot_required(operation_id, required)
    except asyncio.CancelledError:
        await _persist_upgrade_recovery_after_cancellation(operation_id, "observation_cancelled")
        raise
    except TimeoutError:
        await _persist_upgrade_recovery(operation_id, "observation_timeout")
    except Exception:  # noqa: BLE001 - uncertain agent failures require later reconciliation
        await _persist_upgrade_recovery(operation_id, "agent_observation_unavailable")
    finally:
        await close_session(proxmox)


def _track_upgrade(proxmox: ProxmoxSession, operation_id: str) -> None:
    task = asyncio.create_task(_run_upgrade(proxmox, operation_id))
    _background_tasks.add(task)
    _operation_tasks[operation_id] = task
    task.add_done_callback(_background_tasks.discard)
    task.add_done_callback(lambda _task: _operation_tasks.pop(operation_id, None))


@router.get("/vm/{vmid}/guest/packages/versions", response_model=GuestPackageVersionsResponse)
async def get_guest_package_versions(
    vmid: int,
    session: SessionDep,
    endpoint_id: Annotated[int, Query(ge=1)],
    node: Annotated[
        str | None,
        Query(min_length=1, max_length=255, pattern=NODE_PATTERN),
    ] = None,
) -> GuestPackageVersionsResponse | JSONResponse:
    """Run fixed pveversion argv and return bounded parsed package rows."""
    endpoint = await _endpoint_for_read(session, endpoint_id)
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(
            502, "proxmox_session_failed", "The Proxmox session could not be opened."
        )
    try:
        resolved = await resolve_qemu_node(proxmox, vmid, node)
        if isinstance(resolved, JSONResponse):
            return resolved
        refusal = await _require_debian_guest(proxmox, node=resolved, vmid=vmid)
        if refusal is not None:
            return refusal
        try:
            result = await run_guest_argv(
                proxmox,
                node=resolved,
                vmid=vmid,
                argv=list(_VERSIONS_ARGV),
                timeout_seconds=30.0,
            )
        except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
            return error_response(502, "pveversion_failed", "pveversion could not be executed.")
        if result.exit_code != 0:
            return error_response(
                502,
                "pveversion_failed",
                "pveversion did not complete successfully.",
                exit_code=result.exit_code,
            )
        return GuestPackageVersionsResponse(
            vmid=vmid,
            node=resolved,
            packages=parse_pve_versions(result.stdout),
        )
    finally:
        await close_session(proxmox)


@router.post("/vm/{vmid}/guest/packages/upgrade", response_model=GuestPackageUpgradeAccepted)
async def start_guest_package_upgrade(
    vmid: int,
    request: GuestPackageUpgradeRequest,
    session: SessionDep,
    endpoint_id: Annotated[int, Query(ge=1)],
    actor: Annotated[
        str,
        Header(alias="X-Proxbox-Actor", min_length=1, max_length=255),
    ],
    node: Annotated[
        str | None,
        Query(min_length=1, max_length=255, pattern=NODE_PATTERN),
    ] = None,
) -> GuestPackageUpgradeAccepted | JSONResponse:
    """Start a tracked, fixed-argv apt dist-upgrade in the guest."""
    if request.confirm_vmid != vmid:
        return error_response(
            status.HTTP_409_CONFLICT,
            "confirm_vmid_mismatch",
            "confirm_vmid must equal the VMID in the route.",
        )
    endpoint = await _cloud_provision_gate(session, endpoint_id)
    if isinstance(endpoint, JSONResponse):
        return endpoint
    _ = actor
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(
            502, "proxmox_session_failed", "The Proxmox session could not be opened."
        )
    resolved = await resolve_qemu_node(proxmox, vmid, node)
    if isinstance(resolved, JSONResponse):
        await close_session(proxmox)
        return resolved
    refusal = await _require_debian_guest(proxmox, node=resolved, vmid=vmid)
    if refusal is not None:
        await close_session(proxmox)
        return refusal
    admission = await admit_operation(
        session,
        endpoint_id=endpoint_id,
        kind="package_upgrade",
        actor=actor,
        scopes=[guest_scope(endpoint_id, vmid)],
        vmid=vmid,
        node=resolved,
    )
    if admission.operation is None:
        await close_session(proxmox)
        return error_response(
            409,
            "guest_operation_active",
            "Another nested-node operation already owns this guest.",
            operation_id=admission.blocking_operation_id,
        )
    _track_upgrade(proxmox, admission.operation.id)
    return GuestPackageUpgradeAccepted(operation_id=admission.operation.id, vmid=vmid)


@router.get(
    "/vm/{vmid}/guest/packages/upgrade/{operation_id}",
    response_model=GuestPackageUpgradeStatus,
)
async def get_guest_package_upgrade(
    vmid: int,
    operation_id: str,
    session: SessionDep,
    endpoint_id: Annotated[int, Query(ge=1)],
) -> GuestPackageUpgradeStatus | JSONResponse:
    """Return a tracked upgrade state with a redacted 16-KiB output tail."""
    operation = await get_endpoint_operation(session, operation_id, endpoint_id)
    if operation is None or operation.vmid != vmid or operation.kind != "package_upgrade":
        return error_response(
            404, "upgrade_operation_not_found", "The upgrade operation was not found."
        )
    operation = await _reconcile_upgrade_status(session, operation)
    return GuestPackageUpgradeStatus(
        operation_id=operation.id,
        vmid=int(operation.vmid or 0),
        node=str(operation.node),
        state=operation.state,  # type: ignore[arg-type]
        exit_code=operation.exit_code,
        output_tail=operation.output_tail,
        reboot_required=operation.reboot_required,
    )


async def _reconcile_upgrade_status(
    session: SessionDep,
    operation: NestedNodeOperationRecord,
) -> NestedNodeOperationRecord:
    local_task = _operation_tasks.get(operation.id)
    if operation.state == "running" and (local_task is None or local_task.done()):
        operation = await update_operation(session, operation, state="recovery_required")
    if operation.state != "recovery_required" or operation.guest_pid is None:
        return operation
    endpoint = await _endpoint_for_read(session, operation.endpoint_id)
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception:  # noqa: BLE001 - recovery state remains authoritative
        return operation
    try:
        result = await guest_exec_status(
            proxmox,
            node=str(operation.node),
            vmid=int(operation.vmid or 0),
            pid=operation.guest_pid,
        )
        if result is None:
            return operation
        return await _record_recovered_upgrade_result(session, operation, result)
    except Exception:  # noqa: BLE001 - later status reads may retry observation
        return operation
    finally:
        await close_session(proxmox)


async def _record_recovered_upgrade_result(
    session: SessionDep,
    operation: NestedNodeOperationRecord,
    result: GuestExecResult,
) -> NestedNodeOperationRecord:
    if result.exit_code is None:
        summary = dict(operation.result_summary)
        summary["recovery_reason"] = "guest_exit_code_invalid"
        return await update_operation(
            session,
            operation,
            output_tail=_appended_output(operation, result),
            result_summary=summary,
        )
    stage = operation.result_summary.get("stage")
    terminal = stage == "dist_upgrade" or result.exit_code not in (None, 0)
    if not terminal:
        return await update_operation(
            session,
            operation,
            clear_guest_pid=True,
            exit_code=result.exit_code,
            output_tail=_appended_output(operation, result),
        )
    return await update_operation(
        session,
        operation,
        state="succeeded" if result.exit_code == 0 else "failed",
        clear_guest_pid=True,
        exit_code=result.exit_code,
        output_tail=_appended_output(operation, result),
        release=True,
    )
