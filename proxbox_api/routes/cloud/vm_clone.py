"""Typed template cloning without Cloud-Init configuration or VM start."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from proxbox_api.constants import NODE_PATTERN
from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.routes.cloud.nested_guest import close_session, error_response, response_mapping
from proxbox_api.routes.cloud.provision import (
    _ClonePlan,
    _cloud_provision_gate,
    _extract_task_id,
    _is_upid,
    _relocate_vm_disks,
    _resolve_template_node,
    _should_wait_for_upid,
    _storage_supports_cross_node_clone,
    _wait_for_upid,
)
from proxbox_api.routes.proxmox_actions import _open_proxmox_session
from proxbox_api.session.proxmox import ProxmoxSession
from proxbox_api.utils.async_compat import maybe_await

router = APIRouter()

_VM_NAME_PATTERN = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$"
_STORAGE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
_TAG_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"
_CLOUD_INIT_KEYS = frozenset(
    {
        "ciuser",
        "cipassword",
        "sshkeys",
        "nameserver",
        "searchdomain",
        "cicustom",
    }
)


class TemplateCloneRequest(BaseModel):
    """Validated template clone request with no Cloud-Init surface."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int = Field(ge=1)
    source_vmid: int = Field(ge=100, le=999_999_999)
    source_node: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        pattern=NODE_PATTERN,
    )
    target_node: str = Field(min_length=1, max_length=255, pattern=NODE_PATTERN)
    new_vmid: int | None = Field(default=None, ge=100, le=999_999_999)
    name: str = Field(min_length=1, max_length=63, pattern=_VM_NAME_PATTERN)
    storage: str | None = Field(default=None, min_length=1, max_length=64, pattern=_STORAGE_PATTERN)
    full: bool = True
    description: str | None = Field(default=None, max_length=512)
    tags: list[str] = Field(default_factory=list, max_length=16)

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, value: list[str]) -> list[str]:
        """Normalize and validate unique Proxmox tags."""
        normalized = [item.strip().lower() for item in value]
        if len(set(normalized)) != len(normalized):
            raise ValueError("tags must be unique")
        if any(not item or re.fullmatch(_TAG_PATTERN, item) is None for item in normalized):
            raise ValueError(
                "tags must contain only lowercase letters, numbers, dot, underscore, or dash"
            )
        return normalized


class TemplateCloneResponse(BaseModel):
    """Stopped clone result and every dispatched Proxmox task identifier."""

    model_config = ConfigDict(extra="forbid")

    vmid: int
    node: str
    task_upids: list[str]
    status: str = "stopped"


@dataclass(frozen=True, slots=True)
class _CloneAdapter:
    """Compatibility shape consumed by the shared provision clone helpers."""

    template_vmid: int
    target_node: str
    storage: str | None
    new_vmid: int
    new_name: str
    full_clone: bool


def _next_vmid_value(payload: object) -> int | None:
    value = payload.get("data") if isinstance(payload, Mapping) else payload
    try:
        vmid = int(value)
    except (TypeError, ValueError):
        return None
    return vmid if 100 <= vmid <= 999_999_999 else None


async def _next_vmid(proxmox: ProxmoxSession) -> int:
    try:
        payload = await maybe_await(proxmox.session.cluster.nextid.get())
    except Exception as error:  # noqa: BLE001 - fixed response excludes upstream text
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"reason": "nextid_failed"},
        ) from error
    vmid = _next_vmid_value(payload)
    if vmid is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"reason": "nextid_invalid"},
        )
    return vmid


async def _source_node(
    proxmox: ProxmoxSession,
    request: TemplateCloneRequest,
    adapter: _CloneAdapter,
) -> str:
    source_node = request.source_node
    if source_node is None:
        source_node = await _resolve_template_node(proxmox, adapter)  # type: ignore[arg-type]
    try:
        config = await maybe_await(
            proxmox.session.nodes(source_node).qemu(request.source_vmid).config.get()
        )
    except Exception as error:  # noqa: BLE001 - fixed response excludes upstream text
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"reason": "source_vmid_not_found", "source_vmid": request.source_vmid},
        ) from error
    template = response_mapping(config).get("template")
    if template not in (True, 1, "1"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"reason": "source_vm_not_template", "source_vmid": request.source_vmid},
        )
    return source_node


async def _clone_plan(
    proxmox: ProxmoxSession,
    request: TemplateCloneRequest,
    adapter: _CloneAdapter,
) -> _ClonePlan:
    source_node = await _source_node(proxmox, request, adapter)
    if source_node == request.target_node or request.storage is None:
        return _ClonePlan(template_node=source_node, needs_relocation=False)
    shared = await _storage_supports_cross_node_clone(
        proxmox,
        template_node=source_node,
        target_node=request.target_node,
        storage=request.storage,
    )
    return _ClonePlan(template_node=source_node, needs_relocation=not shared)


