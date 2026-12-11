"""Regression tests: VLAN reconciles are create-only.

Proxmox only knows a VLAN by its VID. When an interface carries a VID that
already exists in NetBox, the sync must *link* to that VLAN, never rewrite it:
before the fix, every existing VLAN matched by VID was renamed to
``VLAN <vid>``, forced to ``active`` and had its tags replaced by the Proxbox
tag, because the VLAN reconciles passed no ``patchable_fields``.
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from proxbox_api import netbox_rest
from proxbox_api.schemas.sync import SyncOverwriteFlags, vlan_patchable_fields
from proxbox_api.services.sync import network
from proxbox_api.services.sync.individual import interface_sync

ROOT = Path(__file__).parent.parent
_VLAN_PATH = "/api/ipam/vlans/"
_PROXBOX_TAG: list[dict[str, object]] = [
    {"id": 5, "name": "Proxbox", "slug": "proxbox", "color": "ff5722"},
]


class _FakeRecord:
    """Existing NetBox record: tracks PATCH traffic through ``save()``."""

    def __init__(self, payload: dict[str, Any], record_id: int) -> None:
        object.__setattr__(self, "_payload", dict(payload))
        object.__setattr__(self, "id", record_id)
        object.__setattr__(self, "save_calls", 0)
        object.__setattr__(self, "patched_fields", {})

    def serialize(self) -> dict[str, Any]:
        return {**self._payload, "id": self.id}

    def get(self, key: str, default: Any = None) -> Any:
        return self._payload.get(key, default)

    async def save(self) -> None:
        object.__setattr__(self, "save_calls", self.save_calls + 1)

    def __setattr__(self, key: str, value: Any) -> None:
        if key in {"_payload", "id", "save_calls", "patched_fields"}:
            object.__setattr__(self, key, value)
            return
        self.patched_fields[key] = value


@pytest.fixture
def fake_netbox(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Fake the REST seams used by ``rest_reconcile_async``."""
    state: dict[str, Any] = {"existing": None, "posts": []}

    async def _fake_first(_nb: object, _path: str, *, query: dict[str, Any]) -> Any:
        del query
        return state["existing"] if _path == _VLAN_PATH else None

    async def _fake_create(_nb: object, _path: str, payload: dict[str, Any], **_kw: Any) -> Any:
        state["posts"].append(dict(payload))
        return _FakeRecord(payload, record_id=99)

    monkeypatch.setattr(netbox_rest, "rest_first_async", _fake_first)
    monkeypatch.setattr(netbox_rest, "rest_create_async", _fake_create)
    return state


def _existing_vlan() -> _FakeRecord:
    return _FakeRecord(
        {"vid": 198, "name": "DEV_COMMON", "status": "reserved", "tags": []},
        record_id=15,
    )


def _assert_vlan_overwrite(existing: _FakeRecord, enabled: bool) -> None:
    assert existing.save_calls == int(enabled)
    assert existing.patched_fields.get("name") == ("VLAN 198" if enabled else None)


def _node_vlan_entry(vid: int) -> dict[str, Any]:
    return {"type": "vlan", "vlan-id": str(vid), "vlan-raw-device": "bond0"}


def test_vlan_patchable_fields_defaults_to_create_only_without_flags() -> None:
    assert vlan_patchable_fields(None) == frozenset()


def test_vlan_patchable_fields_defaults_to_create_only_when_disabled() -> None:
    assert vlan_patchable_fields(SyncOverwriteFlags(overwrite_vlan=False)) == frozenset()


def test_vlan_patchable_fields_allows_all_fields_when_enabled() -> None:
    assert vlan_patchable_fields(SyncOverwriteFlags(overwrite_vlan=True)) is None


async def test_existing_vlan_is_linked_without_being_modified(
    fake_netbox: dict[str, Any],
) -> None:
    existing = _FakeRecord(
        {"vid": 198, "name": "DEV_COMMON", "status": "reserved", "tags": []},
        record_id=15,
    )
    fake_netbox["existing"] = existing
    failures: list[dict] = []

    vlan_id = await network._sync_node_interface_vlan(
        object(),
        {"id": 1, "name": "node1"},
        _node_vlan_entry(198),
        "bond0.198",
        _PROXBOX_TAG,
        failures,
    )

    assert vlan_id == 15
    assert existing.save_calls == 0
    assert existing.patched_fields == {}
    assert fake_netbox["posts"] == []
    assert failures == []


