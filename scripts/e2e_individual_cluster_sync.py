#!/usr/bin/env python3
"""Qualify individual cluster sync against the standalone Docker E2E stack."""

from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

_MAX_RESPONSE_BYTES = 1_048_576
_PLUGIN_CONFIG_ERROR = "PLUGINS CONFIG"


class QualificationError(RuntimeError):
    """The live standalone qualification did not satisfy its contract."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Keep authentication headers on the exact configured origins."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        return None


@dataclass(frozen=True)
class HttpResult:
    status: int
    body: str
    payload: object


def _decode_json(body: str, *, label: str) -> object:
    try:
        return json.loads(body)
    except json.JSONDecodeError as error:
        raise QualificationError(f"{label} returned invalid JSON: {body}") from error


def _read_body(response: Any) -> str:
    body = response.read(_MAX_RESPONSE_BYTES + 1)
    if len(body) > _MAX_RESPONSE_BYTES:
        raise QualificationError(f"HTTP response exceeded {_MAX_RESPONSE_BYTES} bytes")
    return body.decode("utf-8", errors="replace")


def _opener(*, insecure_tls: bool) -> urllib.request.OpenerDirector:
    handlers: list[urllib.request.BaseHandler] = [_NoRedirectHandler()]
    if insecure_tls:
        handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    return urllib.request.build_opener(*handlers)


def request_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, object] | None = None,
    insecure_tls: bool = False,
) -> HttpResult:
    """Send one bounded JSON request without following credential-bearing redirects."""
    url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"
    request_headers = {"Accept": "application/json", **(headers or {})}
    data = None
    if payload is not None:
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url,
        data=data,
        headers=request_headers,
        method=method,
    )
    try:
        with _opener(insecure_tls=insecure_tls).open(request, timeout=30) as response:
            body = _read_body(response)
            return HttpResult(response.status, body, _decode_json(body, label=path))
    except urllib.error.HTTPError as error:
        body = _read_body(error)
        return HttpResult(error.code, body, _decode_json(body, label=path))
    except urllib.error.URLError as error:
        raise QualificationError(f"{path} request failed: {error.reason}") from error


def require_status(result: HttpResult, expected: int, *, label: str) -> None:
    if result.status != expected:
        raise QualificationError(
            f"{label} returned HTTP {result.status}, expected {expected}: {result.body}"
        )


def discover_cluster_name(payload: object) -> str:
    """Select the only cluster returned by the freshly registered mock endpoint."""
    if not isinstance(payload, list) or len(payload) != 1:
        raise QualificationError(f"cluster status must contain exactly one cluster: {payload!r}")
    row = payload[0]
    if not isinstance(row, dict) or not isinstance(row.get("name"), str):
        raise QualificationError(f"cluster status has no string name: {row!r}")
    name = row["name"].strip()
    if not name:
        raise QualificationError("cluster status returned a blank cluster name")
    return name


def assert_sync_response(
    result: HttpResult,
    *,
    label: str,
    expected_action: str,
    expected_dry_run: bool,
) -> dict[str, object]:
    """Validate the route's stable IndividualSyncResponse fields."""
    require_status(result, 200, label=label)
    if _PLUGIN_CONFIG_ERROR in result.body:
        raise QualificationError(f"{label} contains {_PLUGIN_CONFIG_ERROR!r}: {result.body}")
    if not isinstance(result.payload, dict):
        raise QualificationError(f"{label} returned a non-object response: {result.body}")
    payload = result.payload
    if payload.get("action") != expected_action:
        raise QualificationError(f"{label} action must be {expected_action!r}: {result.body}")
    if payload.get("dry_run") is not expected_dry_run:
        raise QualificationError(f"{label} dry_run must be {expected_dry_run!r}: {result.body}")
    if payload.get("error") is not None:
        raise QualificationError(f"{label} returned an error: {result.body}")
    return payload


