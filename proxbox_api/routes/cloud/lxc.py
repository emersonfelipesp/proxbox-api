"""LXC container cloud provisioning and CT-template listing routes."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from ipaddress import IPv4Address
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, IPvAnyAddress, field_validator, model_validator

from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.exception import ProxmoxAPIError
from proxbox_api.logger import logger
from proxbox_api.proxmox_async import resolve_async
from proxbox_api.routes.cloud.qemu_templates import _endpoint_for_read
from proxbox_api.routes.proxmox_actions import _gate, _open_proxmox_session
from proxbox_api.services.cloud_network import (
    AllocatedIPAddress,
    CloudNetworkConfig,
    allocate_ip,
    release_ip,
    resolve_cloud_network,
    validate_cloud_network_configured,
)
from proxbox_api.services.proxmox_helpers import get_node_storage_content, get_node_task_status
from proxbox_api.session.netbox import get_netbox_async_session
from proxbox_api.session.proxmox import ProxmoxSession
from proxbox_api.utils.log_scrubbing import scrub_cloud_init

router = APIRouter()

_TASK_TIMEOUT_SECONDS = 300.0
_TASK_POLL_INTERVAL_SECONDS = 1.0
_BRIDGE_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]{0,15}$"
_DNS_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_DNS_NAME_PATTERN = rf"^{_DNS_LABEL}(?:\.{_DNS_LABEL})*$"
_ENV_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_TASK_WARNING_STATUS_PATTERN = re.compile(r"WARNINGS: \d+")
_MIN_REDACTED_ENV_VALUE_LENGTH = 4
_SSH_KEY_TYPES = (
    "ssh-ed25519",
    "ssh-rsa",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-nistp256@openssh.com",
)


class CloudLXCTemplateItem(BaseModel):
    volid: str
    storage: str
    path: str | None = None
    size: int | None = None


class CloudLXCNetwork(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bridge: str = Field(pattern=_BRIDGE_PATTERN)
    vlan_tag: int | None = Field(default=None, ge=1, le=4094)
    ip: str
    gw: IPv4Address | None = None
    firewall: bool | None = None

    @field_validator("ip")
    @classmethod
    def validate_ip(cls, value: str) -> str:
        if value == "dhcp":
            return value
        if "/" not in value:
            raise ValueError("ip must be dhcp or an IPv4 interface with a prefix")
        try:
            interface = ipaddress.ip_interface(value)
        except ValueError as error:
            raise ValueError("ip must be dhcp or a valid IPv4 interface") from error
        if interface.version != 4:
            raise ValueError("ip must use IPv4")
        if interface.network.prefixlen < 31 and interface.ip in (
            interface.network.network_address,
            interface.network.broadcast_address,
        ):
            raise ValueError("ip must be a host address")
        return str(interface)

    @model_validator(mode="after")
    def validate_gateway(self) -> "CloudLXCNetwork":
        if self.gw is None:
            return self
        if self.ip == "dhcp":
            raise ValueError("gw is not permitted when ip is dhcp")
        interface = ipaddress.ip_interface(self.ip)
        if self.gw not in interface.network:
            raise ValueError("gw must be inside the ip network")
        if self.gw == interface.ip:
            raise ValueError("gw must differ from the ip host")
        return self


class CloudLXCProvisionRequest(BaseModel):
    endpoint_id: int = Field(ge=1)
    hostname: str = Field(min_length=1, max_length=63)
    ostemplate: str = Field(min_length=1, max_length=512)
    target_node: str = Field(min_length=1, max_length=128)
    rootfs_storage: str = Field(default="local-lvm", max_length=64)
    rootfs_size_gb: int = Field(default=8, ge=1, le=10000)
    memory_mb: int | None = Field(default=None, ge=64)
    cores: int | None = Field(default=None, ge=1)
    password: str | None = Field(default=None, max_length=256)
    start_after_provision: bool = True
    enforce_cloud_network: bool = False
    network: CloudLXCNetwork | None = None
    nameserver: list[IPvAnyAddress] = Field(default_factory=list, max_length=3)
    searchdomain: str | None = Field(
        default=None,
        min_length=1,
        max_length=253,
        pattern=_DNS_NAME_PATTERN,
    )
    ssh_public_keys: list[str] = Field(default_factory=list, max_length=16)
    unprivileged: bool | None = None
    nesting: bool | None = None
    onboot: bool | None = None
    env: dict[str, str] = Field(default_factory=dict, max_length=32)

    @field_validator("ssh_public_keys")
    @classmethod
    def validate_ssh_public_keys(cls, keys: list[str]) -> list[str]:
        for key in keys:
            if "\r" in key or "\n" in key:
                raise ValueError("ssh_public_keys entries must be single-line values")
            if len(key) > 8192:
                raise ValueError("ssh_public_keys entries must not exceed 8192 characters")
            if not key.startswith(tuple(f"{key_type} " for key_type in _SSH_KEY_TYPES)):
                raise ValueError("ssh_public_keys entry has an unsupported key type")
        return keys

    @field_validator("env")
    @classmethod
    def validate_env(cls, env: dict[str, str]) -> dict[str, str]:
        for key, value in env.items():
            if _ENV_KEY_PATTERN.fullmatch(key) is None:
                raise ValueError("env keys must be valid environment variable names")
            if len(value) > 1024:
                raise ValueError("env values must not exceed 1024 characters")
            if any(ord(character) < 32 or ord(character) == 127 for character in value):
                raise ValueError("env values must not contain control characters")
        return env

    @model_validator(mode="after")
    def validate_nesting_requires_unprivileged(self) -> "CloudLXCProvisionRequest":
        # Nesting on a privileged container weakens host isolation; only allow
        # it for unprivileged containers.
        if self.nesting is True and self.unprivileged is not True:
            raise ValueError("nesting requires unprivileged=true")
        return self


class CloudLXCProvisionResponse(BaseModel):
    new_vmid: int
    create_upid: str | None = None
    start_upid: str | None = None
    status: str


@dataclass(frozen=True, slots=True)
class _CloudNetworkLease:
    ip_id: int | None
    netbox_session: object


def _extract_upid(response: object) -> str | None:
    if isinstance(response, str):
        return response
    if isinstance(response, Mapping):
        data = response.get("data")
        if isinstance(data, str):
            return data
        if isinstance(data, Mapping):
            task_id = data.get("upid") or data.get("UPID")
            return str(task_id) if task_id is not None else None
    return None


def _task_succeeded(exitstatus: str | None) -> bool:
    return exitstatus in (None, "OK") or bool(
        exitstatus and _TASK_WARNING_STATUS_PATTERN.fullmatch(exitstatus)
    )


async def _wait_for_upid(
    proxmox: ProxmoxSession,
    node: str,
    upid: str,
    *,
    operation: Literal["create", "start"],
) -> None:
    async def _poll() -> None:
        while True:
            task_status = await get_node_task_status(proxmox, node, upid)
            status_value = getattr(task_status, "status", None)
            exitstatus = getattr(task_status, "exitstatus", None)
            if status_value == "stopped":
                if _task_succeeded(exitstatus):
                    if exitstatus not in (None, "OK"):
                        logger.warning(
                            "lxc %s task completed with %s on node=%s",
                            operation,
                            exitstatus,
                            node,
                        )
                    return
                raise ProxmoxAPIError(
                    message=f"Proxmox LXC {operation} task failed: exitstatus={exitstatus}"
                )
            await asyncio.sleep(_TASK_POLL_INTERVAL_SECONDS)

    await asyncio.wait_for(_poll(), timeout=_TASK_TIMEOUT_SECONDS)


def _is_mock_mode() -> bool:
    return os.getenv("PROXMOX_API_MODE") == "mock"


async def _get_next_vmid(proxmox: ProxmoxSession) -> int:
    """Reserve the next available VMID from the Proxmox cluster."""
    try:
        result = await resolve_async(proxmox.session.cluster.nextid.get())
    except Exception as error:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"reason": "nextid_failed", "error": str(error)},
        ) from error

    if isinstance(result, (int, str)):
        try:
            return int(result)
        except (ValueError, TypeError):
            pass
    if isinstance(result, Mapping):
        data = result.get("data")
        if data is not None:
            try:
                return int(data)
            except (ValueError, TypeError):
                pass
    raise HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Could not parse next VMID from Proxmox cluster.",
    )


def _coerce_list(raw: object) -> list[object]:
    if isinstance(raw, Mapping):
        inner = raw.get("data")
        if isinstance(inner, Sequence) and not isinstance(inner, str):
            return list(inner)
        return []
    if isinstance(raw, Sequence) and not isinstance(raw, str):
        return list(raw)
    return []


def _online_node_names(nodes_raw: object) -> list[str]:
    node_names: list[str] = []
    for item in _coerce_list(nodes_raw):
        if not isinstance(item, Mapping):
            continue
        node_status = item.get("status", "online")
        node_name = item.get("node")
        if node_name and node_status in ("online", ""):
            node_names.append(str(node_name))
    return node_names


def _storage_names(storages_raw: object) -> list[str]:
    names: list[str] = []
    for item in _coerce_list(storages_raw):
        if not isinstance(item, Mapping):
            continue
        storage_name = item.get("storage")
        if storage_name:
            names.append(str(storage_name))
    return names


def _item_value(item: object, key: str) -> object | None:
    value = getattr(item, key, None)
    if value is not None:
        return value
    if isinstance(item, Mapping):
        return item.get(key)
    return None


def _template_item(
    item: object,
    *,
    storage_name: str,
    seen_volids: set[str],
) -> CloudLXCTemplateItem | None:
    volid = _item_value(item, "volid")
    if not volid:
        return None
    volid_str = str(volid)
    if volid_str in seen_volids:
        return None
    seen_volids.add(volid_str)

    path = _item_value(item, "path")
    size = _item_value(item, "size")
    return CloudLXCTemplateItem(
        volid=volid_str,
        storage=storage_name,
        path=str(path) if path else None,
        size=size,
    )


async def _list_vztmpl_storages(
    proxmox: ProxmoxSession,
    node: str,
) -> list[str]:
    try:
        storages_raw = await resolve_async(
            proxmox.session.nodes(node).storage.get(content="vztmpl")
        )
    except Exception as err:  # noqa: BLE001
        logger.info("lxc templates: could not list storages on node=%s: %s", node, err)
        return []
    return _storage_names(storages_raw)


async def _list_storage_templates(
    proxmox: ProxmoxSession,
    node: str,
    storage_name: str,
    seen_volids: set[str],
) -> list[CloudLXCTemplateItem]:
    try:
        items = await get_node_storage_content(proxmox, node, storage_name, content="vztmpl")
    except Exception as err:  # noqa: BLE001
        logger.info("lxc templates: skipping storage %s/%s: %s", node, storage_name, err)
        return []

    templates: list[CloudLXCTemplateItem] = []
    for item in items or []:
        template = _template_item(item, storage_name=storage_name, seen_volids=seen_volids)
        if template is not None:
            templates.append(template)
    return templates


def _build_lxc_create_params(
    req: CloudLXCProvisionRequest,
    new_vmid: int,
    *,
    cloud_network: CloudNetworkConfig | None = None,
    allocated_ip: AllocatedIPAddress | None = None,
) -> dict[str, object]:
    params: dict[str, object] = {
        "vmid": new_vmid,
        "hostname": req.hostname,
        "ostemplate": req.ostemplate,
        "rootfs": f"{req.rootfs_storage}:{req.rootfs_size_gb}",
    }
    if req.memory_mb is not None:
        params["memory"] = req.memory_mb
    if req.cores is not None:
        params["cores"] = req.cores
    if req.password is not None:
        params["password"] = req.password
    if cloud_network is not None and allocated_ip is not None:
        params["net0"] = _managed_lxc_net0(cloud_network, allocated_ip)
    elif req.network is not None:
        params["net0"] = _lxc_net0(req.network)
    params.update(_lxc_optional_params(req))
    return params


def _managed_lxc_net0(
    cloud_network: CloudNetworkConfig,
    allocated_ip: AllocatedIPAddress,
) -> str:
    net0 = ["name=eth0", f"bridge={cloud_network.bridge}"]
    if cloud_network.vlan_tag is not None:
        net0.append(f"tag={cloud_network.vlan_tag}")
    net0.extend([f"ip={allocated_ip.cidr}", f"gw={cloud_network.gateway}"])
    return ",".join(net0)


def _lxc_net0(network: CloudLXCNetwork) -> str:
    net0 = ["name=eth0", f"bridge={network.bridge}"]
    if network.vlan_tag is not None:
        net0.append(f"tag={network.vlan_tag}")
    net0.append(f"ip={network.ip}")
    if network.gw is not None:
        net0.append(f"gw={network.gw}")
    if network.firewall is not None:
        net0.append(f"firewall={int(network.firewall)}")
    return ",".join(net0)


def _lxc_optional_params(req: CloudLXCProvisionRequest) -> dict[str, object]:
    params: dict[str, object] = {}
    if req.nameserver:
        params["nameserver"] = " ".join(str(address) for address in req.nameserver)
    if req.searchdomain is not None:
        params["searchdomain"] = req.searchdomain
    if req.ssh_public_keys:
        params["ssh-public-keys"] = "\n".join(req.ssh_public_keys)
    if req.unprivileged is not None:
        params["unprivileged"] = int(req.unprivileged)
    if req.unprivileged is True and req.nesting is not False:
        params["features"] = "nesting=1"
    if req.onboot is not None:
        params["onboot"] = int(req.onboot)
    if req.env:
        params["env"] = "\0".join(f"{key}={value}" for key, value in req.env.items())
    return params


def _cloud_network_http_exception(error: ValueError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=str(error),
    )


def _reject_managed_network_overrides(req: CloudLXCProvisionRequest) -> None:
    conflicting_fields = {"network", "nameserver", "searchdomain"} & req.model_fields_set
    if req.enforce_cloud_network and conflicting_fields:
        fields = ", ".join(sorted(conflicting_fields))
        raise _cloud_network_http_exception(
            ValueError(f"managed cloud network conflicts with caller fields: {fields}")
        )


def _scrub_lxc_provision_error(error: Exception, req: CloudLXCProvisionRequest) -> str:
    safe_error = str(scrub_cloud_init({"error": str(error)}).get("error", str(error)))
    sensitive_values = [req.password or "", *req.ssh_public_keys]
    for key, value in req.env.items():
        # Environment names are not sensitive, and very short values would
        # mask unrelated text in the error. Redact the full pair and any value
        # long enough to be identifying on its own.
        sensitive_values.append(f"{key}={value}")
        if len(value) >= _MIN_REDACTED_ENV_VALUE_LENGTH:
            sensitive_values.append(value)
    for sensitive_value in sorted(filter(None, sensitive_values), key=len, reverse=True):
        safe_error = safe_error.replace(sensitive_value, "***")
    return safe_error


async def _prepare_lxc_cloud_network(
    req: CloudLXCProvisionRequest,
    session: object,
) -> tuple[CloudNetworkConfig | None, AllocatedIPAddress | None, _CloudNetworkLease | None]:
    if not req.enforce_cloud_network:
        return None, None, None

    cloud_network = resolve_cloud_network()
    try:
        validate_cloud_network_configured(cloud_network)
    except ValueError as error:
        raise _cloud_network_http_exception(error) from error

    nb = await get_netbox_async_session(database_session=session)
    if cloud_network.prefix_id is None:
        raise _cloud_network_http_exception(ValueError("cloud network not configured"))
    allocated_ip = await allocate_ip(cloud_network.prefix_id, netbox_session=nb)
    return (
        cloud_network,
        allocated_ip,
        _CloudNetworkLease(
            ip_id=allocated_ip.id,
            netbox_session=nb,
        ),
    )


async def _release_lxc_cloud_network_lease(lease: _CloudNetworkLease | None) -> None:
    if lease is None or lease.ip_id is None:
        return
    await release_ip(lease.ip_id, netbox_session=lease.netbox_session)


async def _create_lxc_container(
    proxmox: ProxmoxSession,
    req: CloudLXCProvisionRequest,
    params: dict[str, object],
) -> str | None:
    create_result = await resolve_async(proxmox.session.nodes(req.target_node).lxc.post(**params))
    create_upid = _extract_upid(create_result)
    if create_upid and create_upid.startswith("UPID:") and not _is_mock_mode():
        await _wait_for_upid(
            proxmox,
            req.target_node,
            create_upid,
            operation="create",
        )
    return create_upid


async def _start_lxc_container(
    proxmox: ProxmoxSession,
    req: CloudLXCProvisionRequest,
    new_vmid: int,
) -> str | None:
    if not req.start_after_provision:
        return None
    try:
        start_result = await resolve_async(
            proxmox.session.nodes(req.target_node).lxc(new_vmid).status.start.post()
        )
    except Exception as err:  # noqa: BLE001
        logger.warning(
            "lxc provision: container vmid=%s created but start failed: %s",
            new_vmid,
            err,
        )
        return None
    start_upid = _extract_upid(start_result)
    if start_upid and start_upid.startswith("UPID:") and not _is_mock_mode():
        # The container already exists and holds its network allocation, so a
        # failed or timed-out start is reported as degraded rather than raised;
        # raising here would release an IP lease the container still uses.
        try:
            await _wait_for_upid(
                proxmox,
                req.target_node,
                start_upid,
                operation="start",
            )
        except Exception as err:  # noqa: BLE001
            logger.warning(
                "lxc provision: container vmid=%s created but start task did not succeed: %s",
                new_vmid,
                err,
            )
    return start_upid


async def _provision_lxc_on_proxmox(
    proxmox: ProxmoxSession,
    req: CloudLXCProvisionRequest,
    actor: str | None,
    *,
    cloud_network: CloudNetworkConfig | None = None,
    allocated_ip: AllocatedIPAddress | None = None,
) -> CloudLXCProvisionResponse:
    new_vmid = await _get_next_vmid(proxmox)
    params = _build_lxc_create_params(
        req,
        new_vmid,
        cloud_network=cloud_network,
        allocated_ip=allocated_ip,
    )

    logger.debug(
        "lxc provision: endpoint=%s vmid=%s node=%s ostemplate=%s rootfs=%s",
        req.endpoint_id,
        new_vmid,
        req.target_node,
        req.ostemplate,
        params["rootfs"],
    )

    create_upid = await _create_lxc_container(proxmox, req, params)
    start_upid = await _start_lxc_container(proxmox, req, new_vmid)

    logger.info(
        "lxc provision: success endpoint=%s vmid=%s node=%s actor=%s",
        req.endpoint_id,
        new_vmid,
        req.target_node,
        actor or "proxbox-api",
    )
    return CloudLXCProvisionResponse(
        new_vmid=new_vmid,
        create_upid=create_upid,
        start_upid=start_upid,
        status="started" if req.start_after_provision else "stopped",
    )


@router.get("/lxc/templates", response_model=list[CloudLXCTemplateItem])
async def list_lxc_templates(
    session: SessionDep,
    endpoint_id: int = Query(ge=1),
) -> list[CloudLXCTemplateItem]:
    """List available LXC CT templates from all storages on the given Proxmox endpoint.

    This is a read-only discovery route, so it resolves the endpoint through
    ``_endpoint_for_read`` (existence + ``enabled``) — the same read gate the
    sibling QEMU template route uses — instead of the write gate ``_gate``.
    Listing templates must NOT require ``ProxmoxEndpoint.allow_writes=True``;
    that flag only guards mutating verbs (see ``provision_lxc`` below).
    """
    endpoint = await _endpoint_for_read(session, endpoint_id)

    proxmox: ProxmoxSession | None = None
    try:
        proxmox = await _open_proxmox_session(endpoint)

        nodes_raw = await resolve_async(proxmox.session.nodes.get())
        node_names = _online_node_names(nodes_raw)
        if not node_names:
            return []

        # Use the first online node to discover storages with vztmpl content
        node = node_names[0]
        storage_names = await _list_vztmpl_storages(proxmox, node)

        templates: list[CloudLXCTemplateItem] = []
        seen_volids: set[str] = set()
        for storage_name in storage_names:
            templates.extend(
                await _list_storage_templates(proxmox, node, storage_name, seen_volids)
            )

        return templates
    finally:
        if proxmox is not None:
            await proxmox.aclose()


@router.post(
    "/lxc/provision",
    response_model=CloudLXCProvisionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def provision_lxc(
    req: CloudLXCProvisionRequest,
    session: SessionDep,
    actor: Annotated[str | None, Header(alias="X-Proxbox-Actor")] = None,
) -> CloudLXCProvisionResponse | JSONResponse:
    """Create an LXC container on the given Proxmox endpoint.

    Auto-allocates a VMID via Proxmox ``/cluster/nextid``.  The caller
    provides the hostname, ostemplate path, rootfs storage/size, and compute
    resources; the endpoint's ``allow_writes`` flag must be enabled.
    """
    gated = await _gate(session, req.endpoint_id)
    if isinstance(gated, JSONResponse):
        return gated

    proxmox: ProxmoxSession | None = None
    cloud_network: CloudNetworkConfig | None = None
    allocated_ip: AllocatedIPAddress | None = None
    lease: _CloudNetworkLease | None = None
    try:
        _reject_managed_network_overrides(req)
        cloud_network, allocated_ip, lease = await _prepare_lxc_cloud_network(req, session)
        proxmox = await _open_proxmox_session(gated)
        return await _provision_lxc_on_proxmox(
            proxmox,
            req,
            actor,
            cloud_network=cloud_network,
            allocated_ip=allocated_ip,
        )
    except HTTPException:
        # The NetBox IP allocation happens before Proxmox creation; release it
        # when any later validation or Proxmox step aborts the container create.
        await _release_lxc_cloud_network_lease(lease)
        raise
    except Exception as error:  # noqa: BLE001
        # Best-effort rollback keeps a failed LXC create from consuming a
        # customer-network IP when Proxmox rejects the request after allocation.
        await _release_lxc_cloud_network_lease(lease)
        # Scrub the cloud-init password (Proxmox `password`) out of the error
        # text before it reaches the log or the client 502 body — parity with
        # the QEMU provision path (the LXC create carries `password` too).
        safe_error = _scrub_lxc_provision_error(error, req)
        logger.warning("lxc provision failed endpoint=%s: %s", req.endpoint_id, safe_error)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"reason": "lxc_provision_failed", "error": safe_error},
        ) from error
    finally:
        if proxmox is not None:
            await proxmox.aclose()
