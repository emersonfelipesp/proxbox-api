"""Create a single cluster-wide OTLP exporter with a deployment-owned destination."""

import os
import re
from ipaddress import ip_address
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, IPvAnyAddress, StrictBool

from proxbox_api.database import AsyncDatabaseSessionDep
from proxbox_api.logger import logger
from proxbox_api.proxmox_async import resolve_async
from proxbox_api.routes.proxmox_actions import _gate, _open_proxmox_session

router = APIRouter()
_SERVERS = "cluster/metrics/server"
_ID = "proxbox-otel"
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_cluster: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
    expected_address: IPvAnyAddress
    confirm: StrictBool


class ExportResult(BaseModel):
    status: Literal["created", "unchanged"]
    endpoint_id: int
    cluster_name: str
    config_id: Literal["proxbox-otel"] = "proxbox-otel"


def _collector() -> str:
    host = os.environ.get("PROXBOX_OTEL_METRICS_HOST", "")
    labels = host.split(".")
    if (
        len(host) > 253
        or len(labels) < 2
        or labels[-1].isdigit()
        or not all(_LABEL.fullmatch(label) for label in labels)
    ):
        raise HTTPException(503, "OpenTelemetry collector hostname is not configured.")
    return host.lower()


def _check_cluster(rows: object, name: str) -> None:
    if not isinstance(rows, list):
        raise HTTPException(502, "Invalid cluster response.")
    clusters = [item for item in rows if isinstance(item, dict) and item.get("type") == "cluster"]
    if len(clusters) != 1 or clusters[0].get("name") != name or clusters[0].get("quorate") != 1:
        raise HTTPException(409, "Expected a matching cluster with quorum.")


def _check_config(config: object, host: str) -> None:
    if not isinstance(config, dict):
        raise HTTPException(502, "Invalid metric server response.")
    expected = {"type": "opentelemetry", "server": host, "port": 443}
    defaults = {
        "otel-protocol": "https",
        "otel-path": "/v1/metrics",
        "otel-verify-ssl": 1,
        "disable": 0,
    }
    if (
        any(config.get(key) != value for key, value in expected.items())
        or any(config.get(key, value) != value for key, value in defaults.items())
        or config.get("otel-headers")
        or config.get("otel-resource-attributes")
    ):
        raise HTTPException(409, "The metric server differs from the requested configuration.")


async def _ensure_export(proxmox, host: str, cluster: str) -> Literal["created", "unchanged"]:
    _check_cluster(await resolve_async(proxmox.session("cluster/status").get()), cluster)
    rows = await resolve_async(proxmox.session(_SERVERS).get())
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and row.get("id") for row in rows
    ):
        raise HTTPException(502, "Invalid metric server list.")
    existing = any(row["id"] == _ID for row in rows)
    resource = proxmox.session(f"{_SERVERS}/{_ID}")
    if not existing:
        await resolve_async(
            resource.post(
                **{
                    "type": "opentelemetry",
                    "server": host,
                    "port": 443,
                    "otel-protocol": "https",
                    "otel-path": "/v1/metrics",
                    "otel-verify-ssl": 1,
                }
            )
        )
    _check_config(await resolve_async(resource.get()), host)
    return "unchanged" if existing else "created"


@router.put("/otel/servers/proxbox-otel", response_model=ExportResult)
async def ensure_otel_export(
    payload: ExportRequest,
    database_session: AsyncDatabaseSessionDep,
    endpoint_id: Annotated[int, Query(gt=0)],
    actor: Annotated[str, Header(alias="X-Proxbox-Actor", pattern=r"^[!-~]{1,128}$")],
) -> ExportResult | JSONResponse:
    """Enable verified OTLP/HTTPS export without modifying existing metric servers."""
    if not payload.confirm:
        raise HTTPException(422, "Explicit confirmation is required.")
    endpoint = await _gate(database_session, endpoint_id)
    if isinstance(endpoint, JSONResponse):
        return endpoint
    if not endpoint.enabled or ip_address(endpoint.ip_address) != payload.expected_address:
        raise HTTPException(409, "Expected an enabled endpoint with the supplied address.")
    host = _collector()
    logger.info("OTLP export attempt: actor=%s endpoint=%s config=%s", actor, endpoint_id, _ID)
    try:
        proxmox = await _open_proxmox_session(endpoint)
        try:
            result = await _ensure_export(proxmox, host, payload.expected_cluster)
        finally:
            await proxmox.aclose()
    except HTTPException:
        raise
    except Exception:
        logger.warning("OTLP export unverified: actor=%s endpoint=%s", actor, endpoint_id)
        raise HTTPException(
            502, "Cannot verify metric server. Check its state before retrying."
        ) from None
    logger.info("OTLP export %s: actor=%s endpoint=%s", result, actor, endpoint_id)
    return ExportResult(
        status=result, endpoint_id=endpoint_id, cluster_name=payload.expected_cluster
    )
