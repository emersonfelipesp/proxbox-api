"""Tests for storage sync orchestration and payload mapping."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from netbox_sdk.client import ApiResponse

from proxbox_api.netbox_rest import clear_rest_get_cache, rest_bulk_reconcile_async
from proxbox_api.proxmox_to_netbox.models import NetBoxStorageSyncState
from proxbox_api.routes.virtualization.virtual_machines.storages_vm import (
    create_storages_stream,
)
from proxbox_api.services.sync.individual.storage_sync import sync_storage_individual
from proxbox_api.services.sync.storages import create_storages
from proxbox_api.utils.streaming import WebSocketSSEBridge

# Transcribed from the read-only paired plugin source at
# /root/personal-context/.worktrees/netbox-proxbox-gh753/
# netbox_proxbox/api/serializers/storage.py,
# ProxmoxStorageSerializer.Meta.fields.
PLUGIN_STORAGE_SERIALIZER_FIELDS = frozenset(
    {
        "id",
        "url",
        "display",
        "cluster",
        "name",
        "storage_type",
        "content",
        "path",
        "nodes",
        "shared",
        "enabled",
        "server",
        "port",
        "username",
        "export",
        "share",
        "pool",
        "monhost",
        "namespace",
        "datastore",
        "subdir",
        "mountpoint",
        "is_mountpoint",
        "preallocation",
        "format",
        "prune_backups",
        "max_protected_backups",
        "raw_config",
        "tags",
        "custom_fields",
        "created",
        "last_updated",
    }
)


def test_create_storages_reconciles_and_updates_enabled_flag(monkeypatch):
    from dataclasses import dataclass

    @dataclass
    class _ReconcileResult:
        created: int = 1
        updated: int = 0
        failed: int = 0

    storage_payloads_src = [
        [
            {
                "storage": "local",
                "type": "dir",
                "content": "images,rootdir,backup",
                "path": "/var/lib/vz",
                "nodes": "all",
                "shared": 0,
                "disable": 0,
            }
        ],
        [
            {
                "storage": "local",
                "type": "dir",
                "content": "images,rootdir,backup",
                "path": "/var/lib/vz",
                "nodes": "all",
                "shared": 0,
                "disable": 1,
            }
        ],
    ]
    bulk_calls: list[list[dict]] = []

    def _fake_get_storage_list(_px):
        return storage_payloads_src.pop(0)

    async def _fake_bulk_reconcile(_nb, _path, payloads, **kwargs):
        bulk_calls.append(list(payloads))
        return _ReconcileResult()

    async def _fake_list_clusters(*args, **kwargs):
        return [{"id": 42, "name": "cluster-a"}]

    monkeypatch.setattr(
        "proxbox_api.services.sync.storages.get_storage_list",
        _fake_get_storage_list,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.storages.dump_models",
        lambda items: items,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.storages.rest_bulk_reconcile_async",
        _fake_bulk_reconcile,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.storages.rest_list_async",
        _fake_list_clusters,
    )

    tag = SimpleNamespace(id=1, name="Proxbox", slug="proxbox", color="ff5722")
    pxs = [SimpleNamespace(name="cluster-a")]

    asyncio.run(create_storages(netbox_session=object(), pxs=pxs, tag=tag))
    asyncio.run(create_storages(netbox_session=object(), pxs=pxs, tag=tag))

    assert bulk_calls[0][0]["cluster"] == 42
    assert bulk_calls[0][0]["name"] == "local"
    assert bulk_calls[0][0]["enabled"] is True
    assert bulk_calls[1][0]["cluster"] == 42
    assert bulk_calls[1][0]["name"] == "local"
    assert bulk_calls[1][0]["enabled"] is False


def test_create_storages_stream_emits_complete_event(monkeypatch):
    class _StreamingResponseStub:
        def __init__(self, content, media_type=None, headers=None):
            self.content = content
            self.media_type = media_type
            self.headers = headers or {}

    async def _fake_sync_storages(**kwargs):
        return [{"id": 1, "name": "local"}, {"id": 2, "name": "nfs01"}]

    monkeypatch.setattr(
        "proxbox_api.routes.virtualization.virtual_machines.storages_vm.StreamingResponse",
        _StreamingResponseStub,
    )
    monkeypatch.setattr(
        "proxbox_api.routes.virtualization.virtual_machines.storages_vm.sync_storages",
        _fake_sync_storages,
    )

    response = asyncio.run(
        create_storages_stream(
            netbox_session=object(),
            pxs=[],
            tag=SimpleNamespace(id=1),
        )
    )
    payload = "".join(asyncio.run(_collect_async_frames(response.content)))
    assert "event: complete" in payload
    assert '"ok": true' in payload
    assert '"count": 2' in payload


def test_create_storages_deduplicates_cluster_storage_pairs(monkeypatch):
    from dataclasses import dataclass

    @dataclass
    class _ReconcileResult:
        created: int = 1
        updated: int = 0
        failed: int = 0

    storages = [
        {"storage": "local-zfs", "type": "zfspool", "shared": 0, "disable": 0},
        {"storage": "local-zfs", "type": "zfspool", "shared": 0, "disable": 0},
    ]
    bulk_calls: list[list[dict]] = []

    def _fake_get_storage_list(_px):
        return storages

    async def _fake_bulk_reconcile(_nb, _path, payloads, **kwargs):
        bulk_calls.append(list(payloads))
        return _ReconcileResult()

    async def _fake_list_clusters(*args, **kwargs):
        return [{"id": 99, "name": "TEST-CLUSTER"}]

    monkeypatch.setattr(
        "proxbox_api.services.sync.storages.get_storage_list", _fake_get_storage_list
    )
    monkeypatch.setattr("proxbox_api.services.sync.storages.dump_models", lambda items: items)
    monkeypatch.setattr(
        "proxbox_api.services.sync.storages.rest_bulk_reconcile_async", _fake_bulk_reconcile
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.storages.rest_list_async",
        _fake_list_clusters,
    )

    tag = SimpleNamespace(id=1, name="Proxbox", slug="proxbox", color="ff5722")
    pxs = [SimpleNamespace(name="TEST-CLUSTER"), SimpleNamespace(name="TEST-CLUSTER")]

    asyncio.run(create_storages(netbox_session=object(), pxs=pxs, tag=tag))

    # Deduplicated: even though two endpoints share the same cluster name, only
    # one unique (cluster, storage) pair is submitted as a single bulk batch.
    assert len(bulk_calls) == 1
    assert len(bulk_calls[0]) == 1
    assert bulk_calls[0][0]["cluster"] == 99
    assert bulk_calls[0][0]["name"] == "local-zfs"


def test_storage_state_dump_matches_plugin_serializer_and_retains_retention_values() -> None:
    payload = {
        "cluster": 42,
        "name": "local-zfs",
        "prune_backups": "keep-last=7",
        "max_protected_backups": 3,
    }

    state = NetBoxStorageSyncState.model_validate(payload)
    outbound = state.model_dump(exclude_none=True, by_alias=True)

    assert set(outbound) <= PLUGIN_STORAGE_SERIALIZER_FIELDS
    assert outbound["prune_backups"] == "keep-last=7"
    assert outbound["max_protected_backups"] == 3


class _StorageRestClient:
    def __init__(self, *, existing_current: bool = False) -> None:
        self.calls: list[tuple[str, str, dict[str, object] | None, object]] = []
        self.existing_current = existing_current

    async def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, object] | None = None,
        payload: object = None,
        expect_json: bool = True,
    ) -> ApiResponse:
        del expect_json
        self.calls.append((method, path, query, payload))
        if method == "GET" and query and query.get("cluster") == 22:
            current_results = (
                [
                    {
                        "id": 22,
                        "url": "/api/plugins/proxbox/storage/22/",
                        "cluster": {"id": 22, "name": "current-cluster"},
                        "name": "local-zfs",
                        "storage_type": "dir",
                        "shared": False,
                        "enabled": True,
                        "prune_backups": "keep-last=1",
                        "max_protected_backups": 1,
                        "raw_config": {},
                        "tags": [],
                    }
                ]
                if self.existing_current
                else []
            )
            body: object = {"count": len(current_results), "results": current_results}
        elif method == "GET" and query and query.get("name") == "local-zfs":
            body = {
                "count": 1,
                "results": [
                    {
                        "id": 11,
                        "url": "/api/plugins/proxbox/storage/11/",
                        "cluster": {"id": 11, "name": "other-cluster"},
                        "name": "local-zfs",
                        "storage_type": "dir",
                        "shared": False,
                        "enabled": True,
                        "raw_config": {},
                        "tags": [],
                    }
                ],
            }
        elif method == "POST":
            assert isinstance(payload, dict)
            body = {"id": 22, "url": "/api/plugins/proxbox/storage/22/", **payload}
        elif method == "PATCH":
            body = payload
        else:
            raise AssertionError(f"Unexpected NetBox request: {method} {path} {query}")
        return ApiResponse(
            status=200,
            text=json.dumps(body),
            headers={"Content-Type": "application/json"},
        )


@pytest.mark.asyncio
async def test_individual_storage_never_reuses_same_name_from_another_cluster(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from proxbox_api.services.sync.individual import storage_sync

    clear_rest_get_cache()
    client = _StorageRestClient()
    nb = SimpleNamespace(client=client)

    async def _cluster_for_current_parent(*_args: object, **_kwargs: object) -> object:
        return SimpleNamespace(id=22)

    monkeypatch.setattr(
        storage_sync.BaseIndividualSyncService,
        "_get_or_create_cluster",
        _cluster_for_current_parent,
    )
    monkeypatch.setattr(
        storage_sync,
        "get_storage_config_individual",
        lambda *_args, **_kwargs: {
            "type": "dir",
            "prune-backups": "keep-last=7",
            "max-protected-backups": 3,
        },
    )

    result = await sync_storage_individual(
        nb=nb,
        px=SimpleNamespace(name="current-cluster"),
        tag=SimpleNamespace(id=7, name="Proxbox", slug="proxbox", color="ff5722"),
        cluster_name="current-cluster",
        storage_name="local-zfs",
    )

    assert result["action"] == "created"
    assert not any(
        method == "GET" and query == {"name": "local-zfs", "limit": 2}
        for method, _path, query, _payload in client.calls
    )
    post_payload = next(
        payload for method, _path, _query, payload in client.calls if method == "POST"
    )
    assert isinstance(post_payload, dict)
    assert post_payload["cluster"] == 22
    assert post_payload["prune_backups"] == "keep-last=7"
    assert post_payload["max_protected_backups"] == 3


@pytest.mark.asyncio
async def test_individual_storage_patch_uses_retention_serializer_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from proxbox_api.services.sync.individual import storage_sync

    clear_rest_get_cache()
    client = _StorageRestClient(existing_current=True)
    nb = SimpleNamespace(client=client)

    async def _cluster_for_current_parent(*_args: object, **_kwargs: object) -> object:
        return SimpleNamespace(id=22)

    monkeypatch.setattr(
        storage_sync.BaseIndividualSyncService,
        "_get_or_create_cluster",
        _cluster_for_current_parent,
    )
    monkeypatch.setattr(
        storage_sync,
        "get_storage_config_individual",
        lambda *_args, **_kwargs: {
            "type": "dir",
            "prune-backups": "keep-last=7",
            "max-protected-backups": 3,
        },
    )

    result = await sync_storage_individual(
        nb=nb,
        px=SimpleNamespace(name="current-cluster"),
        tag=SimpleNamespace(id=7, name="Proxbox", slug="proxbox", color="ff5722"),
        cluster_name="current-cluster",
        storage_name="local-zfs",
    )

    assert result["action"] == "updated"
    patch_payload = next(
        payload for method, _path, _query, payload in client.calls if method == "PATCH"
    )
    assert isinstance(patch_payload, dict)
    assert patch_payload["prune_backups"] == "keep-last=7"
    assert patch_payload["max_protected_backups"] == 3
    assert "prune-backups" not in patch_payload
    assert "max-protected-backups" not in patch_payload


class _BulkStorageClient:
    def __init__(self, *, existing: bool) -> None:
        self.existing = existing
        self.writes: list[tuple[str, list[dict[str, object]]]] = []

    async def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, object] | None = None,
        payload: object = None,
        expect_json: bool = True,
    ) -> ApiResponse:
        del path, query, expect_json
        if method == "GET":
            results = (
                [
                    {
                        "id": 42,
                        "cluster": {"id": 42},
                        "name": "local-zfs",
                        "prune_backups": "keep-last=1",
                        "max_protected_backups": 1,
                        "raw_config": {},
                        "tags": [],
                    }
                ]
                if self.existing
                else []
            )
            body: object = {"count": len(results), "next": None, "results": results}
        elif method in {"POST", "PATCH"}:
            assert isinstance(payload, list)
            self.writes.append((method, payload))
            body = [{"id": 42, **item} for item in payload]
        else:
            raise AssertionError(f"Unexpected NetBox request method: {method}")
        return ApiResponse(
            status=200,
            text=json.dumps(body),
            headers={"Content-Type": "application/json"},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("existing", "expected_method"), [(False, "POST"), (True, "PATCH")])
async def test_bulk_storage_create_and_patch_use_retention_serializer_keys(
    existing: bool,
    expected_method: str,
) -> None:
    clear_rest_get_cache()
    client = _BulkStorageClient(existing=existing)
    nb = SimpleNamespace(client=client)

    await rest_bulk_reconcile_async(
        nb,
        "/api/plugins/proxbox/storage/",
        payloads=[
            {
                "cluster": 42,
                "name": "local-zfs",
                "prune_backups": "keep-last=7",
                "max_protected_backups": 3,
            }
        ],
        lookup_fields=["cluster", "name"],
        schema=NetBoxStorageSyncState,
        current_normalizer=lambda record: {
            "cluster": record.get("cluster"),
            "name": record.get("name"),
            "prune_backups": record.get("prune_backups"),
            "max_protected_backups": record.get("max_protected_backups"),
            "raw_config": record.get("raw_config"),
            "tags": record.get("tags"),
        },
        batch_delay_ms=0,
    )

    method, payloads = client.writes[0]
    assert method == expected_method
    wire_payload = payloads[0]
    assert wire_payload["prune_backups"] == "keep-last=7"
    assert wire_payload["max_protected_backups"] == 3
    assert "prune-backups" not in wire_payload
    assert "max-protected-backups" not in wire_payload


def test_create_storages_bridge_emits_detailed_events(monkeypatch):
    class _Record:
        def __init__(self, payload):
            self.payload = payload

        def serialize(self):
            return {"id": 11, "url": "/api/plugins/proxbox/storage/11/", **self.payload}

    storages = [
        {
            "storage": "local-zfs",
            "type": "zfspool",
            "content": "images,rootdir",
            "path": "/tank",
            "nodes": "pve01",
            "shared": 0,
            "disable": 0,
        }
    ]

    from dataclasses import dataclass

    @dataclass
    class _ReconcileResult:
        created: int = 1
        updated: int = 0
        failed: int = 0

    def _fake_get_storage_list(_px):
        return storages

    async def _fake_bulk_reconcile(_nb, _path, payloads, **kwargs):
        return _ReconcileResult(created=len(list(payloads)))

    async def _fake_list_clusters(*args, **kwargs):
        return [{"id": 99, "name": "TEST-CLUSTER"}]

    monkeypatch.setattr(
        "proxbox_api.services.sync.storages.get_storage_list", _fake_get_storage_list
    )
    monkeypatch.setattr("proxbox_api.services.sync.storages.dump_models", lambda items: items)
    monkeypatch.setattr(
        "proxbox_api.services.sync.storages.rest_bulk_reconcile_async", _fake_bulk_reconcile
    )
    monkeypatch.setattr("proxbox_api.services.sync.storages.rest_list_async", _fake_list_clusters)

    tag = SimpleNamespace(id=1, name="Proxbox", slug="proxbox", color="ff5722")
    pxs = [SimpleNamespace(name="TEST-CLUSTER")]
    bridge = WebSocketSSEBridge()

    async def _run_and_collect():
        sync_task = asyncio.create_task(
            create_storages(
                netbox_session=object(),
                pxs=pxs,
                tag=tag,
                websocket=bridge,
                use_websocket=True,
            )
        )
        frames: list[str] = []
        while not sync_task.done():
            try:
                item = await asyncio.wait_for(bridge._queue.get(), timeout=0.5)
            except TimeoutError:
                continue
            if item is None:
                break
            event, data = item
            frames.append(f"{event}:{data.get('event', '')}:{data.get('message', '')}")
        while not bridge._queue.empty():
            item = await bridge._queue.get()
            if item is None:
                break
            event, data = item
            frames.append(f"{event}:{data.get('event', '')}:{data.get('message', '')}")
        await sync_task
        return frames

    frames = asyncio.run(_run_and_collect())

    assert any(frame.startswith("discovery:discovery:") for frame in frames)
    assert any(frame.startswith("phase_summary:phase_summary:") for frame in frames)


async def _collect_async_frames(stream) -> list[str]:
    output: list[str] = []
    async for frame in stream:
        output.append(frame)
    return output
