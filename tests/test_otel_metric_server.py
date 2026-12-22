"""Contract tests for the dedicated OTLP metric server writer."""

from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from proxbox_api.database import ProxmoxEndpoint, get_async_session
from proxbox_api.routes.proxmox import metrics, otel_metrics

_URL = "/proxmox/metrics/otel/servers/proxbox-otel?endpoint_id=7"
_BODY = {"expected_cluster": "lab", "expected_address": "192.0.2.30", "confirm": True}
_HEADERS = {"X-Proxbox-Actor": "admin"}
_CONFIG = {
    "server": "collector.example.org",
    "type": "opentelemetry",
    "port": 443,
    "otel-protocol": "https",
    "otel-path": "/v1/metrics",
    "otel-verify-ssl": 1,
}


@pytest.fixture
def target(monkeypatch):
    endpoint = ProxmoxEndpoint(
        id=7,
        name="test",
        ip_address="192.0.2.30",
        enabled=True,
        port=8006,
        username="admin",
        allow_writes=True,
    )
    database = AsyncMock()
    database.get.return_value = endpoint
    status, servers, config = AsyncMock(), AsyncMock(), AsyncMock()
    status.get.return_value = [{"type": "cluster", "name": "lab", "quorate": 1}]
    servers.get.return_value = [{"id": "existing-influx"}]
    config.get.return_value = dict(_CONFIG)
    client = Mock(aclose=AsyncMock())
    client.session.side_effect = {
        "cluster/status": status,
        "cluster/metrics/server": servers,
        "cluster/metrics/server/proxbox-otel": config,
    }.__getitem__
    opening = AsyncMock(return_value=client)
    monkeypatch.setattr(otel_metrics, "_open_proxmox_session", opening)
    monkeypatch.setenv("PROXBOX_OTEL_METRICS_HOST", _CONFIG["server"])
    app = FastAPI()
    app.include_router(metrics.router, prefix="/proxmox/metrics")
    app.dependency_overrides[get_async_session] = lambda: database
    with TestClient(app) as api:
        yield api, endpoint, status, servers, config, opening


def test_create_and_repeat(target):
    api, _, _, servers, config, opening = target
    response = api.put(_URL, headers=_HEADERS, json=_BODY)
    assert response.json() == {
        "status": "created",
        "cluster_name": "lab",
        "endpoint_id": 7,
        "config_id": "proxbox-otel",
    }
    servers.get.return_value.append({"id": "proxbox-otel"})
    assert api.put(_URL, headers=_HEADERS, json=_BODY).json()["status"] == "unchanged"
    config.post.assert_awaited_once_with(**_CONFIG)
    assert config.get.await_count == opening.return_value.aclose.await_count == 2
    config.put.assert_not_called()


@pytest.mark.parametrize(
    "options",
    [
        {"headers": {}},
        {"json": {**_BODY, "confirm": False}},
        {"json": {**_BODY, "confirm": 1}},
        {"json": {**_BODY, "server": "other.example.org"}},
        {"json": {**_BODY, "expected_address": "192.0.2.31"}},
    ],
)
def test_guard(target, options):
    api, _, _, _, _, opening = target
    response = api.put(_URL, **({"headers": _HEADERS, "json": _BODY} | options))
    assert response.status_code in (409, 422)
    opening.assert_not_called()


def test_endpoint_and_destination(target, monkeypatch):
    api, endpoint, _, _, _, opening = target
    endpoint.allow_writes = False
    assert api.put(_URL, headers=_HEADERS, json=_BODY).status_code == 403
    endpoint.allow_writes = True
    monkeypatch.setenv("PROXBOX_OTEL_METRICS_HOST", "https://other.example.org")
    assert api.put(_URL, headers=_HEADERS, json=_BODY).status_code == 503
    opening.assert_not_called()


@pytest.mark.parametrize("change", [{"name": "different"}, {"quorate": 0}])
def test_cluster_identity(target, change):
    api, _, status, _, config, _ = target
    status.get.return_value[0].update(change)
    assert api.put(_URL, headers=_HEADERS, json=_BODY).status_code == 409
    config.post.assert_not_called()


@pytest.mark.parametrize(
    "conflict",
    [
        {"otel-verify-ssl": 0},
        {"disable": 1},
        {"otel-headers": "secret"},
        {"server": "other.example.org"},
    ],
)
def test_conflict(target, conflict):
    api, _, _, servers, config, _ = target
    servers.get.return_value.append({"id": "proxbox-otel"})
    config.get.return_value.update(conflict)
    response = api.put(_URL, headers=_HEADERS, json=_BODY)
    assert response.status_code == 409
    assert "secret" not in response.text
    config.post.assert_not_called()
    config.put.assert_not_called()


@pytest.mark.parametrize("method", ["post", "get"])
def test_unverified(target, method):
    api, _, _, _, config, opening = target
    getattr(config, method).side_effect = RuntimeError("secret")
    response = api.put(_URL, headers=_HEADERS, json=_BODY)
    assert response.status_code == 502
    assert "secret" not in response.text
    opening.return_value.aclose.assert_awaited_once()
