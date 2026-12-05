"""QEMU guest identity inspection and fixed Debian ifupdown configuration."""

from __future__ import annotations

import hashlib
import re
from ipaddress import IPv4Address, IPv4Interface
from typing import Annotated

from fastapi import APIRouter, Header, Query, status
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from proxbox_api.constants import NODE_PATTERN
from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.database import NestedNodeOperationRecord
from proxbox_api.routes.cloud.nested_guest import (
    GuestExecResult,
    close_session,
    error_response,
    extract_hostname,
    guest_agent_get,
    is_debian_family,
    read_guest_file,
    require_agent_ping,
    require_running,
    resolve_qemu_node,
    response_mapping,
    response_sequence,
    run_guest_argv,
    write_guest_file,
)
from proxbox_api.routes.cloud.nested_operations import (
    admit_operation,
    guest_scope,
    update_operation,
)
from proxbox_api.routes.cloud.provision import _cloud_provision_gate
from proxbox_api.routes.cloud.qemu_templates import _endpoint_for_read
from proxbox_api.routes.cloud.vm_hardware import parse_network_device
from proxbox_api.routes.proxmox_actions import _open_proxmox_session
from proxbox_api.session.proxmox import ProxmoxSession
from proxbox_api.utils.async_compat import maybe_await

router = APIRouter()

_HOST_LABEL_PATTERN = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$"
_IFACE_PATTERN = r"^[a-z][a-z0-9]{0,14}$"
_INTERFACES_PATH = "/etc/network/interfaces"
_HOSTS_PATH = "/etc/hosts"
_HOSTNAME_PATH = "/etc/hostname"
_RESOLV_PATH = "/etc/resolv.conf"


