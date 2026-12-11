"""Tests for individual sync flows and status reporting."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from proxbox_api.dependencies import proxbox_tag
from proxbox_api.main import app
from proxbox_api.services.sync import sync_state_reader
from proxbox_api.services.sync.individual import vm_sync as individual_vm_sync
from proxbox_api.services.sync.individual.cluster_sync import sync_cluster_individual
from proxbox_api.services.sync.individual.helpers import (
    parse_disk_config_entry,
    resolve_proxmox_session,
)
from proxbox_api.services.sync.individual.ip_sync import sync_ip_individual
from proxbox_api.services.sync.individual.snapshot_sync import sync_snapshot_individual
from proxbox_api.services.sync.individual.task_history_sync import sync_task_history_individual
from proxbox_api.services.sync.individual.vm_sync import (
    sync_vm_individual,
    sync_vm_with_related,
)
from proxbox_api.session.netbox import get_netbox_session
from proxbox_api.session.proxmox_providers import proxmox_sessions
from tests.factories.session import make_session, make_settings


class FakeRecord:
    def __init__(self, payload: dict[str, object], record_id: int = 1) -> None:
        self._payload = {"id": record_id, **payload}
        self.id = record_id

    def serialize(self) -> dict[str, object]:
        return dict(self._payload)


async def _resolve_unique_vm_44(*_args, **_kwargs):
    return SimpleNamespace(record=SimpleNamespace(id=44), record_id=44, source="sidecar"), False


async def _run_individual_vm_name_sync(
    monkeypatch: pytest.MonkeyPatch,
    *,
    existing_name: str,
    proxmox_name: str,
    sidecar_rows: list[dict[str, object]],
) -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
    existing_vm = {
        "id": 55,
        "name": existing_name,
        "cluster": {"id": 10, "name": "lab"},
        "tags": [],
    }
    recorded_payload: dict[str, object] = {}
    sidecar_kwargs: dict[str, object] = {}

    async def _fake_get_deps(self, cluster_name, node_name, vm_type):
        return (
            SimpleNamespace(id=10),
            SimpleNamespace(id=11),
            SimpleNamespace(id=12),
            SimpleNamespace(id=13),
            SimpleNamespace(id=14),
            SimpleNamespace(id=15),
            SimpleNamespace(id=16),
            SimpleNamespace(id=17),
            SimpleNamespace(id=18),
        )

    async def _fake_get_vm_config_individual(*_args, **_kwargs):
        return {"onboot": 1, "agent": 1}

    async def _fake_get_vm_resource_individual(*_args, **_kwargs):
        return {
            "vmid": 101,
            "name": proxmox_name,
            "node": "pve01",
            "type": "qemu",
            "status": "running",
            "maxcpu": 4,
            "maxmem": 8_000_000_000,
            "maxdisk": 120_000_000_000,
        }

    async def _fake_resolver(*_args, **_kwargs):
        return SimpleNamespace(record=existing_vm, record_id=55, source="sidecar")

    async def _fake_rest_list_async(*_args, **_kwargs):
        return [existing_vm]

    async def _fake_sidecar_list(_nb, path, *, query=None):
        assert path == sync_state_reader.VM_SYNC_STATE_PATH
        assert query == {"virtual_machine_id": 55}
        return sidecar_rows

    async def _fake_detect_netbox_version(_nb):
        return (4, 5, 0)

    async def _fake_rest_reconcile_async(*_args, **kwargs):
        recorded_payload.update(kwargs["payload"])
        return FakeRecord(kwargs["payload"], record_id=55)

    async def _fake_write_sidecar(*_args, **kwargs):
        sidecar_kwargs.update(kwargs)
        return None

    async def _fake_stamp(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        individual_vm_sync.BaseIndividualSyncService,
        "_get_or_create_vm_dependencies",
        _fake_get_deps,
    )
    monkeypatch.setattr(
        individual_vm_sync,
        "get_vm_config_individual",
        _fake_get_vm_config_individual,
    )
    monkeypatch.setattr(
        individual_vm_sync,
        "get_vm_resource_individual",
        _fake_get_vm_resource_individual,
    )
    monkeypatch.setattr(
        individual_vm_sync,
        "resolve_virtual_machine_by_sync_state",
        _fake_resolver,
    )
    monkeypatch.setattr(individual_vm_sync, "rest_list_async", _fake_rest_list_async)
    monkeypatch.setattr(sync_state_reader, "rest_list_async", _fake_sidecar_list)
    monkeypatch.setattr(individual_vm_sync, "detect_netbox_version", _fake_detect_netbox_version)
    monkeypatch.setattr(individual_vm_sync, "rest_reconcile_async", _fake_rest_reconcile_async)
    monkeypatch.setattr(
        individual_vm_sync,
        "write_virtual_machine_sync_state",
        _fake_write_sidecar,
    )
    monkeypatch.setattr(individual_vm_sync, "stamp_vm_last_run_id", _fake_stamp)
    sync_state_reader.reset_sidecar_reader_availability_cache()

    result = await sync_vm_individual(
        nb=object(),
        px=SimpleNamespace(name="lab", db_endpoint_id=500),
        tag=SimpleNamespace(id=7),
        cluster_name="lab",
        node="pve01",
        vm_type="qemu",
        vmid=101,
    )
    return result, recorded_payload, sidecar_kwargs


def test_resolve_proxmox_session_requires_exact_cluster_match():
    sessions = [SimpleNamespace(name="alpha"), SimpleNamespace(name="beta")]

    assert resolve_proxmox_session(sessions, "beta") is sessions[1]
    assert resolve_proxmox_session(sessions, "gamma") is None


def test_parse_disk_config_entry_preserves_leading_volume():
    parsed = parse_disk_config_entry("local-lvm:vm-101-disk-0,size=34359738368")

    assert parsed["volume"] == "local-lvm:vm-101-disk-0"
    assert parsed["size"] == "34359738368"


@pytest.mark.asyncio
async def test_individual_backup_route_supports_post(monkeypatch, test_api_key):
    captured: dict[str, object] = {}

    async def _fake_sync_backup(*args, **kwargs):
        captured.update(kwargs)
        return {"object_type": "backup", "cluster": "lab", "dry_run": kwargs["dry_run"]}

    app.dependency_overrides[get_netbox_session] = lambda: object()
    app.dependency_overrides[proxmox_sessions] = lambda: [SimpleNamespace(name="lab")]
    app.dependency_overrides[proxbox_tag] = lambda: SimpleNamespace(
        id=7, name="Proxbox", slug="proxbox", color="ff5722"
    )
    monkeypatch.setattr(
        "proxbox_api.routes.sync.individual.backup.sync_backup_individual",
        _fake_sync_backup,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Proxbox-API-Key": test_api_key},
    ) as client:
        response = await client.post(
            "/sync/individual/backup",
            params={
                "cluster_name": "lab",
                "node": "pve01",
                "storage": "local",
                "vmid": 101,
                "volid": "local:backup/vzdump-qemu-101.vma.zst",
                "auto_create_vm": "false",
                "auto_create_storage": "false",
                "dry_run": "true",
            },
        )

    assert response.status_code == 200
    assert response.json()["object_type"] == "backup"
    assert captured["auto_create_vm"] is False
    assert captured["auto_create_storage"] is False


@pytest.mark.asyncio
async def test_individual_ip_route_requires_cluster_name(test_api_key):
    app.dependency_overrides[get_netbox_session] = lambda: object()
    app.dependency_overrides[proxmox_sessions] = lambda: [SimpleNamespace(name="lab")]
    app.dependency_overrides[proxbox_tag] = lambda: SimpleNamespace(
        id=7, name="Proxbox", slug="proxbox", color="ff5722"
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Proxbox-API-Key": test_api_key},
    ) as client:
        response = await client.get(
            "/sync/individual/ip",
            params={
                "node": "pve01",
                "type": "qemu",
                "vmid": 101,
                "ip_address": "192.0.2.10/24",
            },
        )

    assert response.status_code == 422
    assert response.json() == {
        "detail": [
            {
                "type": "request_validation_error",
                "loc": ["body"],
                "msg": "Request validation failed.",
            }
        ]
    }


@pytest.mark.asyncio
async def test_sync_ip_individual_maps_shared_mac_guest_ip_to_config_interface(
    monkeypatch,
):
    ip_reconcile_calls: list[dict[str, object]] = []
    interface_create_calls: list[str] = []

    guest_interfaces = [
        {
            "name": "eth0",
            "mac_address": "bc:24:11:20:99:1e",
            "ip_addresses": [{"ip_address": "10.85.0.52", "prefix": 22}],
        },
        {
            "name": "ens18",
            "mac_address": "bc:24:11:20:99:1e",
            "ip_addresses": [{"ip_address": "10.83.4.100", "prefix": 23}],
        },
    ]

    async def _fake_ensure_vm_record(*_args, **_kwargs):
        return {"id": 55, "name": "vm-shared-mac"}, None

    async def _fake_get_vm_config(*_args, **_kwargs):
        return {"net0": "virtio=BC:24:11:20:99:1E,bridge=vmbr0"}

    def _fake_guest_interfaces(*_args, **_kwargs):
        return guest_interfaces

    async def _fake_rest_list(_nb, path, query=None):
        if path == "/api/virtualization/interfaces/":
            if query == {"virtual_machine_id": 55, "name": "net0"}:
                return [{"id": 66, "name": "net0", "virtual_machine": 55}]
            if query == {"virtual_machine_id": 55, "name": "ens18"}:
                return []
        if path == "/api/ipam/ip-addresses/":
            return []
        return []

    async def _fake_ip_reconcile(_nb, path, *, lookup, payload, **kwargs):
        assert path == "/api/ipam/ip-addresses/"
        ip_reconcile_calls.append({"lookup": lookup, "payload": payload, "kwargs": kwargs})
        return FakeRecord(payload, record_id=77)

    async def _fake_rest_first(_nb, path, query=None):
        assert path == "/api/ipam/ip-addresses/"
        assert query == {"id": 77, "limit": 1}
        return {
            "id": 77,
            "address": "10.83.4.100/23",
            "assigned_object_type": "virtualization.vminterface",
            "assigned_object_id": 66,
            "status": "active",
        }

    async def _fake_sync_interface(
        _nb,
        _px,
        _tag,
        _node,
        _vm_type,
        _vmid,
        interface_name,
        **_kwargs,
    ):
        interface_create_calls.append(interface_name)
        return {"netbox_object": {"id": 67, "name": interface_name}}

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.ip_sync.ensure_vm_record",
        _fake_ensure_vm_record,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.ip_sync.get_vm_config_individual",
        _fake_get_vm_config,
        raising=False,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.ip_sync.get_qemu_guest_agent_network_interfaces",
        _fake_guest_interfaces,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.ip_sync._resolve_dns_name",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.ip_sync.rest_list_async",
        _fake_rest_list,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.ip_sync.rest_first_async",
        _fake_rest_first,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.ip_ownership.rest_list_async",
        _fake_rest_list,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.ip_ownership.rest_reconcile_async",
        _fake_ip_reconcile,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.interface_sync.sync_interface_individual",
        _fake_sync_interface,
    )

    result = await sync_ip_individual(
        nb=object(),
        px=SimpleNamespace(name="lab"),
        tag=SimpleNamespace(id=7, name="Proxbox", slug="proxbox", color="ff5722"),
        node="pve01",
        vm_type="qemu",
        vmid=101,
        ip_address="10.83.4.100/23",
        interface_name=None,
    )

    assert result["error"] is None
    assert result["proxmox_resource"]["interface_name"] == "net0"
    assert interface_create_calls == []
    assert len(ip_reconcile_calls) == 1
    assert ip_reconcile_calls[0]["payload"]["assigned_object_id"] == 66


@pytest.mark.asyncio
async def test_sync_vm_individual_uses_real_proxmox_resource(monkeypatch):
    async def _fake_get_deps(self, cluster_name, node_name, vm_type):
        return (
            SimpleNamespace(id=10),
            SimpleNamespace(id=11),
            SimpleNamespace(id=12),
            SimpleNamespace(id=13),
            SimpleNamespace(id=14),
            SimpleNamespace(id=15),
            SimpleNamespace(id=16),
            SimpleNamespace(id=17),
            SimpleNamespace(id=18),
        )

    async def _fake_rest_list_async(*args, **kwargs):
        return []

    recorded_payload: dict[str, object] = {}
    sidecar_payload: dict[str, object] = {}

    async def _fake_rest_reconcile_async(*args, **kwargs):
        recorded_payload.update(kwargs["payload"])
        return FakeRecord(kwargs["payload"], record_id=55)

    async def _fake_write_vm_sync_state(*_args, **kwargs):
        sidecar_payload.update(kwargs)
        return {"id": 955}

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.base.BaseIndividualSyncService._get_or_create_vm_dependencies",
        _fake_get_deps,
    )

    async def _fake_get_vm_config_individual(*args, **kwargs):
        return {"onboot": 1, "agent": 1}

    async def _fake_get_vm_resource_individual(*args, **kwargs):
        return {
            "vmid": 101,
            "name": "db01",
            "node": "pve01",
            "type": "qemu",
            "status": "running",
            "maxcpu": 4,
            "maxmem": 8_000_000_000,
            "maxdisk": 120_000_000_000,
        }

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.vm_sync.get_vm_config_individual",
        _fake_get_vm_config_individual,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.vm_sync.get_vm_resource_individual",
        _fake_get_vm_resource_individual,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.vm_sync.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.sync_state_reader.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.vm_sync.rest_reconcile_async",
        _fake_rest_reconcile_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.vm_sync.write_virtual_machine_sync_state",
        _fake_write_vm_sync_state,
    )

    result = await sync_vm_individual(
        nb=object(),
        px=SimpleNamespace(name="lab"),
        tag=SimpleNamespace(id=7),
        cluster_name="lab",
        node="pve01",
        vm_type="qemu",
        vmid=101,
    )

    assert result["action"] == "created"
    assert result["proxmox_resource"]["name"] == "db01"
    assert result["proxmox_resource"]["status"] == "running"
    assert recorded_payload["name"] == "db01"
    assert recorded_payload["vcpus"] == 4
    assert sidecar_payload["virtual_machine_id"] == 55
    assert sidecar_payload["proxmox_last_synced_role_id"] == 17


@pytest.mark.asyncio
async def test_sync_vm_individual_propagates_uid_transition_across_runs(monkeypatch):
    vm_uid = "a234567a234567a23456"
    cluster_uids = iter(["standalone-uid", "cluster-uid-a", "cluster-uid-a"])
    resources = iter(
        [
            {"vmid": 101, "name": "db01", "node": "pve01", "type": "qemu", "uid": vm_uid},
            {"vmid": 101, "name": "db01", "node": "pve01", "type": "qemu"},
            {"vmid": 101, "name": "db01", "node": "pve01", "type": "qemu", "uid": vm_uid},
        ]
    )
    run_index = -1
    resolver_identities: list[tuple[str | None, str | None]] = []
    persisted_identities: list[tuple[object, object]] = []
    existing_vm = {
        "id": 55,
        "name": "db01",
        "cluster": {"id": 10, "name": "lab"},
        "role": {"id": 17},
        "tags": [],
    }

    async def _deps(self, cluster_name, node_name, vm_type):
        return tuple(SimpleNamespace(id=value) for value in range(10, 19))

    async def _config(*_args, **_kwargs):
        return {"onboot": 1, "agent": 1}

    async def _resource(*_args, **_kwargs):
        nonlocal run_index
        run_index += 1
        return next(resources)

    async def _cluster_uid(*_args, **_kwargs):
        return next(cluster_uids)

    async def _resolver(*_args, **kwargs):
        resolver_identities.append((kwargs.get("cluster_uid"), kwargs.get("vm_uid")))
        if run_index == 0:
            return None
        return SimpleNamespace(record=existing_vm, record_id=55, source="sidecar", sidecar={})

    async def _list(*_args, **_kwargs):
        return [] if run_index == 0 else [existing_vm]

    async def _reconcile(*_args, **kwargs):
        return FakeRecord(kwargs["payload"], record_id=55)

    async def _write(*_args, **kwargs):
        fields = kwargs["custom_fields"]
        persisted_identities.append(
            (fields.get("proxmox_cluster_uid"), fields.get("proxmox_vm_uid"))
        )
        return {"id": 955}

    async def _snapshot(*_args, **_kwargs):
        return SimpleNamespace(snapshot_id=17, verified=True)

    async def _none(*_args, **_kwargs):
        return None

    async def _version(*_args, **_kwargs):
        return (4, 5, 0)

    monkeypatch.setattr(
        individual_vm_sync.BaseIndividualSyncService,
        "_get_or_create_vm_dependencies",
        _deps,
    )
    monkeypatch.setattr(individual_vm_sync, "get_vm_config_individual", _config)
    monkeypatch.setattr(individual_vm_sync, "get_vm_resource_individual", _resource)
    monkeypatch.setattr(individual_vm_sync, "fetch_cluster_uid", _cluster_uid)
    monkeypatch.setattr(individual_vm_sync, "resolve_virtual_machine_by_sync_state", _resolver)
    monkeypatch.setattr(individual_vm_sync, "rest_list_async", _list)
    monkeypatch.setattr(individual_vm_sync, "rest_reconcile_async", _reconcile)
    monkeypatch.setattr(individual_vm_sync, "write_virtual_machine_sync_state", _write)
    monkeypatch.setattr(individual_vm_sync, "resolve_snapshot_read", _snapshot)
    monkeypatch.setattr(individual_vm_sync, "ensure_vm_platform", _none)
    monkeypatch.setattr(individual_vm_sync, "resolve_discovery_tag_id", _none)
    monkeypatch.setattr(individual_vm_sync, "clear_soft_delete_marker", _none)
    monkeypatch.setattr(individual_vm_sync, "stamp_vm_last_run_id", _none)
    monkeypatch.setattr(individual_vm_sync, "detect_netbox_version", _version)

    actions = []
    for run_id in ("run-1", "run-2", "run-3"):
        result = await sync_vm_individual(
            nb=object(),
            px=SimpleNamespace(name="lab", db_endpoint_id=500),
            tag=SimpleNamespace(id=7),
            cluster_name="lab",
            node="pve01",
            vm_type="qemu",
            vmid=101,
            run_id=run_id,
        )
        actions.append(result["action"])

    assert actions == ["created", "updated", "updated"]
    assert persisted_identities == [
        ("standalone-uid", vm_uid),
        ("cluster-uid-a", None),
        ("cluster-uid-a", vm_uid),
    ]
    assert ("standalone-uid", vm_uid) in resolver_identities
    assert ("cluster-uid-a", None) in resolver_identities
    assert ("cluster-uid-a", vm_uid) in resolver_identities


@pytest.mark.asyncio
async def test_sync_vm_individual_applies_proxmox_rename_and_writes_sidecar_name(
    monkeypatch,
):
    result, recorded_payload, sidecar_kwargs = await _run_individual_vm_name_sync(
        monkeypatch,
        existing_name="web-01",
        proxmox_name="web-02",
        sidecar_rows=[
            {"id": 1, "virtual_machine": {"id": 55}, "proxmox_vm_name": "web-01"},
            {"id": 2, "virtual_machine": {"id": 55}, "proxmox_vm_name": "web-01"},
        ],
    )

    assert result["action"] == "updated"
    assert result["error"] is None
    assert recorded_payload["name"] == "web-02"
    assert sidecar_kwargs["virtual_machine_id"] == 55
    assert sidecar_kwargs["proxmox_vm_name"] == "web-02"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backup_format", "volume_id", "expected_subtype"),
    (
        ("pbs-vm", "pbs:backup/vm/101/2026-12-04T00:00:00Z", "qemu"),
        ("pbs-ct", "pbs:backup/ct/101/2026-12-04T00:00:00Z", "lxc"),
        ("zst", "local:backup/vzdump-qemu-101-2026_12_04-00_00_00.vma.zst", "undefined"),
    ),
)
async def test_sync_backup_individual_normalizes_format_to_plugin_subtype(
    monkeypatch: pytest.MonkeyPatch,
    backup_format: str,
    volume_id: str,
    expected_subtype: str,
) -> None:
    from proxbox_api.services.sync.individual.backup_sync import sync_backup_individual

    plugin_subtype_choices = {"undefined", "lxc", "ct", "qemu", "vm"}
    captured_payload: dict[str, object] = {}

    async def _fake_backups(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return [{"volid": volume_id, "format": backup_format}]

    async def _fake_ensure_vm(*_args: object, **_kwargs: object) -> tuple[object, None]:
        return SimpleNamespace(id=44), None

    async def _fake_storage(*_args: object, **_kwargs: object) -> int:
        return 33

    async def _fake_list(*_args: object, **_kwargs: object) -> list[object]:
        return []

    async def _fake_reconcile(*_args: object, **kwargs: object) -> FakeRecord:
        captured_payload.update(kwargs["payload"])
        return FakeRecord(kwargs["payload"])

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.backup_sync.get_vm_backups_individual",
        _fake_backups,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.backup_sync.ensure_vm_record", _fake_ensure_vm
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.backup_sync._resolve_storage_id", _fake_storage
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.backup_sync.rest_list_async", _fake_list
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.backup_sync.rest_reconcile_async", _fake_reconcile
    )

    result = await sync_backup_individual(
        nb=object(),
        px=SimpleNamespace(name="lab"),
        tag=SimpleNamespace(id=7),
        node="pve01",
        storage="backup-store",
        vmid=101,
        volid=volume_id,
        auto_create_storage=False,
    )

    assert result["action"] == "created"
    assert captured_payload["subtype"] == expected_subtype
    assert captured_payload["subtype"] in plugin_subtype_choices


@pytest.mark.asyncio
@pytest.mark.parametrize("job_type", (None, "remote"))
async def test_sync_replication_individual_skips_unknown_plugin_job_type(
    monkeypatch: pytest.MonkeyPatch,
    job_type: str | None,
) -> None:
    from proxbox_api.services.sync.individual.replication_sync import (
        sync_replication_individual,
    )

    plugin_job_type_choices = {"local"}
    replication = {"id": "101-0", "guest": 101, "type": job_type}
    warnings: list[tuple[object, ...]] = []

    async def _fake_replications(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return [replication]

    async def _unexpected_reconcile(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("an unsupported replication type must not be written")

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.replication_sync.get_cluster_replication",
        _fake_replications,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.replication_sync.rest_reconcile_async",
        _unexpected_reconcile,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.replication_sync.logger.warning",
        lambda *args: warnings.append(args),
    )

    result = await sync_replication_individual(
        nb=object(),
        px=SimpleNamespace(name="lab"),
        tag=SimpleNamespace(id=7),
        replication_id="101-0",
    )

    assert job_type not in plugin_job_type_choices
    assert result["action"] == "skipped"
    assert warnings == [
        (
            "Skipping replication %s with unsupported job type %s",
            "101-0",
            job_type or "missing",
        )
    ]
    assert result["error"] is None


@pytest.mark.asyncio
async def test_sync_vm_individual_preserves_operator_name_when_sidecar_names_disagree(
    monkeypatch,
):
    result, recorded_payload, sidecar_kwargs = await _run_individual_vm_name_sync(
        monkeypatch,
        existing_name="gateway-prod",
        proxmox_name="web-02",
        sidecar_rows=[
            {"id": 1, "virtual_machine": {"id": 55}, "proxmox_vm_name": "web-01"},
            {"id": 2, "virtual_machine": {"id": 55}, "proxmox_vm_name": "web-03"},
        ],
    )

    assert result["action"] == "updated"
    assert result["error"] is None
    assert recorded_payload["name"] == "gateway-prod"
    assert sidecar_kwargs["virtual_machine_id"] == 55
    assert sidecar_kwargs["proxmox_vm_name"] == "web-02"


@pytest.mark.asyncio
async def test_individual_name_collision_uses_sidecar_identity_before_rename(monkeypatch):
    payload = {
        "name": "db01",
    }
    sidecar_owned_vm = {
        "id": 6101,
        "name": "db01",
        "cluster": {"id": 10, "name": "lab"},
    }

    async def _fake_list(*_args, **_kwargs):
        return [sidecar_owned_vm]

    async def _fake_resolver(*_args, **kwargs):
        assert kwargs["proxmox_vm_id"] == 101
        assert kwargs["endpoint_id"] == 500
        return SimpleNamespace(record=sidecar_owned_vm, record_id=6101, source="sidecar")

    monkeypatch.setattr(individual_vm_sync, "rest_list_async", _fake_list)
    monkeypatch.setattr(
        individual_vm_sync,
        "resolve_virtual_machine_by_sync_state",
        _fake_resolver,
    )

    await individual_vm_sync._apply_name_collision_resolution(
        object(),
        cluster_id=10,
        cluster_name="lab",
        vmid=101,
        netbox_vm_payload=payload,
        endpoint_id=500,
    )

    assert payload["name"] == "db01"


@pytest.mark.asyncio
async def test_sync_vm_with_related_gathers_interfaces_and_task_history(monkeypatch):
    interface_calls: list[str] = []
    task_history_calls: list[dict[str, object]] = []

    async def _fake_sync_vm_individual(*args, **kwargs):
        return {"object_type": "vm", "action": "created", "dependencies_synced": []}

    async def _fake_sync_interface_individual(
        nb,
        px,
        tag,
        node,
        vm_type,
        vmid,
        interface_name,
        auto_create_vm,
        dry_run,
        overwrite_flags,
    ):
        assert overwrite_flags is None
        interface_calls.append(interface_name)
        return {
            "object_type": "interface",
            "name": interface_name,
            "dependencies_synced": [{"object_type": "vm", "vmid": vmid}],
        }

    async def _fake_sync_task_history_individual(*args, **kwargs):
        task_history_calls.append(kwargs)
        return {"object_type": "task_history", "dependencies_synced": [{"object_type": "vm"}]}

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.vm_sync.sync_vm_individual",
        _fake_sync_vm_individual,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.vm_sync.sync_interface_individual",
        _fake_sync_interface_individual,
    )

    async def _fake_get_vm_config_individual(*args, **kwargs):
        return {
            "net0": "virtio=AA:BB:CC:DD:EE:FF,bridge=vmbr0",
            "net1": "virtio=AA:BB:CC:DD:EE:00,bridge=vmbr1",
        }

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.vm_sync.get_vm_config_individual",
        _fake_get_vm_config_individual,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.task_history_sync.sync_task_history_individual",
        _fake_sync_task_history_individual,
    )

    result = await sync_vm_with_related(
        nb=object(),
        px=SimpleNamespace(name="lab"),
        tag=SimpleNamespace(id=7),
        cluster_name="lab",
        node="pve01",
        vm_type="qemu",
        vmid=101,
    )

    assert interface_calls == ["net0", "net1"]
    assert len(task_history_calls) == 1
    assert len(result["related"]) == 3


@pytest.mark.asyncio
async def test_sync_snapshot_individual_links_storage(monkeypatch):
    recorded_payload: dict[str, object] = {}
    reconcile_options: dict[str, object] = {}

    async def _fake_rest_list_async(*args, **kwargs):
        path = args[1]
        query = kwargs.get("query", {})
        if path == "/api/virtualization/virtual-machines/":
            return [SimpleNamespace(id=44)]
        if path == "/api/plugins/proxbox/snapshots/" and query == {"vmid": 101, "name": "snap1"}:
            return []
        return []

    async def _fake_rest_reconcile_async(*args, **kwargs):
        recorded_payload.update(kwargs["payload"])
        reconcile_options.update(kwargs)
        return FakeRecord(kwargs["payload"], record_id=66)

    async def _fake_sync_storage(*args, **kwargs):
        return {"netbox_object": {"id": 33}}

    async def _fake_get_vm_snapshots(*args, **kwargs):
        return [{"name": "snap1", "description": "before-upgrade"}]

    async def _fake_get_vm_config(*args, **kwargs):
        return {"scsi0": "local-lvm:vm-101-disk-0,size=34359738368"}

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.snapshot_sync.get_vm_snapshots_individual",
        _fake_get_vm_snapshots,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.snapshot_sync.get_vm_config_individual",
        _fake_get_vm_config,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.snapshot_sync.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.helpers.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.sync_state_reader.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.helpers.resolve_unique_virtual_machine_by_sync_state",
        _resolve_unique_vm_44,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.snapshot_sync.rest_reconcile_async",
        _fake_rest_reconcile_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.storage_sync.sync_storage_individual",
        _fake_sync_storage,
    )

    result = await sync_snapshot_individual(
        nb=object(),
        px=SimpleNamespace(name="lab"),
        tag=SimpleNamespace(id=7),
        cluster_name="lab",
        node="pve01",
        vm_type="qemu",
        vmid=101,
        snapshot_name="snap1",
    )

    assert result["action"] == "created"
    assert recorded_payload["proxmox_storage"] == 33
    assert reconcile_options["strict_lookup"] is True
    assert {"object_type": "storage", "name": "local-lvm", "action": "created"} in result[
        "dependencies_synced"
    ]


@pytest.mark.asyncio
async def test_sync_cluster_individual_reports_real_drift_status(monkeypatch):
    """Post-#357: the reported action is the real ``upsert_*`` outcome.

    Previously the action was a heuristic based on whether the GET found an
    existing record, which mislabeled no-op syncs as ``updated``. The
    migration to ``upsert_cluster`` makes the action mirror the underlying
    ``ReconcileResult.status``.
    """
    from proxbox_api.services import netbox_writers
    from proxbox_api.services.netbox_writers import UpsertResult

    async def _fake_rest_list_async(_nb, _path, query=None):
        return []

    async def _fake_rest_first_async(_nb, _path, *, query=None):
        return None

    async def _fake_upsert_cluster_type(_nb, *, mode, tag_refs):
        return UpsertResult(record=SimpleNamespace(id=7), status="unchanged")

    async def _fake_upsert_cluster(_nb, **kwargs):
        return UpsertResult(
            record=SimpleNamespace(id=1, serialize=lambda: {"id": 1}),
            status="updated",
        )

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.cluster_sync.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.cluster_sync.upsert_cluster_type",
        _fake_upsert_cluster_type,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.cluster_sync.upsert_cluster",
        _fake_upsert_cluster,
    )

    ctx = make_session(
        nb=object(),
        px_sessions=[SimpleNamespace(name="lab")],
        tag=SimpleNamespace(id=7, name="Proxbox", slug="proxbox", color="ff5722"),
        settings=make_settings(),
        operation_id="test-cluster-drift-status",
    )
    result = await sync_cluster_individual(ctx, "lab")

    assert result["action"] == "updated"
    assert {"object_type": "cluster_type", "action": "unchanged"} in result["dependencies_synced"]
    # Silence linter: helper referenced for the import side-effect.
    assert netbox_writers.UpsertResult is UpsertResult


@pytest.mark.asyncio
async def test_sync_backup_individual_reports_updated_when_backup_exists(monkeypatch):
    from proxbox_api.services.sync.individual.backup_sync import sync_backup_individual

    async def _fake_rest_list_async(_nb, path, query=None):
        if path == "/api/virtualization/virtual-machines/":
            return [SimpleNamespace(id=44)]
        if path == "/api/plugins/proxbox/backups/" and query == {
            "vmid": "101",
            "volume_id": "local:backup/vm-101",
        }:
            return [SimpleNamespace(id=55)]
        if path == "/api/plugins/proxbox/storage/":
            return [SimpleNamespace(id=33)]
        return []

    async def _fake_rest_reconcile_async(*args, **kwargs):
        return FakeRecord(kwargs["payload"], record_id=55)

    async def _fake_get_vm_backups_individual(*args, **kwargs):
        return [{"volid": "local:backup/vm-101", "size": 10, "format": "vma"}]

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.backup_sync.get_vm_backups_individual",
        _fake_get_vm_backups_individual,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.backup_sync.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.helpers.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.sync_state_reader.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.helpers.resolve_unique_virtual_machine_by_sync_state",
        _resolve_unique_vm_44,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.backup_sync.rest_reconcile_async",
        _fake_rest_reconcile_async,
    )
    # Also patch in helpers module where ensure_vm_record is defined
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.helpers.rest_list_async",
        _fake_rest_list_async,
    )

    result = await sync_backup_individual(
        nb=object(),
        px=SimpleNamespace(name="lab"),
        tag=SimpleNamespace(id=7, name="Proxbox", slug="proxbox", color="ff5722"),
        node="pve01",
        storage="local",
        vmid=101,
        volid="local:backup/vm-101",
        auto_create_storage=False,
    )

    assert result["action"] == "updated"


@pytest.mark.asyncio
async def test_individual_interface_route_supports_post(monkeypatch, test_api_key):
    async def _fake_sync_interface(*args, **kwargs):
        return {"object_type": "interface", "name": "net0", "dry_run": kwargs["dry_run"]}

    app.dependency_overrides[get_netbox_session] = lambda: object()
    app.dependency_overrides[proxmox_sessions] = lambda: [SimpleNamespace(name="lab")]
    app.dependency_overrides[proxbox_tag] = lambda: SimpleNamespace(
        id=7, name="Proxbox", slug="proxbox", color="ff5722"
    )
    monkeypatch.setattr(
        "proxbox_api.routes.sync.individual.interface.sync_interface_individual",
        _fake_sync_interface,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Proxbox-API-Key": test_api_key},
    ) as client:
        response = await client.post(
            "/sync/individual/interface",
            params={
                "cluster_name": "lab",
                "node": "pve01",
                "type": "qemu",
                "vmid": 101,
                "interface_name": "net0",
                "dry_run": "true",
            },
        )

    assert response.status_code == 200
    assert response.json()["object_type"] == "interface"


@pytest.mark.asyncio
async def test_individual_disk_route_forwards_auto_create_flags(monkeypatch, test_api_key):
    captured: dict[str, object] = {}

    async def _fake_sync_disk(*args, **kwargs):
        captured.update(kwargs)
        return {"object_type": "disk", "dry_run": kwargs["dry_run"]}

    app.dependency_overrides[get_netbox_session] = lambda: object()
    app.dependency_overrides[proxmox_sessions] = lambda: [SimpleNamespace(name="lab")]
    app.dependency_overrides[proxbox_tag] = lambda: SimpleNamespace(
        id=7, name="Proxbox", slug="proxbox", color="ff5722"
    )
    monkeypatch.setattr(
        "proxbox_api.routes.sync.individual.disk.sync_virtual_disk_individual",
        _fake_sync_disk,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Proxbox-API-Key": test_api_key},
    ) as client:
        response = await client.post(
            "/sync/individual/disk",
            params={
                "cluster_name": "lab",
                "node": "pve01",
                "type": "qemu",
                "vmid": 101,
                "disk_name": "scsi0",
                "auto_create_vm": "false",
                "auto_create_storage": "false",
                "dry_run": "true",
            },
        )

    assert response.status_code == 200
    assert captured["auto_create_vm"] is False
    assert captured["auto_create_storage"] is False


@pytest.mark.asyncio
async def test_individual_snapshot_route_forwards_auto_create_flags(monkeypatch, test_api_key):
    captured: dict[str, object] = {}

    async def _fake_sync_snapshot(*args, **kwargs):
        captured.update(kwargs)
        return {"object_type": "snapshot", "dry_run": kwargs["dry_run"]}

    app.dependency_overrides[get_netbox_session] = lambda: object()
    app.dependency_overrides[proxmox_sessions] = lambda: [SimpleNamespace(name="lab")]
    app.dependency_overrides[proxbox_tag] = lambda: SimpleNamespace(
        id=7, name="Proxbox", slug="proxbox", color="ff5722"
    )
    monkeypatch.setattr(
        "proxbox_api.routes.sync.individual.snapshot.sync_snapshot_individual",
        _fake_sync_snapshot,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Proxbox-API-Key": test_api_key},
    ) as client:
        response = await client.post(
            "/sync/individual/snapshot",
            params={
                "cluster_name": "lab",
                "node": "pve01",
                "type": "qemu",
                "vmid": 101,
                "snapshot_name": "pre-upgrade",
                "auto_create_vm": "false",
                "auto_create_storage": "false",
                "dry_run": "true",
            },
        )

    assert response.status_code == 200
    assert captured["auto_create_vm"] is False
    assert captured["auto_create_storage"] is False


@pytest.mark.asyncio
async def test_individual_task_history_route_uses_explicit_cluster(monkeypatch, test_api_key):
    captured: dict[str, object] = {}

    async def _fake_sync_task_history_individual(*args, **kwargs):
        captured.update(kwargs)
        return {"object_type": "task_history", "cluster_name": kwargs["cluster_name"]}

    app.dependency_overrides[get_netbox_session] = lambda: object()
    app.dependency_overrides[proxmox_sessions] = lambda: [
        SimpleNamespace(name="alpha"),
        SimpleNamespace(name="beta"),
    ]
    app.dependency_overrides[proxbox_tag] = lambda: SimpleNamespace(
        id=7, name="Proxbox", slug="proxbox", color="ff5722"
    )
    monkeypatch.setattr(
        "proxbox_api.routes.sync.individual.task_history.sync_task_history_individual",
        _fake_sync_task_history_individual,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Proxbox-API-Key": test_api_key},
    ) as client:
        response = await client.get(
            "/sync/individual/task-history",
            params={
                "cluster_name": "beta",
                "node": "pve01",
                "type": "qemu",
                "vmid": 101,
                "upid": "UPID:1",
            },
        )

    assert response.status_code == 200
    assert captured["cluster_name"] == "beta"
    assert response.json()["cluster_name"] == "beta"


@pytest.mark.asyncio
async def test_individual_task_history_route_requires_cluster_for_multi_session(test_api_key):
    app.dependency_overrides[get_netbox_session] = lambda: object()
    app.dependency_overrides[proxmox_sessions] = lambda: [
        SimpleNamespace(name="alpha"),
        SimpleNamespace(name="beta"),
    ]
    app.dependency_overrides[proxbox_tag] = lambda: SimpleNamespace(
        id=7, name="Proxbox", slug="proxbox", color="ff5722"
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Proxbox-API-Key": test_api_key},
    ) as client:
        response = await client.get(
            "/sync/individual/task-history",
            params={
                "node": "pve01",
                "type": "qemu",
                "vmid": 101,
                "upid": "UPID:1",
            },
        )

    assert response.status_code == 400
    assert "Multiple Proxmox sessions configured" in response.json()["message"]


@pytest.mark.asyncio
async def test_sync_task_history_individual_accepts_cluster_name_and_reports_updated(monkeypatch):

    async def _fake_rest_list_async(_nb, path, query=None):
        if path == "/api/virtualization/virtual-machines/":
            return [SimpleNamespace(id=44)]
        if path == "/api/plugins/proxbox/task-history/" and (query or {}).get("upid") == "UPID:1":
            return [SimpleNamespace(id=77)]
        return []

    reconciled_payloads: list[dict[str, object]] = []

    async def _fake_rest_reconcile_async(*args, **kwargs):
        reconciled_payloads.append(dict(kwargs["payload"]))
        return FakeRecord(kwargs["payload"], record_id=77)

    async def _fake_get_vm_tasks_individual(*args, **kwargs):
        return [
            {
                "upid": "UPID:1",
                "type": "qmstart",
                "user": "root",
                "starttime": 1710000000,
                "endtime": 1710000300,
                "status": "OK",
            }
        ]

    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.task_history_sync.get_vm_tasks_individual",
        _fake_get_vm_tasks_individual,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.task_history_sync.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.helpers.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.sync_state_reader.rest_list_async",
        _fake_rest_list_async,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.helpers.resolve_unique_virtual_machine_by_sync_state",
        _resolve_unique_vm_44,
    )
    monkeypatch.setattr(
        "proxbox_api.services.sync.individual.task_history_sync.rest_reconcile_async",
        _fake_rest_reconcile_async,
    )

    result = await sync_task_history_individual(
        nb=object(),
        px=SimpleNamespace(name="lab"),
        tag=SimpleNamespace(id=7, name="Proxbox", slug="proxbox", color="ff5722"),
        node="pve01",
        vm_type="qemu",
        vmid=101,
        cluster_name="lab",
    )

    assert result["action"] == "updated"
    assert reconciled_payloads[0]["status"] == "OK"
    assert reconciled_payloads[0]["exitstatus"] == "OK"
    assert reconciled_payloads[0]["task_state"] == "stopped"
    assert str(reconciled_payloads[0]["end_time"]).startswith("2024-03")
