"""Regression: the individual cluster route works without a local NetBox runtime.

A standalone backend (its own container or service) has neither the NetBox
Django settings module nor the ``netbox_proxbox`` plugin package on its import
path. ``GET /sync/individual/cluster`` used to declare a dependency that imported
both in-process, so FastAPI rejected every request with HTTP 400
("Could not import PLUGINS CONFIG from configuration.py") before the handler ran.

These tests resolve the route through FastAPI's real dependency solver. Calling
the handler function directly would skip ``Depends`` and could not catch the
defect. Only the NetBox session, the Proxbox tag, and the Proxmox session
providers are overridden; any other dependency the route declares still runs.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from proxbox_api.dependencies import proxbox_tag
from proxbox_api.services.run_session import SyncContext
from proxbox_api.session.netbox import get_netbox_session
from proxbox_api.session.proxmox_providers import proxmox_sessions_dep

# Modules that exist only inside a NetBox process. A standalone backend cannot
# import any of them.
_LOCAL_NETBOX_MODULES = ("netbox", "netbox.settings", "netbox_proxbox")


@pytest.fixture
def standalone_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every local NetBox runtime module unimportable.

    A ``None`` entry in ``sys.modules`` makes ``import`` raise ImportError, even on
    a host where NetBox or the plugin happens to be installed.
    """
    for name in _LOCAL_NETBOX_MODULES:
        monkeypatch.setitem(sys.modules, name, None)


@pytest.fixture
def cluster_client(monkeypatch: pytest.MonkeyPatch, standalone_runtime: None):
    """Mount the individual sync router the way the application factory does."""
    import proxbox_api.routes.sync.individual.cluster as route_module
    from proxbox_api.routes.sync.individual import router as sync_individual_router

    captured: list[SyncContext] = []

    async def _stub_sync(ctx: SyncContext, cluster_name: str, *, dry_run: bool = False):
        captured.append(ctx)
        return {"action": "unchanged", "cluster_name": cluster_name, "dry_run": dry_run}

    monkeypatch.setattr(
        route_module,
        "resolve_proxmox_session",
        lambda pxs, name: SimpleNamespace(cluster=SimpleNamespace(name=name)),
    )
    monkeypatch.setattr(route_module, "sync_cluster_individual", _stub_sync)

    app = FastAPI()
    app.include_router(sync_individual_router, prefix="/sync/individual")
    app.dependency_overrides[get_netbox_session] = lambda: SimpleNamespace()
    app.dependency_overrides[proxbox_tag] = lambda: SimpleNamespace(id=7, slug="proxbox")
    app.dependency_overrides[proxmox_sessions_dep] = lambda: [
        SimpleNamespace(cluster=SimpleNamespace(name="lab"))
    ]

    with TestClient(app) as client:
        yield client, captured


def test_local_netbox_runtime_is_unimportable(standalone_runtime: None) -> None:
    """Guard the fixture: the regression below is vacuous if NetBox still imports."""
    for name in _LOCAL_NETBOX_MODULES:
        with pytest.raises(ImportError):
            __import__(name)


def test_individual_cluster_sync_reaches_handler_without_local_netbox(cluster_client) -> None:
    client, captured = cluster_client

    response = client.get("/sync/individual/cluster", params={"cluster_name": "lab"})

    assert response.status_code == 200, response.text
    assert "PLUGINS CONFIG" not in response.text
    assert response.json() == {"action": "unchanged", "cluster_name": "lab", "dry_run": False}
    assert len(captured) == 1
    assert captured[0].settings is None


def test_individual_cluster_sync_dry_run_without_local_netbox(cluster_client) -> None:
    client, captured = cluster_client

    response = client.get(
        "/sync/individual/cluster", params={"cluster_name": "lab", "dry_run": "true"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["dry_run"] is True
    assert len(captured) == 1


def test_individual_cluster_openapi_has_no_plugin_config_parameters(cluster_client) -> None:
    """The removed dependency used to add its own query parameters to this route."""
    client, _ = cluster_client

    operation = client.get("/openapi.json").json()["paths"]["/sync/individual/cluster"]["get"]
    names = {parameter["name"] for parameter in operation.get("parameters", [])}

    assert "cluster_name" in names
    assert not {"plugin_name", "list_all"} & names


def _effective_routes(routes: object) -> list[object]:
    """Flatten the app route table, including lazily materialized include_router wrappers."""
    flattened: list[object] = []
    for route in routes:  # type: ignore[union-attr]
        candidates = getattr(route, "effective_candidates", None)
        if callable(candidates):
            flattened.extend(_effective_routes(candidates()))
            continue
        if hasattr(route, "dependant") and hasattr(route, "path"):
            flattened.append(route)
    return flattened


def _dependency_modules(dependant: object) -> set[str]:
    modules: set[str] = set()
    for dependency in getattr(dependant, "dependencies", []):
        call = getattr(dependency, "call", None)
        modules.add(getattr(call, "__module__", "") or "")
        modules |= _dependency_modules(dependency)
    return modules


def test_no_mounted_route_depends_on_local_netbox_plugin_config() -> None:
    """``proxbox_api.routes.proxbox`` imports the local NetBox runtime.

    No route of the real application may resolve a dependency from it, because a
    standalone backend cannot import that runtime.
    """
    from proxbox_api.main import app

    routes = _effective_routes(app.routes)
    paths = {route.path for route in routes}  # type: ignore[attr-defined]
    # The traversal must see the route this issue is about; otherwise the guard
    # below would pass vacuously.
    assert "/sync/individual/cluster" in paths

    offenders = sorted(
        route.path  # type: ignore[attr-defined]
        for route in routes
        if "proxbox_api.routes.proxbox" in _dependency_modules(route.dependant)  # type: ignore[attr-defined]
    )
    assert offenders == []
