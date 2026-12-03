"""Branch-scoping contracts for plugin-driven individual and staged sync routes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from types import SimpleNamespace
from typing import AsyncIterator

import pytest

from proxbox_api.dependencies import proxbox_tag
from proxbox_api.main import app
from proxbox_api.session.netbox import get_netbox_session
from proxbox_api.session.proxmox_providers import proxmox_sessions_dep

# Transcribed from the paired plugin's read-only
# netbox_proxbox/services/individual_sync.py dependency map and sync_now views.
INDIVIDUAL_SYNC_ROUTES = (
    ("GET", "/sync/individual/backup"),
    ("POST", "/sync/individual/backup"),
    ("GET", "/sync/individual/backup-routines"),
    ("POST", "/sync/individual/backup-routines"),
    ("GET", "/sync/individual/cluster"),
    ("GET", "/sync/individual/node"),
    ("GET", "/sync/individual/disk"),
    ("POST", "/sync/individual/disk"),
    ("GET", "/sync/individual/interface"),
    ("POST", "/sync/individual/interface"),
    ("GET", "/sync/individual/ip"),
    ("POST", "/sync/individual/ip"),
    ("GET", "/sync/individual/replication"),
    ("POST", "/sync/individual/replication"),
    ("GET", "/sync/individual/snapshot"),
    ("POST", "/sync/individual/snapshot"),
    ("GET", "/sync/individual/storage"),
    ("GET", "/sync/individual/task-history"),
    ("GET", "/sync/individual/vm"),
    ("GET", "/sync/individual/vm/{cluster_name}/{node}/{type}/{vmid}"),
)

# Transcribed from the paired plugin's read-only netbox_proxbox/sync_types.py
# _SYNC_TYPE_PATH and _VM_SCOPED_PATH_TEMPLATES declarations.
STAGED_STREAM_ROUTES = (
    ("GET", "/dcim/devices/create/stream"),
    ("GET", "/virtualization/virtual-machines/storage/create/stream"),
    ("GET", "/virtualization/virtual-machines/create/stream"),
    ("GET", "/virtualization/virtual-machines/task-history/create/stream"),
    ("GET", "/virtualization/virtual-machines/backups/all/create/stream"),
    ("GET", "/virtualization/virtual-machines/virtual-disks/create/stream"),
    ("GET", "/virtualization/virtual-machines/snapshots/all/create/stream"),
    ("GET", "/proxmox/replication/stream"),
    ("GET", "/dcim/devices/interfaces/create/stream"),
    ("GET", "/virtualization/virtual-machines/interfaces/create/stream"),
    ("GET", "/virtualization/virtual-machines/interfaces/ip-address/create/stream"),
    ("GET", "/proxmox/sdn/create/stream"),
    ("GET", "/proxmox/cluster/backup/stream"),
    ("GET", "/virtualization/virtual-machines/{netbox_vm_id}/create/stream"),
    (
        "GET",
        "/virtualization/virtual-machines/{netbox_vm_id}/virtual-disks/create/stream",
    ),
    ("GET", "/virtualization/virtual-machines/{netbox_vm_id}/backups/create/stream"),
    ("GET", "/virtualization/virtual-machines/{netbox_vm_id}/snapshots/create/stream"),
)


class _RecordingBranchSession:
    def __init__(self) -> None:
        self._active_branch: ContextVar[str | None] = ContextVar(
            "test_sync_active_branch",
            default=None,
        )
        self.activated_with: list[str] = []
        self.writes: list[str | None] = []

    @asynccontextmanager
    async def activate_branch(self, schema_id: str) -> AsyncIterator["_RecordingBranchSession"]:
        token = self._active_branch.set(schema_id)
        self.activated_with.append(schema_id)
        try:
            yield self
        finally:
            self._active_branch.reset(token)

    def record_write(self) -> None:
        self.writes.append(self._active_branch.get())


def test_plugin_sync_route_inventory_declares_branch_schema_query_parameter() -> None:
    schema = app.openapi()

    for method, path in (*INDIVIDUAL_SYNC_ROUTES, *STAGED_STREAM_ROUTES):
        operation = schema["paths"][path][method.lower()]
        query_names = {
            parameter["name"]
            for parameter in operation.get("parameters", [])
            if parameter.get("in") == "query"
        }
        assert "netbox_branch_schema_id" in query_names, f"{method} {path}"


@pytest.mark.parametrize(
    ("schema_id", "expected_branch"),
    [("branch-123", "branch-123"), (None, None)],
)
def test_individual_sync_request_scopes_netbox_writes(
    auth_test_client,
    monkeypatch: pytest.MonkeyPatch,
    schema_id: str | None,
    expected_branch: str | None,
) -> None:
    from proxbox_api.routes.sync.individual import storage as storage_route

    session = _RecordingBranchSession()

    async def _sync_storage(*args: object, **kwargs: object) -> dict[str, object]:
        del args, kwargs
        session.record_write()
        return {"action": "created"}

    monkeypatch.setattr(storage_route, "sync_storage_individual", _sync_storage)
    app.dependency_overrides[get_netbox_session] = lambda: session
    app.dependency_overrides[proxmox_sessions_dep] = lambda: [SimpleNamespace(name="lab")]
    app.dependency_overrides[proxbox_tag] = lambda: SimpleNamespace(id=7)
    params = {"cluster_name": "lab", "storage_name": "local-zfs"}
    if schema_id is not None:
        params["netbox_branch_schema_id"] = schema_id

    response = auth_test_client.get("/sync/individual/storage", params=params)

    assert response.status_code == 200
    assert session.writes == [expected_branch]
    assert session.activated_with == ([schema_id] if schema_id else [])


@pytest.mark.parametrize(
    ("schema_id", "expected_branch"),
    [("branch-456", "branch-456"), (None, None)],
)
def test_staged_stream_keeps_branch_active_while_body_is_generated(
    auth_test_client,
    monkeypatch: pytest.MonkeyPatch,
    schema_id: str | None,
    expected_branch: str | None,
) -> None:
    from proxbox_api.routes.proxmox import replication as replication_route

    session = _RecordingBranchSession()

    async def _sync_replications(**_kwargs: object) -> dict[str, int]:
        async def _write_from_child_task() -> None:
            await asyncio.sleep(0)
            session.record_write()

        await asyncio.create_task(_write_from_child_task())
        return {"created": 1, "updated": 0}

    monkeypatch.setattr(replication_route, "sync_all_replications", _sync_replications)
    app.dependency_overrides[get_netbox_session] = lambda: session
    app.dependency_overrides[proxmox_sessions_dep] = lambda: []
    params = {"netbox_branch_schema_id": schema_id} if schema_id is not None else None

    with auth_test_client.stream("GET", "/proxmox/replication/stream", params=params) as response:
        assert response.status_code == 200
        assert "event: complete" in "".join(response.iter_text())

    assert session.writes == [expected_branch]
    assert session.activated_with == ([schema_id] if schema_id else [])