def _required_environment(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise QualificationError(f"required environment variable is missing: {name}")
    return value


def _environment_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _print_response(label: str, result: HttpResult) -> None:
    print(f"{label} HTTP {result.status}")
    print(result.body)


def qualify(
    *,
    proxbox_url: str,
    netbox_url: str,
    proxmox_host: str,
    proxmox_port: int,
    proxbox_api_key: str,
    netbox_api_token: str,
    insecure_proxbox_tls: bool,
) -> None:
    proxbox_headers = {"X-Proxbox-API-Key": proxbox_api_key}
    netbox_headers = {"Authorization": f"Token {netbox_api_token}"}
    endpoint_name = "standalone-cluster-sync-e2e"

    backend_endpoint = request_json(
        proxbox_url,
        "/proxmox/endpoints",
        method="POST",
        headers=proxbox_headers,
        payload={
            "name": endpoint_name,
            "ip_address": proxmox_host,
            "domain": proxmox_host,
            "port": proxmox_port,
            "username": "root@pam",
            # API-token authentication: the mock's ticket route requires query
            # parameters, while the SDK posts credentials as a form body, so
            # password login cannot succeed against the mock. Token auth sends
            # a header and skips the ticket exchange. Synthetic CI-only values.
            "token_name": "standalone-cluster-sync-e2e",
            "token_value": "00000000-0000-4000-8000-000000000000",
            "verify_ssl": True,
        },
        insecure_tls=insecure_proxbox_tls,
    )
    require_status(backend_endpoint, 200, label="backend Proxmox endpoint registration")

    plugin_endpoint = request_json(
        netbox_url,
        "/api/plugins/proxbox/endpoints/proxmox/",
        method="POST",
        headers=netbox_headers,
        payload={
            "name": endpoint_name,
            "domain": proxmox_host,
            "port": proxmox_port,
            "mode": "cluster",
            "verify_ssl": True,
        },
    )
    require_status(plugin_endpoint, 201, label="NetBox plugin Proxmox endpoint registration")

    cluster_status = request_json(
        proxbox_url,
        "/proxmox/cluster/status",
        headers=proxbox_headers,
        insecure_tls=insecure_proxbox_tls,
    )
    _print_response("cluster status", cluster_status)
    require_status(cluster_status, 200, label="cluster status")
    cluster_name = discover_cluster_name(cluster_status.payload)
    encoded_name = urllib.parse.urlencode({"cluster_name": cluster_name})

    dry_run = request_json(
        proxbox_url,
        f"/sync/individual/cluster?{encoded_name}&dry_run=true",
        headers=proxbox_headers,
        insecure_tls=insecure_proxbox_tls,
    )
    _print_response("dry run", dry_run)
    assert_sync_response(
        dry_run,
        label="dry run",
        expected_action="dry_run",
        expected_dry_run=True,
    )

    first_sync = request_json(
        proxbox_url,
        f"/sync/individual/cluster?{encoded_name}",
        headers=proxbox_headers,
        insecure_tls=insecure_proxbox_tls,
    )
    _print_response("first sync", first_sync)
    assert_sync_response(
        first_sync,
        label="first sync",
        expected_action="created",
        expected_dry_run=False,
    )

    repeat_sync = request_json(
        proxbox_url,
        f"/sync/individual/cluster?{encoded_name}",
        headers=proxbox_headers,
        insecure_tls=insecure_proxbox_tls,
    )
    _print_response("repeat sync", repeat_sync)
    assert_sync_response(
        repeat_sync,
        label="repeat sync",
        expected_action="unchanged",
        expected_dry_run=False,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proxbox-url", required=True)
    parser.add_argument("--netbox-url", required=True)
    parser.add_argument("--proxmox-host", required=True)
    parser.add_argument("--proxmox-port", required=True, type=int)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        qualify(
            proxbox_url=args.proxbox_url,
            netbox_url=args.netbox_url,
            proxmox_host=args.proxmox_host,
            proxmox_port=args.proxmox_port,
            proxbox_api_key=_required_environment("PROXBOX_API_KEY"),
            netbox_api_token=_required_environment("NETBOX_API_TOKEN"),
            insecure_proxbox_tls=_environment_bool("PROXBOX_E2E_INSECURE_TLS"),
        )
    except QualificationError as error:
        print(f"qualification failed: {error}", file=sys.stderr)
        return 1
    print("standalone individual cluster sync qualification passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