async def _dispatch_clone(
    proxmox: ProxmoxSession,
    request: TemplateCloneRequest,
    adapter: _CloneAdapter,
    plan: _ClonePlan,
) -> str:
    payload = _clone_payload(request, adapter, plan)
    try:
        result = await maybe_await(
            proxmox.session.nodes(plan.template_node)
            .qemu(request.source_vmid)
            .clone.post(**payload)
        )
    except Exception as error:  # noqa: BLE001 - fixed response excludes upstream text
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"reason": "clone_dispatch_failed", "vmid": adapter.new_vmid},
        ) from error
    return await _validated_clone_upid(proxmox, plan, adapter.new_vmid, result)


def _clone_payload(
    request: TemplateCloneRequest,
    adapter: _CloneAdapter,
    plan: _ClonePlan,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "newid": adapter.new_vmid,
        "name": request.name,
        "target": request.target_node,
        "full": 1 if request.full else 0,
    }
    if request.storage and not plan.needs_relocation:
        payload["storage"] = request.storage
    if request.description is not None:
        payload["description"] = request.description
    assert not (_CLOUD_INIT_KEYS & payload.keys())
    assert not any(str(key).startswith("ipconfig") for key in payload)
    return payload


async def _validated_clone_upid(
    proxmox: ProxmoxSession,
    plan: _ClonePlan,
    vmid: int,
    result: object,
) -> str:
    upid = _extract_task_id(result)
    if not _is_upid(upid):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"reason": "clone_upid_missing", "vmid": vmid},
        )
    assert upid is not None
    if _should_wait_for_upid():
        await _wait_for_upid(proxmox, plan.template_node, upid)
    return upid


async def _write_tags(
    proxmox: ProxmoxSession,
    *,
    request: TemplateCloneRequest,
    vmid: int,
) -> str | None:
    if not request.tags:
        return None
    config_api = proxmox.session.nodes(request.target_node).qemu(vmid).config
    config = response_mapping(await maybe_await(config_api.get(current=1)))
    digest = config.get("digest")
    if not isinstance(digest, str) or not digest:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"reason": "vm_config_digest_missing", "vmid": vmid},
        )
    try:
        result = await maybe_await(config_api.put(tags=";".join(request.tags), digest=digest))
    except Exception as error:  # noqa: BLE001 - config PUT is never retried
        if _is_digest_conflict(error):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"reason": "vm_config_digest_conflict", "vmid": vmid},
            ) from None
        raise
    upid = _extract_task_id(result)
    if _is_upid(upid) and _should_wait_for_upid():
        assert upid is not None
        await _wait_for_upid(proxmox, request.target_node, upid)
    return upid if _is_upid(upid) else None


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


@router.post("/vm/clone", response_model=TemplateCloneResponse)
async def clone_template_without_cloud_init(
    request: TemplateCloneRequest,
    session: SessionDep,
    actor: Annotated[str, Header(alias="X-Proxbox-Actor", min_length=1)],
) -> TemplateCloneResponse | JSONResponse:
    """Clone a template and leave the resulting VM stopped and unconfigured."""
    endpoint = await _cloud_provision_gate(session, request.endpoint_id)
    if isinstance(endpoint, JSONResponse):
        return endpoint
    _ = actor
    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception:  # noqa: BLE001 - fixed response excludes credential-bearing detail
        return error_response(
            502, "proxmox_session_failed", "The Proxmox session could not be opened."
        )
    try:
        vmid = request.new_vmid or await _next_vmid(proxmox)
        adapter = _CloneAdapter(
            template_vmid=request.source_vmid,
            target_node=request.target_node,
            storage=request.storage,
            new_vmid=vmid,
            new_name=request.name,
            full_clone=request.full,
        )
        plan = await _clone_plan(proxmox, request, adapter)
        clone_upid = await _dispatch_clone(proxmox, request, adapter, plan)
        relocate_upids = await _relocate_vm_disks(
            proxmox,
            adapter,  # type: ignore[arg-type]
            plan,
            clone_upid,
        )
        tag_upid = await _write_tags(proxmox, request=request, vmid=vmid)
        tasks = [clone_upid, *relocate_upids]
        if tag_upid is not None:
            tasks.append(tag_upid)
        return TemplateCloneResponse(vmid=vmid, node=request.target_node, task_upids=tasks)
    finally:
        await close_session(proxmox)
