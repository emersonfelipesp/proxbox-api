"""Typed, non-lifecycle QEMU virtual hardware updates."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from proxbox_api.constants import NODE_PATTERN
from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.routes.cloud.nested_guest import close_session, error_response, response_mapping
from proxbox_api.routes.cloud.provision import _cloud_provision_gate, _extract_task_id
from proxbox_api.routes.proxmox_actions import _open_proxmox_session
from proxbox_api.session.proxmox import ProxmoxSession
from proxbox_api.utils.async_compat import maybe_await

router = APIRouter()

CPUType = Literal["host", "x86-64-v2-AES", "x86-64-v3", "x86-64-v4", "kvm64", "qemu64", "max"]
_BRIDGE_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]{0,14}$"


class NetworkDeviceEdit(BaseModel):
    """One narrow QEMU network-device option edit."""

    model_config = ConfigDict(extra="forbid")

    device: str = Field(pattern=r"^net[0-9]$")
    link_down: bool | None = None
    bridge: str | None = Field(default=None, pattern=_BRIDGE_PATTERN)
    vlan_tag: int | None = Field(default=None, ge=1, le=4094)

    @model_validator(mode="after")
    def require_edit(self) -> "NetworkDeviceEdit":
        if self.link_down is None and self.bridge is None and self.vlan_tag is None:
            raise ValueError("network device edit requires at least one changed field")
        if self.bridge is not None and ".." in self.bridge:
            raise ValueError("bridge must not contain '..'")
        return self


class VMHardwarePatchRequest(BaseModel):
    """Validated QEMU hardware patch with at least one requested field."""

    model_config = ConfigDict(extra="forbid")

    cpu_type: CPUType | None = None
    cores: int | None = Field(default=None, ge=1, le=8192)
    sockets: int | None = Field(default=None, ge=1, le=16)
    memory_mb: int | None = Field(default=None, ge=16, le=4_194_304)
    agent_enabled: bool | None = None
    network_devices: list[NetworkDeviceEdit] | None = Field(
        default=None, min_length=1, max_length=10
    )

    @model_validator(mode="after")
    def require_patch(self) -> "VMHardwarePatchRequest":
        fields = (self.cpu_type, self.cores, self.sockets, self.memory_mb, self.agent_enabled)
        if all(item is None for item in fields) and not self.network_devices:
            raise ValueError("at least one hardware field is required")
        if self.network_devices:
            names = [item.device for item in self.network_devices]
            if len(names) != len(set(names)):
                raise ValueError("network_devices must not contain duplicates")
        return self


class VMHardwarePatchResponse(BaseModel):
    """Applied QEMU configuration fields without lifecycle side effects."""

    model_config = ConfigDict(extra="forbid")

    vmid: int
    node: str
    changed: bool
    updated_fields: list[str]
    upid: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedNetworkDevice:
    """Lossless first token and ordered option tokens from a Proxmox net value."""

    identity: str
    options: tuple[tuple[str, str | None], ...]


def parse_network_device(value: object) -> ParsedNetworkDevice | None:
    """Parse a Proxmox netN string while preserving model and MAC text exactly."""
    if not isinstance(value, str):
        return None
    tokens = value.split(",")
    if not tokens or "=" not in tokens[0]:
        return None
    model, mac = tokens[0].split("=", 1)
    if not model or not mac:
        return None
    options: list[tuple[str, str | None]] = []
    for token in tokens[1:]:
        key, separator, item = token.partition("=")
        if not key:
            return None
        options.append((key, item if separator else None))
    return ParsedNetworkDevice(identity=tokens[0], options=tuple(options))


def render_network_device(device: ParsedNetworkDevice) -> str:
    """Render a parsed device without changing its model/MAC identity token."""
    tokens = [device.identity]
    tokens.extend(key if value is None else f"{key}={value}" for key, value in device.options)
    return ",".join(tokens)


def _set_option(
    device: ParsedNetworkDevice,
    key: str,
    value: str,
) -> ParsedNetworkDevice:
    options = list(device.options)
    for index, (existing, _) in enumerate(options):
        if existing.lower() == key:
            options[index] = (existing, value)
            break
    else:
        options.append((key, value))
    return ParsedNetworkDevice(identity=device.identity, options=tuple(options))


def edit_network_device(value: object, edit: NetworkDeviceEdit) -> str | None:
    """Apply only requested netN keys and preserve every other token."""
    parsed = parse_network_device(value)
    if parsed is None:
        return None
    if edit.link_down is not None:
        parsed = _set_option(parsed, "link_down", "1" if edit.link_down else "0")
    if edit.bridge is not None:
        parsed = _set_option(parsed, "bridge", edit.bridge)
    if edit.vlan_tag is not None:
        parsed = _set_option(parsed, "tag", str(edit.vlan_tag))
    return render_network_device(parsed)


def _agent_control(token: str) -> bool:
    return token in {"0", "1"} or token.startswith("enabled=")


def _agent_tokens(text: str) -> list[str]:
    return [item.strip() for item in text.split(",") if item.strip()]


def _without_agent_controls(tokens: list[str]) -> list[str]:
    return [token for token in tokens if not _agent_control(token)]


def _agent_value(current: object, enabled: bool) -> str:
    replacement = f"enabled={1 if enabled else 0}"
    text = str(current or "").strip()
    if not text:
        return replacement
    source = _agent_tokens(text)
    first_control = next((index for index, part in enumerate(source) if _agent_control(part)), None)
    if first_control is None:
        return ",".join((replacement, *source))
    parts = _without_agent_controls(source)
    parts.insert(min(first_control, len(parts)), replacement)
    return ",".join(parts)


def _base_patch(request: VMHardwarePatchRequest, config: Mapping[str, object]) -> dict[str, object]:
    payload: dict[str, object] = {}
    if request.cpu_type is not None:
        payload["cpu"] = request.cpu_type
    if request.cores is not None:
        payload["cores"] = request.cores
    if request.sockets is not None:
        payload["sockets"] = request.sockets
    if request.memory_mb is not None:
        payload["memory"] = request.memory_mb
    if request.agent_enabled is not None:
        payload["agent"] = _agent_value(config.get("agent"), request.agent_enabled)
    return payload


def _network_patch(
    request: VMHardwarePatchRequest,
    config: Mapping[str, object],
) -> dict[str, object] | JSONResponse:
    payload: dict[str, object] = {}
    for edit in request.network_devices or []:
        if edit.device not in config:
            return error_response(
                status.HTTP_404_NOT_FOUND,
                "network_device_not_found",
                "The requested QEMU network device does not exist.",
                device=edit.device,
            )
        updated = edit_network_device(config.get(edit.device), edit)
        if updated is None:
            return error_response(
                status.HTTP_409_CONFLICT,
                "network_device_invalid",
                "The current QEMU network device configuration could not be parsed safely.",
                device=edit.device,
            )
        if updated != config.get(edit.device):
            payload[edit.device] = updated
    return payload


def _changes_offline_only(request: VMHardwarePatchRequest) -> bool:
    return any(
        item is not None
        for item in (request.cpu_type, request.cores, request.sockets, request.memory_mb)
    )


async def _read_vm_state(
    proxmox: ProxmoxSession,
    *,
    node: str,
    vmid: int,
) -> tuple[dict[str, object], str | None] | JSONResponse:
    try:
        config_payload = await maybe_await(proxmox.session.nodes(node).qemu(vmid).config.get())
        status_payload = await maybe_await(
            proxmox.session.nodes(node).qemu(vmid).status.current.get()
        )
    except Exception:  # noqa: BLE001 - fixed response excludes upstream detail
        return error_response(
            status.HTTP_502_BAD_GATEWAY,
            "vm_config_read_failed",
            "The QEMU configuration or status could not be read.",
        )
    config = response_mapping(config_payload)
    if not config:
        return error_response(502, "vm_config_invalid", "Proxmox returned an invalid QEMU config.")
    status_value = response_mapping(status_payload).get("status")
    vm_status = status_value.lower() if isinstance(status_value, str) else None
    return config, vm_status


@router.patch("/vm/{vmid}/hardware", response_model=VMHardwarePatchResponse)
async def patch_vm_hardware(
    vmid: int,
    request: VMHardwarePatchRequest,
    session: SessionDep,
    endpoint_id: Annotated[int, Query(ge=1)],
    node: Annotated[str, Query(min_length=1, max_length=255, pattern=NODE_PATTERN)],
    actor: Annotated[str, Header(alias="X-Proxbox-Actor", min_length=1)],
) -> VMHardwarePatchResponse | JSONResponse:
    """Edit allowed virtual hardware fields without stopping or starting the VM."""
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
        state = await _read_vm_state(proxmox, node=node, vmid=vmid)
        if isinstance(state, JSONResponse):
            return state
        return await _apply_hardware_patch(proxmox, vmid, node, request, *state)
    finally:
        await close_session(proxmox)


async def _apply_hardware_patch(
    proxmox: ProxmoxSession,
    vmid: int,
    node: str,
    request: VMHardwarePatchRequest,
    config: dict[str, object],
    vm_status: str | None,
) -> VMHardwarePatchResponse | JSONResponse:
    if _changes_offline_only(request) and vm_status != "stopped":
        return error_response(
            status.HTTP_409_CONFLICT,
            "offline_hardware_change_requires_stopped_vm",
            "CPU topology and memory changes require an explicit stopped VM status.",
        )
    payload = _base_patch(request, config)
    network = _network_patch(request, config)
    if isinstance(network, JSONResponse):
        return network
    payload.update(network)
    if not payload:
        return VMHardwarePatchResponse(vmid=vmid, node=node, changed=False, updated_fields=[])
    return await _write_hardware_config(proxmox, vmid, node, config, payload)


async def _write_hardware_config(
    proxmox: ProxmoxSession,
    vmid: int,
    node: str,
    config: dict[str, object],
    payload: dict[str, object],
) -> VMHardwarePatchResponse | JSONResponse:
    digest = config.get("digest")
    if not isinstance(digest, str) or not digest:
        return error_response(
            409,
            "vm_config_digest_missing",
            "The QEMU config digest is required for a safe update.",
        )
    updated_fields = sorted(payload)
    payload["digest"] = digest
    try:
        result = await maybe_await(proxmox.session.nodes(node).qemu(vmid).config.put(**payload))
    except Exception as error:  # noqa: BLE001 - PUT is never retried
        if _is_digest_conflict(error):
            return error_response(
                409,
                "vm_config_digest_conflict",
                "The QEMU config changed concurrently; no retry was attempted.",
            )
        return error_response(502, "hardware_update_failed", "The hardware update failed.")
    upid = _extract_task_id(result)
    return VMHardwarePatchResponse(
        vmid=vmid,
        node=node,
        changed=True,
        updated_fields=updated_fields,
        upid=upid if upid and upid.startswith("UPID:") else None,
    )


def _is_digest_conflict(error: Exception) -> bool:
    evidence = " ".join(
        str(value)
        for value in (
            getattr(error, "status_message", ""),
            getattr(error, "content", ""),
            getattr(error, "errors", ""),
        )
    ).casefold()
    return bool(
        "digest" in evidence
        or "modified by another" in evidence
        or ("configuration file" in evidence and "changed" in evidence)
    )
