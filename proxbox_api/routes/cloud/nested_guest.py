"""Shared, bounded QEMU guest-agent operations for nested-node routes."""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Mapping
from dataclasses import dataclass

from fastapi import status
from fastapi.responses import JSONResponse

from proxbox_api.routes.intent.dispatchers.common import mapping_from_response
from proxbox_api.services.verb_dispatch import resolve_proxmox_node
from proxbox_api.session.proxmox import ProxmoxSession
from proxbox_api.utils.async_compat import maybe_await

_EXEC_TIMEOUT_SECONDS = 300.0
_EXEC_POLL_INTERVAL_SECONDS = 0.5


@dataclass(frozen=True, slots=True)
class GuestExecResult:
    """A completed guest-agent process with bounded captured output."""

    exit_code: int | None
    stdout: str
    stderr: str


def error_response(status_code: int, reason: str, message: str, **details: object) -> JSONResponse:
    """Build one stable typed refusal response."""
    return JSONResponse(
        status_code=status_code,
        content={"reason": reason, "message": message, **details},
    )


def response_mapping(payload: object) -> dict[str, object]:
    """Normalize SDK, Pydantic, and envelope response objects."""
    return mapping_from_response(payload)


def response_sequence(payload: object) -> list[dict[str, object]]:
    """Normalize an SDK list response without accepting malformed rows."""
    if hasattr(payload, "model_dump"):
        payload = payload.model_dump(mode="python", by_alias=True, exclude_none=True)
    if isinstance(payload, Mapping) and isinstance(payload.get("data"), list):
        payload = payload["data"]
    if isinstance(payload, Mapping) and isinstance(payload.get("result"), list):
        payload = payload["result"]
    root = getattr(payload, "root", payload)
    if not isinstance(root, list):
        return []
    rows: list[dict[str, object]] = []
    for item in root:
        row = response_mapping(item)
        if row:
            rows.append(row)
    return rows


async def close_session(proxmox: ProxmoxSession) -> None:
    """Close a route-owned SDK session without replacing its result."""
    try:
        await proxmox.aclose()
    except Exception:  # noqa: BLE001 - cleanup must not replace route evidence
        return


async def resolve_qemu_node(
    proxmox: ProxmoxSession,
    vmid: int,
    requested_node: str | None,
) -> str | JSONResponse:
    """Resolve a QEMU VM node, honoring an explicit validated node."""
    if requested_node:
        return requested_node
    node = await resolve_proxmox_node(proxmox, "qemu", vmid)
    if isinstance(node, str) and node:
        return node
    return error_response(
        status.HTTP_404_NOT_FOUND,
        "vm_not_found",
        "The requested QEMU VM was not found on this endpoint.",
        vmid=vmid,
    )


def _field(payload: object, name: str) -> object:
    mapping = response_mapping(payload)
    if name in mapping:
        return mapping[name]
    return getattr(payload, name.replace("-", "_"), None)


async def require_running(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
) -> JSONResponse | None:
    """Refuse guest operations unless the VM reports a running state."""
    try:
        payload = await maybe_await(proxmox.session.nodes(node).qemu(vmid).status.current.get())
    except Exception:  # noqa: BLE001 - upstream detail may carry credentials
        return error_response(
            status.HTTP_502_BAD_GATEWAY,
            "vm_status_failed",
            "The VM status could not be read from Proxmox.",
        )
    if str(_field(payload, "status") or "").lower() != "running":
        return error_response(
            status.HTTP_409_CONFLICT,
            "vm_not_running",
            "The VM must be running for this guest-agent operation.",
        )
    return None


async def require_agent_ping(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
) -> JSONResponse | None:
    """Require a successful QEMU guest-agent ping."""
    try:
        await maybe_await(proxmox.session.nodes(node).qemu(vmid).agent("ping").post())
    except Exception:  # noqa: BLE001 - upstream detail may carry credentials
        return error_response(
            status.HTTP_409_CONFLICT,
            "guest_agent_unavailable",
            "The QEMU guest agent did not answer ping.",
        )
    return None


async def guest_agent_get(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    command: str,
) -> object:
    """Run one fixed guest-agent GET command."""
    return await maybe_await(proxmox.session.nodes(node).qemu(vmid).agent(command).get())


