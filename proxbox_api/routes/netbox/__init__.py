"""NetBox route handlers for endpoint and status operations."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select

from proxbox_api.credential_writes import (
    CredentialWritePermit,
    commit_credential_write,
    prepare_credential_write,
)
from proxbox_api.credentials import selected_key_source
from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.database import NetBoxEndpoint
from proxbox_api.dependencies import NetBoxSessionDep
from proxbox_api.exception import ProxboxException
from proxbox_api.netbox_base_path import normalize_base_path
from proxbox_api.netbox_probe import NetBoxProbeResult, probe_netbox_endpoint
from proxbox_api.session.netbox import invalidate_netbox_api_cache
from proxbox_api.settings_client import get_settings, invalidate_settings_cache
from proxbox_api.ssrf import clear_endpoint_cache, pre_allow_endpoint_hosts, validate_endpoint_host
from proxbox_api.utils.async_compat import maybe_await as _maybe_await

router = APIRouter()


class NetBoxEndpointCreate(BaseModel):
    name: str = Field(max_length=255)
    ip_address: str = Field(max_length=45)
    domain: str = Field(default="", max_length=255)
    port: int = Field(default=443, ge=1, le=65535)
    base_path: str = Field(default="", max_length=255)
    token_version: str = Field(default="v1", max_length=2)
    token_key: str | None = Field(default=None, max_length=1000)
    token: str = Field(max_length=1000)
    verify_ssl: bool = True
    enabled: bool = True


class NetBoxEndpointUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    ip_address: str | None = Field(default=None, max_length=45)
    domain: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    base_path: str | None = Field(default=None, max_length=255)
    token_version: str | None = Field(default=None, max_length=2)
    token_key: str | None = Field(default=None, max_length=1000)
    token: str | None = Field(default=None, max_length=1000)
    verify_ssl: bool | None = None
    enabled: bool | None = None


class NetBoxEndpointResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int | None = None
    name: str
    ip_address: str
    domain: str
    port: int
    base_path: str = ""
    token_version: str
    verify_ssl: bool
    enabled: bool
    probe: NetBoxProbeResult | None = None


async def _endpoint_response_with_probe(endpoint: NetBoxEndpoint) -> NetBoxEndpointResponse:
    response = NetBoxEndpointResponse.model_validate(endpoint)
    probe = await probe_netbox_endpoint(endpoint)
    return response.model_copy(update={"probe": probe})


def _normalize_netbox_endpoint_fields(nb: NetBoxEndpoint) -> None:
    try:
        nb.base_path = normalize_base_path(nb.base_path)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=f"Invalid base_path: {error}.") from error
    nb.token_version = (nb.token_version or "v1").strip().lower()
    if nb.token_version not in ("v1", "v2"):
        raise HTTPException(
            status_code=400,
            detail="Invalid token_version. Must be 'v1' or 'v2'.",
        )
    if nb.token_version == "v1":
        nb.token_key = None
    elif nb.token_key is not None:
        stripped = nb.token_key.strip()
        nb.token_key = stripped if stripped else None
    nb.token = (nb.token or "").strip()


def _validate_netbox_credentials(nb: NetBoxEndpoint) -> None:
    secret = (nb.token or "").strip()
    key = (nb.token_key or "").strip() if nb.token_key else ""
    if nb.token_version == "v1":
        if not secret:
            raise HTTPException(
                status_code=400,
                detail="token is required for NetBox API token v1",
            )
        nb.token = secret
        return
    if not secret or not key:
        raise HTTPException(
            status_code=400,
            detail="token_key and token (secret) must both be set for NetBox API token v2",
        )
    nb.token = secret
    nb.token_key = key


_SECRET_FIELDS = frozenset({"token", "token_key"})
_CONNECTION_FIELDS = (
    "name",
    "ip_address",
    "domain",
    "port",
    "base_path",
    "token_version",
    "verify_ssl",
    "enabled",
)
_PLUGIN_KEY_CREDENTIAL_CONFLICT = (
    "NetBox service credentials cannot be stored with the selected plugin encryption key "
    "because that key depends on these credentials. Configure PROXBOX_ENCRYPTION_KEY or "
    "an independent local key file, then retry."
)


def _stored_connection_snapshot(endpoint: NetBoxEndpoint) -> dict[str, object] | None:
    """Return the persisted connection inputs, or None when secrets are unreadable.

    Stored secrets are decrypted for comparison because encryption is not
    deterministic. Decryption can perform a plugin-key authority request, so
    callers run this outside the event loop.
    """
    snapshot: dict[str, object] = {field: getattr(endpoint, field) for field in _CONNECTION_FIELDS}
    try:
        snapshot["token"] = endpoint.get_decrypted_token() or None
        snapshot["token_key"] = endpoint.get_decrypted_token_key() or None
    except Exception:  # noqa: BLE001 - unreadable secrets always count as a change
        return None
    return snapshot


def _requested_connection_snapshot(
    endpoint: NetBoxEndpoint, stored: dict[str, object], replaced: set[str]
) -> dict[str, object]:
    """Return the connection inputs after an in-memory update, without decryption."""
    snapshot: dict[str, object] = {field: getattr(endpoint, field) for field in _CONNECTION_FIELDS}
    for field in _SECRET_FIELDS:
        snapshot[field] = (getattr(endpoint, field) or None) if field in replaced else stored[field]
    return snapshot


def _reject_plugin_key_credential_change() -> None:
    """Refuse the circular dependency between service credentials and their key."""
    if selected_key_source() == "plugin":
        raise HTTPException(status_code=409, detail=_PLUGIN_KEY_CREDENTIAL_CONFLICT)


def _prepare_netbox_endpoint_update(
    endpoint: NetBoxEndpoint,
    update_data: dict[str, object],
    stored: dict[str, object] | None,
) -> tuple[NetBoxEndpoint, tuple[str, str | None], dict[str, object] | None, bool]:
    """Build a detached candidate while retaining the persisted ciphertext."""
    stored_ciphertext = (endpoint.token, endpoint.token_key)
    candidate_values = {
        field: getattr(endpoint, field) for field in NetBoxEndpoint.model_fields if field != "id"
    }
    candidate_values.update(update_data)
    candidate = NetBoxEndpoint(**candidate_values)
    _normalize_netbox_endpoint_fields(candidate)
    _validate_netbox_credentials(candidate)
    replaced_secrets = set(update_data) & _SECRET_FIELDS
    if "token_version" in update_data and candidate.token_version == "v1":
        replaced_secrets.add("token_key")
    if stored is None:
        return candidate, stored_ciphertext, None, True

    requested = _requested_connection_snapshot(candidate, stored, replaced_secrets)
    credentials_changed = any(stored[field] != requested[field] for field in _SECRET_FIELDS)
    return candidate, stored_ciphertext, requested, credentials_changed


def _store_updated_netbox_credentials(
    endpoint: NetBoxEndpoint,
    stored: dict[str, object] | None,
    requested: dict[str, object] | None,
    stored_ciphertext: tuple[str, str | None],
    permit: CredentialWritePermit | None,
) -> None:
    """Encrypt changed credentials and preserve ciphertext for unchanged values."""
    if stored is None or requested is None:
        assert permit is not None
        encryptor = lambda value: permit.encrypt(  # noqa: E731
            value, plugin_conflict_detail=_PLUGIN_KEY_CREDENTIAL_CONFLICT
        )
        endpoint.set_encrypted_token(endpoint.token, encryptor=encryptor)
        if endpoint.token_key:
            endpoint.set_encrypted_token_key(endpoint.token_key, encryptor=encryptor)
        return

    if stored["token"] != requested["token"]:
        assert permit is not None
        endpoint.set_encrypted_token(
            str(requested["token"] or ""),
            encryptor=lambda value: permit.encrypt(
                value, plugin_conflict_detail=_PLUGIN_KEY_CREDENTIAL_CONFLICT
            ),
        )
    else:
        endpoint.token = stored_ciphertext[0]
    if stored["token_key"] != requested["token_key"]:
        assert permit is not None
        endpoint.set_encrypted_token_key(
            requested["token_key"],
            encryptor=lambda value: permit.encrypt(
                value, plugin_conflict_detail=_PLUGIN_KEY_CREDENTIAL_CONFLICT
            ),
        )
    else:
        endpoint.token_key = stored_ciphertext[1]


def _apply_netbox_candidate(endpoint: NetBoxEndpoint, candidate: NetBoxEndpoint) -> None:
    """Copy a validated, encrypted detached candidate onto the persistent row."""
    for field in NetBoxEndpoint.model_fields:
        if field != "id":
            setattr(endpoint, field, getattr(candidate, field))


@router.post("/endpoint", response_model=NetBoxEndpointResponse)
async def create_netbox_endpoint(
    netbox: NetBoxEndpointCreate, session: SessionDep
) -> NetBoxEndpointResponse:
    existing_any_result = await _maybe_await(session.exec(select(NetBoxEndpoint)))
    existing_any = existing_any_result.first()
    if existing_any:
        raise HTTPException(status_code=400, detail="Only one NetBox endpoint is allowed")

    existing_name_result = await _maybe_await(
        session.exec(select(NetBoxEndpoint).where(NetBoxEndpoint.name == netbox.name))
    )
    if existing_name_result.first():
        raise HTTPException(status_code=400, detail="NetBox endpoint name already exists")

    request_allowed_hosts = pre_allow_endpoint_hosts(
        netbox.ip_address, netbox.domain or "", source="NetBox"
    )

    settings = await asyncio.to_thread(get_settings)
    ip_safe, ip_reason = await asyncio.to_thread(
        validate_endpoint_host,
        netbox.ip_address,
        settings,
        request_allowed_hosts=request_allowed_hosts,
    )
    if not ip_safe:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid IP address: {ip_reason}. Adjust SSRF settings in ProxboxPluginSettings.",
        )

    if netbox.domain:
        domain_safe, domain_reason = await asyncio.to_thread(
            validate_endpoint_host,
            netbox.domain,
            settings,
            request_allowed_hosts=request_allowed_hosts,
        )
        if not domain_safe:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid domain: {domain_reason}. Adjust SSRF settings in ProxboxPluginSettings.",
            )

    db_endpoint = NetBoxEndpoint(**netbox.model_dump())
    _normalize_netbox_endpoint_fields(db_endpoint)
    _validate_netbox_credentials(db_endpoint)
    _reject_plugin_key_credential_change()
    permit = await prepare_credential_write(session)

    encryptor = lambda value: permit.encrypt(  # noqa: E731
        value, plugin_conflict_detail=_PLUGIN_KEY_CREDENTIAL_CONFLICT
    )
    db_endpoint.set_encrypted_token(db_endpoint.token, encryptor=encryptor)
    if db_endpoint.token_key:
        db_endpoint.set_encrypted_token_key(db_endpoint.token_key, encryptor=encryptor)

    session.add(db_endpoint)
    await commit_credential_write(session, permit)
    await _maybe_await(session.refresh(db_endpoint))
    clear_endpoint_cache()
    await invalidate_netbox_api_cache(db_endpoint.id)
    invalidate_settings_cache()
    return await _endpoint_response_with_probe(db_endpoint)


@router.get("/endpoint", response_model=list[NetBoxEndpointResponse])
async def get_netbox_endpoints(
    session: SessionDep, offset: int = 0, limit: Annotated[int, Query(le=100)] = 100
) -> list[NetBoxEndpointResponse]:
    result = await _maybe_await(session.exec(select(NetBoxEndpoint).offset(offset).limit(limit)))
    netbox_endpoints = result.all()
    return [NetBoxEndpointResponse.model_validate(ep) for ep in netbox_endpoints]


GetNetBoxEndpoint = Annotated[list[NetBoxEndpointResponse], Depends(get_netbox_endpoints)]


@router.get("/endpoint/{netbox_id}", response_model=NetBoxEndpointResponse)
async def get_netbox_endpoint(netbox_id: int, session: SessionDep) -> NetBoxEndpointResponse:
    netbox_endpoint = await _maybe_await(session.get(NetBoxEndpoint, netbox_id))
    if not netbox_endpoint:
        raise HTTPException(status_code=404, detail="Netbox Endpoint not found")
    return NetBoxEndpointResponse.model_validate(netbox_endpoint)


@router.get("/endpoint/{netbox_id}/probe", response_model=NetBoxProbeResult)
async def probe_netbox_endpoint_route(netbox_id: int, session: SessionDep) -> NetBoxProbeResult:
    netbox_endpoint = await _maybe_await(session.get(NetBoxEndpoint, netbox_id))
    if not netbox_endpoint:
        raise HTTPException(status_code=404, detail="NetBox Endpoint not found")
    return await probe_netbox_endpoint(netbox_endpoint)


@router.put("/endpoint/{netbox_id}", response_model=NetBoxEndpointResponse)
async def update_netbox_endpoint(
    netbox_id: int, netbox: NetBoxEndpointUpdate, session: SessionDep
) -> NetBoxEndpointResponse:
    db_netbox = await _maybe_await(session.get(NetBoxEndpoint, netbox_id))
    if not db_netbox:
        raise HTTPException(status_code=404, detail="NetBox Endpoint not found")

    update_data = netbox.model_dump(exclude_unset=True)

    request_allowed_hosts = pre_allow_endpoint_hosts(
        update_data.get("ip_address", ""),
        update_data.get("domain", ""),
        source="NetBox",
    )

    settings = await asyncio.to_thread(get_settings)
    if "ip_address" in update_data:
        ip_safe, ip_reason = await asyncio.to_thread(
            validate_endpoint_host,
            update_data["ip_address"],
            settings,
            request_allowed_hosts=request_allowed_hosts,
        )
        if not ip_safe:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid IP address: {ip_reason}. Adjust SSRF settings in ProxboxPluginSettings.",
            )

    if "domain" in update_data and update_data["domain"]:
        domain_safe, domain_reason = await asyncio.to_thread(
            validate_endpoint_host,
            update_data["domain"],
            settings,
            request_allowed_hosts=request_allowed_hosts,
        )
        if not domain_safe:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid domain: {domain_reason}. Adjust SSRF settings in ProxboxPluginSettings.",
            )

    if "token" in update_data:
        update_data["token"] = (update_data["token"] or "").strip()

    stored = await asyncio.to_thread(_stored_connection_snapshot, db_netbox)
    candidate, stored_ciphertext, requested, credentials_changed = _prepare_netbox_endpoint_update(
        db_netbox, update_data, stored
    )
    if stored is not None and stored == requested:
        # The plugin pushes its unchanged endpoint before every sync. Re-encrypting,
        # committing, or invalidating here would retire the selected plugin-key
        # authority and fail every later key request until restart.
        await _maybe_await(session.refresh(db_netbox))
        return await _endpoint_response_with_probe(db_netbox)

    if credentials_changed and selected_key_source() == "plugin":
        await _maybe_await(session.rollback())
        raise HTTPException(status_code=409, detail=_PLUGIN_KEY_CREDENTIAL_CONFLICT)

    permit = await prepare_credential_write(session) if credentials_changed else None
    _store_updated_netbox_credentials(candidate, stored, requested, stored_ciphertext, permit)
    _apply_netbox_candidate(db_netbox, candidate)

    session.add(db_netbox)
    if permit is None:
        await _maybe_await(session.commit())
    else:
        await commit_credential_write(session, permit)
    await _maybe_await(session.refresh(db_netbox))
    clear_endpoint_cache()
    await invalidate_netbox_api_cache(db_netbox.id)
    invalidate_settings_cache()
    return await _endpoint_response_with_probe(db_netbox)


@router.delete("/endpoint/{netbox_id}")
async def delete_netbox_endpoint(netbox_id: int, session: SessionDep) -> dict:
    netbox_endpoint = await _maybe_await(session.get(NetBoxEndpoint, netbox_id))
    if not netbox_endpoint:
        raise HTTPException(status_code=404, detail="Netbox Endpoint not found.")
    deleted_id = netbox_endpoint.id
    await _maybe_await(session.delete(netbox_endpoint))
    await _maybe_await(session.commit())
    clear_endpoint_cache()
    await invalidate_netbox_api_cache(deleted_id)
    invalidate_settings_cache()
    return {"message": "NetBox Endpoint deleted."}


@router.get("/status")
async def netbox_status(netbox_session: NetBoxSessionDep):
    """
    ### Asynchronously retrieves the status of the Netbox session.

    **Returns:**
    - The status of the Netbox session.
    """

    try:
        return await netbox_session.status()
    except Exception as error:
        raise ProxboxException(
            message="Error fetching status from NetBox API.",
            python_exception=str(error),
        )


@router.get("/openapi")
async def netbox_openapi(netbox_session: NetBoxSessionDep):
    """
    ### Fetches the OpenAPI documentation from the Netbox session.

    **Returns:**
    - **dict:** The OpenAPI documentation retrieved from the Netbox session.
    """

    try:
        output = await netbox_session.openapi()
        return output
    except Exception as error:
        raise ProxboxException(
            message="Error fetching OpenAPI documentation from NetBox API.",
            python_exception=str(error),
        )