class GuestIdentityRequest(BaseModel):
    """Validated fixed-template network and host identity request."""

    model_config = ConfigDict(extra="forbid")

    hostname: str = Field(min_length=1, max_length=63, pattern=_HOST_LABEL_PATTERN)
    domain: str | None = Field(default=None, min_length=1, max_length=253)
    interface: str = Field(default="vmbr0", pattern=_IFACE_PATTERN)
    bridge_port: str | None = Field(default=None, pattern=_IFACE_PATTERN)
    address: IPv4Interface
    gateway: IPv4Address
    dns_servers: list[IPv4Address] = Field(min_length=1, max_length=3)
    old_hostname: str | None = Field(
        default=None,
        min_length=1,
        max_length=63,
        pattern=_HOST_LABEL_PATTERN,
    )

    @field_validator("hostname", "old_hostname")
    @classmethod
    def normalize_hostname(cls, value: str | None) -> str | None:
        return value.lower() if value is not None else None

    @field_validator("domain")
    @classmethod
    def validate_domain(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.lower()
        if ".." in normalized or any(
            re.fullmatch(_HOST_LABEL_PATTERN, label) is None for label in normalized.split(".")
        ):
            raise ValueError("domain must contain RFC 1123 labels")
        return normalized

    @model_validator(mode="after")
    def validate_network(self) -> "GuestIdentityRequest":
        if self.gateway not in self.address.network:
            raise ValueError("gateway must be inside the address network")
        if self.address.ip == self.gateway:
            raise ValueError("gateway must differ from the interface address")
        if len(set(self.dns_servers)) != len(self.dns_servers):
            raise ValueError("dns_servers must be unique")
        return self


class WrittenGuestFile(BaseModel):
    """A written guest path represented without its contents."""

    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str


class IdentityFileRecovery(BaseModel):
    """Secret-free recovery state for one identity file."""

    model_config = ConfigDict(extra="forbid")

    path: str
    backup_path: str
    sha256: str
    written: bool = False
    restored: bool = False
    restore_failed: bool = False


class GuestIdentityResponse(BaseModel):
    """Guest identity observed through the QEMU guest agent."""

    model_config = ConfigDict(extra="forbid")

    vmid: int
    node: str
    agent_reachable: bool
    hostname: str | None
    interfaces: list[dict[str, object]]


class GuestIdentityWriteResponse(BaseModel):
    """Guest identity write evidence without file contents."""

    model_config = ConfigDict(extra="forbid")

    operation_id: str
    vmid: int
    node: str
    previous_interfaces_sha256: str
    backup_paths: list[str]
    written: list[WrittenGuestFile]
    restart_required: bool = True
    message: str = "A reboot or network restart is still required."


def render_network_interfaces(request: GuestIdentityRequest) -> str:
    """Render the fixed Debian ifupdown template."""
    port = request.bridge_port or "none"
    return (
        "# Managed by proxbox-api.\n"
        "auto lo\n"
        "iface lo inet loopback\n"
        "\n"
        f"auto {request.interface}\n"
        f"iface {request.interface} inet static\n"
        f"    address {request.address}\n"
        f"    gateway {request.gateway}\n"
        f"    bridge-ports {port}\n"
        "    bridge-stp off\n"
        "    bridge-fd 0\n"
    )


def _render_hosts(request: GuestIdentityRequest) -> str:
    fqdn = f"{request.hostname}.{request.domain}" if request.domain else request.hostname
    return (
        "# Managed by proxbox-api.\n"
        "127.0.0.1 localhost.localdomain localhost\n"
        f"{request.address.ip} {fqdn} {request.hostname}\n"
        "\n"
        "::1 localhost ip6-localhost ip6-loopback\n"
        "ff02::1 ip6-allnodes\n"
        "ff02::2 ip6-allrouters\n"
    )


def _render_resolv(request: GuestIdentityRequest) -> str:
    lines = ["# Managed by proxbox-api."]
    if request.domain:
        lines.append(f"search {request.domain}")
    lines.extend(f"nameserver {server}" for server in request.dns_servers)
    return "\n".join(lines) + "\n"


def _sha256(content: str | bytes) -> str:
    data = content.encode("utf-8") if isinstance(content, str) else content
    return hashlib.sha256(data).hexdigest()


def _net_link_down(value: object) -> bool:
    parsed = parse_network_device(value)
    if parsed is None:
        return False
    return any(
        key.lower() == "link_down" and str(option).lower() in {"1", "true", "yes", "on"}
        for key, option in parsed.options
    )


async def _require_all_links_down(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
) -> JSONResponse | None:
    try:
        qemu = proxmox.session.nodes(node).qemu(vmid)
        payload = await maybe_await(qemu.config.get(current=1))
        pending_payload = await maybe_await(qemu.pending.get())
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(502, "vm_config_read_failed", "The QEMU config could not be read.")
    config = response_mapping(payload)
    pending_devices = _pending_network_devices(pending_payload)
    if pending_devices:
        return error_response(
            status.HTTP_409_CONFLICT,
            "network_device_pending_change",
            "Identity changes require every network device to have no pending change.",
            devices=pending_devices,
        )
    devices = {key: value for key, value in config.items() if re.fullmatch(r"net[0-9]+", key)}
    if not devices:
        return error_response(
            status.HTTP_409_CONFLICT,
            "network_devices_missing",
            "The VM has no network devices to isolate before identity changes.",
        )
    unsafe = sorted(key for key, value in devices.items() if not _net_link_down(value))
    if unsafe:
        return error_response(
            status.HTTP_409_CONFLICT,
            "network_links_not_down",
            "Every VM network device must have link_down=1 before identity changes.",
            devices=unsafe,
        )
    return None


def _pending_network_devices(payload: object) -> list[str]:
    """Return sorted netN keys from the Proxmox pending-change list."""

    devices: set[str] = set()
    for row in response_sequence(payload):
        key = row.get("key") or row.get("name")
        if isinstance(key, str) and re.fullmatch(r"net[0-9]+", key):
            devices.add(key)
    return sorted(devices)


async def _identity_preconditions(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
) -> tuple[object, str | None] | JSONResponse:
    checks = (require_running, require_agent_ping, _require_all_links_down)
    for check in checks:
        refusal = await check(proxmox, node=node, vmid=vmid)
        if refusal is not None:
            return refusal
    try:
        osinfo = await guest_agent_get(proxmox, node=node, vmid=vmid, command="get-osinfo")
        hostname_payload = await guest_agent_get(
            proxmox, node=node, vmid=vmid, command="get-host-name"
        )
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(409, "guest_agent_query_failed", "Guest identity could not be read.")
    if not is_debian_family(osinfo):
        return error_response(
            status.HTTP_409_CONFLICT,
            "guest_os_not_debian_family",
            "The guest must report a Debian-family operating system.",
        )
    return osinfo, extract_hostname(hostname_payload)


async def _rename_refusal(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    request: GuestIdentityRequest,
    current_hostname: str | None,
) -> JSONResponse | None:
    if current_hostname is None:
        return error_response(
            409,
            "guest_hostname_unavailable",
            "The current guest hostname must be available before identity changes.",
        )
    if current_hostname.lower() == request.hostname:
        return None
    if request.old_hostname is None:
        return error_response(
            409,
            "old_hostname_required",
            "old_hostname is required when changing the guest hostname.",
        )
    if request.old_hostname != current_hostname.lower():
        return error_response(
            409,
            "old_hostname_mismatch",
            "old_hostname does not match the guest-reported hostname.",
        )
    return await _standalone_rename_refusal(proxmox, node=node, vmid=vmid)


async def _standalone_rename_refusal(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
) -> JSONResponse | None:
    """Require affirmative standalone evidence before changing a hostname."""

    corosync = await _rename_probe(
        proxmox,
        node=node,
        vmid=vmid,
        argv=["test", "!", "-e", "/etc/pve/corosync.conf"],
    )
    if isinstance(corosync, JSONResponse):
        return corosync
    corosync_refusal = _corosync_refusal(corosync)
    if corosync_refusal is not None:
        return corosync_refusal
    return await _pvecm_refusal(proxmox, node=node, vmid=vmid)


def _corosync_refusal(result: GuestExecResult) -> JSONResponse | None:
    if result.exit_code == 0:
        return None
    if result.exit_code == 1:
        return error_response(
            409,
            "clustered_pve_node_rename_forbidden",
            "A Proxmox VE node that is already clustered cannot be renamed safely.",
        )
    return _cluster_status_unavailable()


async def _pvecm_refusal(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
) -> JSONResponse | None:
    executable = await _rename_probe(
        proxmox,
        node=node,
        vmid=vmid,
        argv=["test", "-x", "/usr/bin/pvecm"],
    )
    if isinstance(executable, JSONResponse):
        return executable
    if executable.exit_code == 1:
        return None
    if executable.exit_code != 0:
        return _cluster_status_unavailable()
    status_result = await _rename_probe(
        proxmox,
        node=node,
        vmid=vmid,
        argv=["/usr/bin/pvecm", "status"],
    )
    if isinstance(status_result, JSONResponse):
        return status_result
    return _pvecm_status_refusal(status_result)


def _pvecm_status_refusal(status_result: GuestExecResult) -> JSONResponse | None:
    if status_result.exit_code == 0:
        return error_response(
            409,
            "clustered_pve_node_rename_forbidden",
            "A Proxmox VE node that is already clustered cannot be renamed safely.",
        )
    evidence = f"{status_result.stdout}\n{status_result.stderr}".casefold()
    if status_result.exit_code == 255 and "cannot initialize cmap service" in evidence:
        return None
    return _cluster_status_unavailable()


async def _rename_probe(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    argv: list[str],
) -> GuestExecResult | JSONResponse:
    try:
        return await run_guest_argv(
            proxmox,
            node=node,
            vmid=vmid,
            argv=argv,
            timeout_seconds=30.0,
        )
    except Exception:  # noqa: BLE001 - cluster evidence must fail closed
        return _cluster_status_unavailable()


def _cluster_status_unavailable() -> JSONResponse:
    return error_response(
        409,
        "cluster_status_unavailable",
        "Standalone status could not be proven; the hostname was not changed.",
    )


def _identity_contents(request: GuestIdentityRequest) -> dict[str, str]:
    return {
        _INTERFACES_PATH: render_network_interfaces(request),
        _HOSTS_PATH: _render_hosts(request),
        _HOSTNAME_PATH: f"{request.hostname}\n",
        _RESOLV_PATH: _render_resolv(request),
    }


async def _read_identity_files(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
) -> dict[str, bytes]:
    originals: dict[str, bytes] = {}
    for path in (_INTERFACES_PATH, _HOSTS_PATH, _HOSTNAME_PATH, _RESOLV_PATH):
        originals[path] = await read_guest_file(proxmox, node=node, vmid=vmid, path=path)
    return originals


def _recovery_rows(
    operation_id: str,
    originals: dict[str, bytes],
) -> list[IdentityFileRecovery]:
    return [
        IdentityFileRecovery(
            path=path,
            backup_path=f"{path}.proxbox-backup-{operation_id}",
            sha256=_sha256(content),
        )
        for path, content in originals.items()
    ]


async def _write_backups(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    originals: dict[str, bytes],
    recovery: list[IdentityFileRecovery],
) -> None:
    for row in recovery:
        await write_guest_file(
            proxmox,
            node=node,
            vmid=vmid,
            path=row.backup_path,
            content=originals[row.path],
        )


async def _write_replacements(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    contents: dict[str, str],
    recovery: list[IdentityFileRecovery],
) -> list[WrittenGuestFile]:
    written: list[WrittenGuestFile] = []
    for row in recovery:
        content = contents[row.path]
        # A transport failure can occur after the guest accepted the write, so
        # recovery must conservatively treat every dispatched target as written.
        row.written = True
        await write_guest_file(proxmox, node=node, vmid=vmid, path=row.path, content=content)
        written.append(WrittenGuestFile(path=row.path, sha256=_sha256(content)))
    return written


async def _restore_written_files(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    recovery: list[IdentityFileRecovery],
) -> None:
    for row in recovery:
        if not row.written:
            continue
        try:
            backup = await read_guest_file(
                proxmox,
                node=node,
                vmid=vmid,
                path=row.backup_path,
            )
            await write_guest_file(
                proxmox,
                node=node,
                vmid=vmid,
                path=row.path,
                content=backup,
            )
            row.restored = True
        except Exception:  # noqa: BLE001 - every remaining file must still be attempted
            row.restore_failed = True


def _recovery_summary(recovery: list[IdentityFileRecovery]) -> dict[str, object]:
    return {"files": [row.model_dump() for row in recovery]}


async def _identity_failure(
    session: SessionDep,
    operation_id: str,
    recovery: list[IdentityFileRecovery],
    *,
    reason: str,
    message: str,
) -> JSONResponse:
    operation = await session.get(NestedNodeOperationRecord, operation_id)
    restore_failed = any(row.restore_failed for row in recovery)
    if operation is not None:
        await update_operation(
            session,
            operation,
            state="recovery_required" if restore_failed else "failed",
            result_summary=_recovery_summary(recovery),
            release=not restore_failed,
        )
    return error_response(
        502,
        reason,
        message,
        operation_id=operation_id,
        files=[row.model_dump() for row in recovery],
    )


@router.get("/vm/{vmid}/guest/identity", response_model=GuestIdentityResponse)
async def get_guest_identity(
    vmid: int,
    session: SessionDep,
    endpoint_id: Annotated[int, Query(ge=1)],
    node: Annotated[
        str | None,
        Query(min_length=1, max_length=255, pattern=NODE_PATTERN),
    ] = None,
) -> GuestIdentityResponse | JSONResponse:
    """Read guest-agent ping, host name, and interface inventory."""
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
        refusal = await require_running(proxmox, node=resolved, vmid=vmid)
        if refusal is not None:
            return refusal
        refusal = await require_agent_ping(proxmox, node=resolved, vmid=vmid)
        if refusal is not None:
            return refusal
        try:
            hostname_payload = await guest_agent_get(
                proxmox, node=resolved, vmid=vmid, command="get-host-name"
            )
            interfaces_payload = await guest_agent_get(
                proxmox, node=resolved, vmid=vmid, command="network-get-interfaces"
            )
        except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
            return error_response(
                502, "guest_identity_read_failed", "Guest identity could not be read."
            )
        return GuestIdentityResponse(
            vmid=vmid,
            node=resolved,
            agent_reachable=True,
            hostname=extract_hostname(hostname_payload),
            interfaces=response_sequence(interfaces_payload),
        )
    finally:
        await close_session(proxmox)


@router.post("/vm/{vmid}/guest/identity", response_model=GuestIdentityWriteResponse)
async def set_guest_identity(
    vmid: int,
    request: GuestIdentityRequest,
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
) -> GuestIdentityWriteResponse | JSONResponse:
    """Write fixed identity files while all virtual links remain down."""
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
    try:
        return await _set_identity_with_session(
            proxmox,
            session=session,
            endpoint_id=endpoint_id,
            vmid=vmid,
            node=node,
            actor=actor,
            request=request,
        )
    finally:
        await close_session(proxmox)


async def _set_identity_with_session(
    proxmox: ProxmoxSession,
    *,
    session: SessionDep,
    endpoint_id: int,
    vmid: int,
    node: str | None,
    actor: str,
    request: GuestIdentityRequest,
) -> GuestIdentityWriteResponse | JSONResponse:
    resolved = await resolve_qemu_node(proxmox, vmid, node)
    if isinstance(resolved, JSONResponse):
        return resolved
    preconditions = await _identity_preconditions(proxmox, node=resolved, vmid=vmid)
    if isinstance(preconditions, JSONResponse):
        return preconditions
    refusal = await _rename_refusal(
        proxmox,
        node=resolved,
        vmid=vmid,
        request=request,
        current_hostname=preconditions[1],
    )
    if refusal is not None:
        return refusal
    return await _admit_identity_change(
        proxmox,
        session=session,
        endpoint_id=endpoint_id,
        vmid=vmid,
        node=resolved,
        actor=actor,
        request=request,
    )


async def _admit_identity_change(
    proxmox: ProxmoxSession,
    *,
    session: SessionDep,
    endpoint_id: int,
    vmid: int,
    node: str,
    actor: str,
    request: GuestIdentityRequest,
) -> GuestIdentityWriteResponse | JSONResponse:
    admission = await admit_operation(
        session,
        endpoint_id=endpoint_id,
        kind="identity_change",
        actor=actor,
        scopes=[guest_scope(endpoint_id, vmid)],
        vmid=vmid,
        node=node,
    )
    if admission.operation is None:
        return error_response(
            409,
            "guest_operation_active",
            "Another nested-node operation already owns this guest.",
            operation_id=admission.blocking_operation_id,
        )
    return await _apply_identity_change(
        proxmox,
        session=session,
        operation=admission.operation,
        vmid=vmid,
        node=node,
        request=request,
    )


async def _apply_identity_change(
    proxmox: ProxmoxSession,
    *,
    session: SessionDep,
    operation: NestedNodeOperationRecord,
    vmid: int,
    node: str,
    request: GuestIdentityRequest,
) -> GuestIdentityWriteResponse | JSONResponse:
    recovery: list[IdentityFileRecovery] = []
    try:
        originals = await _read_identity_files(proxmox, node=node, vmid=vmid)
        recovery = _recovery_rows(operation.id, originals)
        refusal = await _require_all_links_down(proxmox, node=node, vmid=vmid)
        if refusal is not None:
            await update_operation(session, operation, state="failed", release=True)
            return refusal
        written, result = await _write_and_rename(
            proxmox,
            node=node,
            vmid=vmid,
            request=request,
            originals=originals,
            recovery=recovery,
        )
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return await _recover_identity_failure(
            proxmox,
            session=session,
            operation=operation,
            node=node,
            vmid=vmid,
            recovery=recovery,
            reason="guest_identity_write_failed",
        )
    if result.exit_code != 0:
        return await _recover_identity_failure(
            proxmox,
            session=session,
            operation=operation,
            node=node,
            vmid=vmid,
            recovery=recovery,
            reason="hostname_update_failed",
        )
    return await _complete_identity_change(
        session,
        operation=operation,
        node=node,
        vmid=vmid,
        recovery=recovery,
        written=written,
    )


async def _write_and_rename(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
    request: GuestIdentityRequest,
    originals: dict[str, bytes],
    recovery: list[IdentityFileRecovery],
) -> tuple[list[WrittenGuestFile], GuestExecResult]:
    await _write_backups(
        proxmox,
        node=node,
        vmid=vmid,
        originals=originals,
        recovery=recovery,
    )
    written = await _write_replacements(
        proxmox,
        node=node,
        vmid=vmid,
        contents=_identity_contents(request),
        recovery=recovery,
    )
    result = await run_guest_argv(
        proxmox,
        node=node,
        vmid=vmid,
        argv=["hostnamectl", "set-hostname", request.hostname],
        timeout_seconds=30.0,
    )
    return written, result


async def _recover_identity_failure(
    proxmox: ProxmoxSession,
    *,
    session: SessionDep,
    operation: NestedNodeOperationRecord,
    node: str,
    vmid: int,
    recovery: list[IdentityFileRecovery],
    reason: str,
) -> JSONResponse:
    await _restore_written_files(proxmox, node=node, vmid=vmid, recovery=recovery)
    message = (
        "hostnamectl failed; recovery was attempted."
        if reason == "hostname_update_failed"
        else "Guest identity writing failed; recovery was attempted."
    )
    return await _identity_failure(
        session,
        operation.id,
        recovery,
        reason=reason,
        message=message,
    )


async def _complete_identity_change(
    session: SessionDep,
    *,
    operation: NestedNodeOperationRecord,
    node: str,
    vmid: int,
    recovery: list[IdentityFileRecovery],
    written: list[WrittenGuestFile],
) -> GuestIdentityWriteResponse:
    await update_operation(
        session,
        operation,
        state="succeeded",
        result_summary=_recovery_summary(recovery),
        release=True,
    )
    return GuestIdentityWriteResponse(
        operation_id=operation.id,
        vmid=vmid,
        node=node,
        previous_interfaces_sha256=next(
            row.sha256 for row in recovery if row.path == _INTERFACES_PATH
        ),
        backup_paths=[row.backup_path for row in recovery],
        written=written,
    )