async def test_missing_vlan_is_still_created(fake_netbox: dict[str, Any]) -> None:
    failures: list[dict] = []

    vlan_id = await network._sync_node_interface_vlan(
        object(),
        {"id": 1, "name": "node1"},
        _node_vlan_entry(1842),
        "bond0.1842",
        _PROXBOX_TAG,
        failures,
    )

    assert vlan_id == 99
    assert len(fake_netbox["posts"]) == 1
    created = fake_netbox["posts"][0]
    assert created["vid"] == 1842
    assert created["name"] == "VLAN 1842"
    assert failures == []


async def test_existing_vlan_is_patched_when_overwrite_is_enabled(
    fake_netbox: dict[str, Any],
) -> None:
    existing = _FakeRecord(
        {"vid": 198, "name": "DEV_COMMON", "status": "reserved", "tags": []},
        record_id=15,
    )
    fake_netbox["existing"] = existing
    failures: list[dict] = []

    vlan_id = await network._sync_node_interface_vlan(
        object(),
        {"id": 1, "name": "node1"},
        _node_vlan_entry(198),
        "bond0.198",
        _PROXBOX_TAG,
        failures,
        overwrite_flags=SyncOverwriteFlags(overwrite_vlan=True),
    )

    assert vlan_id == 15
    assert existing.save_calls == 1
    assert existing.patched_fields["name"] == "VLAN 198"
    assert existing.patched_fields["status"] == "active"
    assert existing.patched_fields["tags"] == [
        {"name": "Proxbox", "slug": "proxbox", "color": "ff5722"}
    ]
    assert fake_netbox["posts"] == []
    assert failures == []


