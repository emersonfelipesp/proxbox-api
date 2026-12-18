"""Typed Proxmox ISO download-from-URL route."""

from __future__ import annotations

import asyncio
import re
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from proxbox_api.constants import NODE_PATTERN
from proxbox_api.database import AsyncDatabaseSessionDep as SessionDep
from proxbox_api.logger import logger
from proxbox_api.routes.cloud.endpoint_authority import (
    endpoint_writes_gate,
    refresh_endpoint_snapshot,
)
from proxbox_api.routes.proxmox_actions import _open_proxmox_session
from proxbox_api.session.netbox import get_netbox_async_session
from proxbox_api.settings_client import get_settings
from proxbox_api.ssrf import validate_endpoint_url
from proxbox_api.utils.async_compat import maybe_await

router = APIRouter()

_MAX_FAILURE_DETAIL = 256
_URL_PATTERN = re.compile(r"https?://[^\s]+", re.IGNORECASE)


class StorageDownloadURLRequest(BaseModel):
    """Validated ISO download request for one persisted Proxmox endpoint."""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int = Field(..., ge=1)
    node: str = Field(..., min_length=1, max_length=255, pattern=NODE_PATTERN)
    storage: str = Field(
        ...,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z][A-Za-z0-9\-_.]*$",
    )
    url: str = Field(..., min_length=1, max_length=2048)
    filename: str = Field(..., min_length=1, max_length=255)
    content: Literal["iso"] = "iso"
    checksum: str = Field(..., pattern=r"^[0-9a-f]+$")
    checksum_algorithm: Literal["sha256", "sha512"]

    @field_validator("url")
    @classmethod
    def validate_https_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("url must be an absolute HTTPS URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("url must not contain userinfo")
        if parsed.port not in (None, 443):
            raise ValueError("url must not specify a port other than 443")
        return value

    @field_validator("filename")
    @classmethod
    def validate_iso_filename(cls, value: str) -> str:
        if "/" in value or "\\" in value or ".." in value:
            raise ValueError("filename must not contain path separators or '..'")
        if not value.endswith(".iso"):
            raise ValueError("filename must end in '.iso'")
        return value

    @model_validator(mode="after")
    def validate_checksum_length(self) -> StorageDownloadURLRequest:
        required_length = 64 if self.checksum_algorithm == "sha256" else 128
        if len(self.checksum) != required_length:
            raise ValueError(
                f"checksum must contain {required_length} lowercase hexadecimal characters "
                f"for {self.checksum_algorithm}"
            )
        return self


class StorageDownloadURLResponse(BaseModel):
    """Accepted Proxmox ISO download task."""

    model_config = ConfigDict(extra="forbid")

    upid: str
    node: str
    storage: str
    filename: str
    volid: str


def _redact_url_query(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        trailing = ""
        while raw and raw[-1] in ".,;)]}":
            trailing = raw[-1] + trailing
            raw = raw[:-1]
        parsed = urlsplit(raw)
        if not parsed.query:
            return raw + trailing
        redacted = urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, "[REDACTED]", parsed.fragment)
        )
        return redacted + trailing

    return _URL_PATTERN.sub(replace, value)


def _bounded_failure_detail(error: Exception) -> str:
    detail = _redact_url_query(str(error)).replace("\r", " ").replace("\n", " ")
    detail = detail[:_MAX_FAILURE_DETAIL].strip()
    return detail or "The Proxmox ISO download failed."


def _error_response(status_code: int, reason: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"reason": reason, "detail": detail},
    )


@router.post(
    "/storage/download-url",
    response_model=StorageDownloadURLResponse,
    status_code=status.HTTP_201_CREATED,
)
async def download_storage_iso(
    req: StorageDownloadURLRequest,
    session: SessionDep,
) -> StorageDownloadURLResponse | JSONResponse:
    """Dispatch one verified-certificate Proxmox ISO download task."""

    endpoint = await refresh_endpoint_snapshot(session, req.endpoint_id)
    denied = endpoint_writes_gate(endpoint)
    if denied is not None:
        return denied

    try:
        netbox = await get_netbox_async_session(database_session=session)
        settings = await asyncio.to_thread(get_settings, netbox)
    except Exception:  # noqa: BLE001 - settings transport details stay private
        return _error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "download_allowlist_unavailable",
            "The storage download allowlist is unavailable.",
        )

    hostname = (urlsplit(req.url).hostname or "").lower()
    if not hostname or hostname not in settings["storage_download_allowed_hosts"]:
        return _error_response(
            status.HTTP_403_FORBIDDEN,
            "download_host_not_allowed",
            "The download host is not on the storage download allowlist.",
        )

    safe, _reason = validate_endpoint_url(req.url, settings)
    if not safe:
        return _error_response(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "download_url_rejected",
            "The download URL was rejected by endpoint safety policy.",
        )

    try:
        proxmox = await _open_proxmox_session(endpoint)
    except Exception:  # noqa: BLE001 - credential-bearing session errors stay private
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "proxmox_session_unavailable",
            "The Proxmox API session is unavailable.",
        )

    try:
        sdk_session = proxmox.session
        if sdk_session is None:
            return _error_response(
                status.HTTP_502_BAD_GATEWAY,
                "proxmox_session_unavailable",
                "The Proxmox API session is unavailable.",
            )
        try:
            result = await maybe_await(
                sdk_session.nodes(req.node)
                .storage(f"{req.storage}/download-url")
                .post(
                    content="iso",
                    filename=req.filename,
                    url=req.url,
                    checksum=req.checksum,
                    **{
                        "checksum-algorithm": req.checksum_algorithm,
                        "verify-certificates": 1,
                    },
                )
            )
        except Exception as error:  # noqa: BLE001 - normalize the SDK boundary
            return _error_response(
                status.HTTP_502_BAD_GATEWAY,
                "proxmox_download_failed",
                _bounded_failure_detail(error),
            )

        if not isinstance(result, str) or not result.startswith("UPID:"):
            return _error_response(
                status.HTTP_502_BAD_GATEWAY,
                "proxmox_invalid_response",
                "Proxmox did not return a valid download task UPID.",
            )

        logger.info(
            "Proxmox ISO download dispatched endpoint_id=%s node=%s storage=%s url_host=%s filename=%s upid=%s",
            req.endpoint_id,
            req.node,
            req.storage,
            urlsplit(req.url).hostname,
            req.filename,
            result,
        )
        return StorageDownloadURLResponse(
            upid=result,
            node=req.node,
            storage=req.storage,
            filename=req.filename,
            volid=f"{req.storage}:iso/{req.filename}",
        )
    finally:
        try:
            await proxmox.aclose()
        except Exception as error:  # noqa: BLE001 - cleanup must not mask the route result
            logger.warning(
                "Proxmox ISO download session cleanup failed error_type=%s",
                type(error).__name__,
            )
