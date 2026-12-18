"""Shared endpoint authority helpers for Cloud mutation routes."""

from __future__ import annotations

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse

from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.database import ProxmoxEndpoint
from proxbox_api.utils.async_compat import maybe_await as _maybe_await


async def refresh_endpoint_snapshot(
    session: SessionDep,
    endpoint_id: int,
) -> ProxmoxEndpoint:
    """Force an authoritative read and return detached endpoint authority."""

    endpoint = await _maybe_await(session.get(ProxmoxEndpoint, endpoint_id))
    if not isinstance(endpoint, ProxmoxEndpoint):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "endpoint_not_found",
                "endpoint_id": endpoint_id,
                "message": "The persisted Proxmox endpoint does not exist.",
            },
        )
    await _maybe_await(session.refresh(endpoint))
    endpoint_snapshot = ProxmoxEndpoint.model_validate(endpoint.model_dump())
    if not endpoint_snapshot.enabled:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "endpoint_disabled",
                "endpoint_id": endpoint_id,
                "message": "The persisted Proxmox endpoint is disabled.",
            },
        )
    return endpoint_snapshot


def endpoint_writes_gate(endpoint: ProxmoxEndpoint) -> JSONResponse | None:
    """Apply the broad write gate to one authoritative endpoint snapshot."""

    if endpoint.allow_writes:
        return None
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={
            "reason": "endpoint_writes_disabled",
            "detail": (
                "Operational verbs are disabled on this endpoint. Enable "
                "ProxmoxEndpoint.allow_writes on the NetBox side after "
                "granting core.run_proxmox_action to the operator group."
            ),
            "endpoint_id": endpoint.id,
        },
    )