def is_debian_family(payload: object) -> bool:
    """Return whether guest-agent OS metadata identifies a Debian-family OS."""
    values = response_mapping(payload)
    result = values.get("result")
    if isinstance(result, Mapping):
        values = {str(key): value for key, value in result.items()}
    identifiers = {
        str(values.get(key) or "").strip().lower()
        for key in ("id", "name", "pretty-name", "pretty_name")
    }
    id_like = str(values.get("id-like") or values.get("id_like") or "").lower().split()
    allowed = {"debian", "ubuntu", "devuan", "proxmox", "proxmox ve"}
    return bool(identifiers & allowed or allowed.intersection(id_like))


def extract_hostname(payload: object) -> str | None:
    """Extract the guest-reported host name without guessing from other fields."""
    values = response_mapping(payload)
    result = values.get("result")
    if isinstance(result, Mapping):
        values = {str(key): value for key, value in result.items()}
    for key in ("host-name", "hostname", "host_name"):
        value = values.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _extract_pid(payload: object) -> int | None:
    value = _field(payload, "pid")
    if isinstance(value, int) and value >= 0:
        return value
    try:
        parsed = int(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _exec_result(payload: object) -> GuestExecResult | None:
    exited = _field(payload, "exited")
    if exited not in (True, 1, "1"):
        return None
    exit_code = _field(payload, "exitcode")
    try:
        parsed_exit = int(exit_code) if isinstance(exit_code, int | str) else None
    except ValueError:
        parsed_exit = None
    return GuestExecResult(
        exit_code=parsed_exit,
        stdout=str(_field(payload, "out-data") or ""),
        stderr=str(_field(payload, "err-data") or ""),
    )


async def run_guest_argv(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    argv: list[str],
    timeout_seconds: float = _EXEC_TIMEOUT_SECONDS,
) -> GuestExecResult:
    """Execute a fixed argv through QGA and poll its PID to a bounded terminal state."""
    pid = await start_guest_argv(proxmox, node=node, vmid=vmid, argv=argv)
    return await poll_guest_pid(
        proxmox,
        node=node,
        vmid=vmid,
        pid=pid,
        timeout_seconds=timeout_seconds,
    )


async def start_guest_argv(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    argv: list[str],
) -> int:
    """Start one fixed guest argv and return its QGA PID before observation."""

    started = await maybe_await(
        proxmox.session.nodes(node).qemu(vmid).agent("exec").post(command=argv)
    )
    pid = _extract_pid(started)
    if pid is None:
        raise RuntimeError("guest_agent_exec_missing_pid")
    return pid


async def guest_exec_status(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    pid: int,
) -> GuestExecResult | None:
    """Read one QGA PID and return terminal evidence when it has exited."""

    payload = await maybe_await(
        proxmox.session.nodes(node).qemu(vmid).agent("exec-status").get(pid=pid)
    )
    return _exec_result(payload)


async def poll_guest_pid(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    pid: int,
    timeout_seconds: float = _EXEC_TIMEOUT_SECONDS,
) -> GuestExecResult:
    """Observe one already-persisted QGA PID to a bounded terminal state."""

    async def poll() -> GuestExecResult:
        while True:
            result = await guest_exec_status(
                proxmox,
                node=node,
                vmid=vmid,
                pid=pid,
            )
            if result is not None:
                return result
            await asyncio.sleep(_EXEC_POLL_INTERVAL_SECONDS)

    return await asyncio.wait_for(poll(), timeout=timeout_seconds)


async def read_guest_file(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    path: str,
) -> bytes:
    """Read and decode one fixed guest path through QGA."""
    payload = await maybe_await(
        proxmox.session.nodes(node).qemu(vmid).agent("file-read").get(file=path)
    )
    content = _field(payload, "content")
    if not isinstance(content, str):
        raise RuntimeError("guest_agent_file_read_invalid")
    try:
        return base64.b64decode(content, validate=True)
    except (binascii.Error, ValueError):
        return content.encode("utf-8")


async def write_guest_file(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    path: str,
    content: str | bytes,
) -> None:
    """Write one server-selected guest path through QGA."""
    text = content.decode("utf-8") if isinstance(content, bytes) else content
    await maybe_await(
        proxmox.session.nodes(node)
        .qemu(vmid)
        .agent("file-write")
        .post(file=path, content=text, encode=1)
    )