@pytest.mark.parametrize("enabled", [False, True])
async def test_sync_node_network_threads_vlan_overwrite_flag(
    fake_netbox: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    existing = _existing_vlan()
    fake_netbox["existing"] = existing

    async def _scalar(*_args: Any, **_kwargs: Any) -> dict[str, int]:
        return {"id": 71}

    async def _addresses(*_args: Any, **_kwargs: Any) -> list[object]:
        return []

    async def _mac(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def _topology(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(network, "_reconcile_node_interface_scalar", _scalar)
    monkeypatch.setattr(network, "_sync_node_interface_addresses", _addresses)
    monkeypatch.setattr(network, "_sync_node_interface_mac", _mac)
    monkeypatch.setattr(network, "_sync_node_network_topology", _topology)

    await network.sync_node_network(
        object(),
        {"id": 1, "name": "node1"},
        [{"iface": "bond0.198", **_node_vlan_entry(198)}],
        _PROXBOX_TAG,
        overwrite_flags=SyncOverwriteFlags(overwrite_vlan=enabled),
    )

    _assert_vlan_overwrite(existing, enabled)


@pytest.mark.parametrize("enabled", [False, True])
async def test_sync_node_interface_and_ip_threads_vlan_overwrite_flag(
    fake_netbox: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    existing = _existing_vlan()
    fake_netbox["existing"] = existing

    async def _interface(*_args: Any, **_kwargs: Any) -> dict[str, int]:
        return {"id": 72}

    monkeypatch.setattr(network, "_reconcile_node_interface_with_type_guard", _interface)

    await network.sync_node_interface_and_ip(
        object(),
        {"id": 1, "name": "node1"},
        "bond0.198",
        {"type": "vlan", "vlan_id": 198},
        _PROXBOX_TAG,
        overwrite_flags=SyncOverwriteFlags(overwrite_vlan=enabled),
    )

    _assert_vlan_overwrite(existing, enabled)


@pytest.mark.parametrize("enabled", [False, True])
async def test_reconcile_vm_interface_record_threads_vlan_overwrite_flag(
    fake_netbox: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    existing = _existing_vlan()
    fake_netbox["existing"] = existing

    async def _write_state(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(network, "write_vm_interface_sync_state", _write_state)

    await network._reconcile_vm_interface_record(
        object(),
        {"id": 81, "name": "vm1"},
        "net0",
        {"tag": 198},
        None,
        _PROXBOX_TAG,
        False,
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        overwrite_flags=SyncOverwriteFlags(overwrite_vlan=enabled),
    )

    _assert_vlan_overwrite(existing, enabled)


@pytest.mark.parametrize("enabled", [False, True])
async def test_bulk_vm_vlan_path_threads_vlan_overwrite_flag(
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    from proxbox_api.netbox_rest import BulkReconcileResult
    from proxbox_api.routes.virtualization.virtual_machines import sync_vm

    existing = _existing_vlan()

    async def _bulk(
        _nb: object,
        path: str,
        *,
        payloads: list[dict[str, object]],
        patchable_fields: frozenset[str] | None,
        **_kwargs: Any,
    ) -> BulkReconcileResult:
        assert path == _VLAN_PATH
        assert payloads[0]["vid"] == 198
        if patchable_fields is None:
            existing.name = payloads[0]["name"]
            await existing.save()
        return BulkReconcileResult(
            records=[existing],
            created=0,
            updated=int(enabled),
            unchanged=int(not enabled),
            failed=0,
        )

    monkeypatch.setattr(network, "rest_bulk_reconcile_async", _bulk)
    context = SimpleNamespace(
        all_vlan_tags={(198, None, None): []},
        tag_refs=_PROXBOX_TAG,
        now=datetime(2026, 1, 1, tzinfo=timezone.utc),
        nb=object(),
        overwrite_flags=SyncOverwriteFlags(overwrite_vlan=enabled),
    )

    await sync_vm._reconcile_vm_interface_vlans(context)

    _assert_vlan_overwrite(existing, enabled)


@pytest.mark.parametrize("enabled", [False, True])
async def test_sync_interface_individual_threads_vlan_overwrite_flag(
    fake_netbox: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    existing = _existing_vlan()
    fake_netbox["existing"] = existing

    async def _config(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        return {"net0": "virtio=00:11:22:33:44:55,tag=198"}

    async def _ensure_vm(*_args: Any, **_kwargs: Any) -> tuple[dict[str, int], None]:
        return {"id": 81}, None

    async def _first(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def _write_state(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(interface_sync, "get_vm_config_individual", _config)
    monkeypatch.setattr(interface_sync, "ensure_vm_record", _ensure_vm)
    monkeypatch.setattr(interface_sync, "get_first_record", _first)
    monkeypatch.setattr(interface_sync, "write_vm_interface_sync_state", _write_state)
    tag = SimpleNamespace(name="Proxbox", slug="proxbox", color="ff5722")

    await interface_sync.sync_interface_individual(
        object(),
        SimpleNamespace(name="cluster1"),
        tag,
        "node1",
        "lxc",
        100,
        "net0",
        overwrite_flags=SyncOverwriteFlags(overwrite_vlan=enabled),
    )

    _assert_vlan_overwrite(existing, enabled)


def _vlan_reconcile_calls() -> list[tuple[str, int, ast.Call]]:
    calls: list[tuple[str, int, ast.Call]] = []
    for path in sorted((ROOT / "proxbox_api").rglob("*.py")):
        if "generated" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name not in {"rest_reconcile_async", "rest_bulk_reconcile_async"}:
                continue
            if len(node.args) < 2:
                continue
            target = node.args[1]
            if isinstance(target, ast.Constant) and target.value == _VLAN_PATH:
                calls.append((str(path.relative_to(ROOT)), node.lineno, node))
    return calls


def test_every_vlan_reconcile_uses_overwrite_policy_helper() -> None:
    """Guard every VLAN reconcile with the canonical overwrite-policy helper."""
    calls = _vlan_reconcile_calls()
    assert len(calls) == 6, f"expected exactly 6 VLAN reconcile call sites, found {len(calls)}"
    offenders = []
    for rel_path, lineno, call in calls:
        keywords = {kw.arg: kw.value for kw in call.keywords}
        value = keywords.get("patchable_fields")
        if not (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "vlan_patchable_fields"
        ):
            offenders.append(f"{rel_path}:{lineno}")
    assert offenders == []
