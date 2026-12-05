"""Mocked Proxmox tests for nested-node cloud operations."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from proxbox_api.database import NestedNodeOperationRecord
from proxbox_api.routes.cloud import (
    cluster_lifecycle,
    guest_identity,
    guest_packages,
    vm_clone,
    vm_hardware,
)
from proxbox_api.routes.cloud.nested_guest import GuestExecResult
from proxbox_api.routes.cloud.nested_operations import OperationAdmission


def _proxmox() -> SimpleNamespace:
    return SimpleNamespace(session=MagicMock(), aclose=AsyncMock())


def _endpoint(endpoint_id: int = 7, *, password: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=endpoint_id,
        name=f"endpoint-{endpoint_id}",
        get_decrypted_password=MagicMock(return_value=password),
    )


def _identity_request(**updates: object) -> guest_identity.GuestIdentityRequest:
    values: dict[str, object] = {
        "hostname": "pve-nested",
        "domain": "lab.example",
        "interface": "vmbr0",
        "bridge_port": "ens18",
        "address": "10.20.30.40/24",
        "gateway": "10.20.30.1",
        "dns_servers": ["10.20.30.2", "1.1.1.1"],
        "old_hostname": "pve-old",
    }
    values.update(updates)
    return guest_identity.GuestIdentityRequest.model_validate(values)


def _operation(
    kind: str,
    *,
    endpoint_id: int = 7,
    peer_endpoint_id: int | None = None,
    vmid: int | None = None,
    node: str | None = "pve",
    cluster_name: str | None = None,
) -> NestedNodeOperationRecord:
    return NestedNodeOperationRecord(
        id="11111111-1111-4111-8111-111111111111",
        endpoint_id=endpoint_id,
        peer_endpoint_id=peer_endpoint_id,
        vmid=vmid,
        node=node,
        kind=kind,
        actor="operator@example",
        cluster_name=cluster_name,
    )


async def _update_operation_mock(
    _session: object,
    operation: NestedNodeOperationRecord,
    **updates: object,
) -> NestedNodeOperationRecord:
    for field in (
        "state",
        "guest_pid",
        "task_upid",
        "exit_code",
        "output_tail",
        "reboot_required",
        "result_summary",
    ):
        if updates.get(field) is not None:
            setattr(operation, field, updates[field])
    if updates.get("clear_guest_pid"):
        operation.guest_pid = None
    return operation


@pytest.mark.asyncio
async def test_template_clone_sends_no_cloud_init_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    clone_post = AsyncMock(return_value="UPID:pve:clone")
    proxmox.session.nodes.return_value.qemu.return_value.clone.post = clone_post
    monkeypatch.setattr(vm_clone, "_should_wait_for_upid", lambda: False)
    request = vm_clone.TemplateCloneRequest(
        endpoint_id=7,
        source_vmid=9000,
        source_node="pve-a",
        target_node="pve-b",
        new_vmid=120,
        name="nested-pve",
        description="Nested Proxmox VE",
        tags=["nested", "pve"],
    )
    adapter = vm_clone._CloneAdapter(9000, "pve-b", None, 120, "nested-pve", True)
    plan = vm_clone._ClonePlan(template_node="pve-a", needs_relocation=False)

    upid = await vm_clone._dispatch_clone(proxmox, request, adapter, plan)

    assert upid == "UPID:pve:clone"
    payload = clone_post.await_args.kwargs
    forbidden = {
        "ciuser",
        "cipassword",
        "sshkeys",
        "nameserver",
        "searchdomain",
        "cicustom",
    }
    assert not forbidden.intersection(payload)
    assert not any(key.startswith("ipconfig") for key in payload)
    assert payload == {
        "newid": 120,
        "name": "nested-pve",
        "target": "pve-b",
        "full": 1,
        "description": "Nested Proxmox VE",
    }


@pytest.mark.asyncio
async def test_template_clone_success_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    request = vm_clone.TemplateCloneRequest(
        endpoint_id=7,
        source_vmid=9000,
        target_node="pve-b",
        new_vmid=120,
        name="nested-pve",
    )
    monkeypatch.setattr(vm_clone, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(vm_clone, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(
        vm_clone,
        "_clone_plan",
        AsyncMock(return_value=vm_clone._ClonePlan("pve-a", False)),
    )
    monkeypatch.setattr(vm_clone, "_dispatch_clone", AsyncMock(return_value="UPID:pve:clone"))
    monkeypatch.setattr(vm_clone, "_relocate_vm_disks", AsyncMock(return_value=[]))
    monkeypatch.setattr(vm_clone, "_write_tags", AsyncMock(return_value=None))

    response = await vm_clone.clone_template_without_cloud_init(
        request,
        object(),
        "operator@example",
    )

    assert response == vm_clone.TemplateCloneResponse(
        vmid=120,
        node="pve-b",
        task_upids=["UPID:pve:clone"],
    )
    assert response.status == "stopped"
    proxmox.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_template_clone_auto_vmid_rejects_invalid_nextid() -> None:
    proxmox = _proxmox()
    proxmox.session.cluster.nextid.get = AsyncMock(return_value={"data": "bad"})
    with pytest.raises(Exception) as caught:
        await vm_clone._next_vmid(proxmox)
    assert getattr(caught.value, "status_code", None) == 502


@pytest.mark.asyncio
async def test_template_clone_refuses_non_template_source() -> None:
    proxmox = _proxmox()
    proxmox.session.nodes.return_value.qemu.return_value.config.get = AsyncMock(
        return_value={"template": 0}
    )
    request = vm_clone.TemplateCloneRequest(
        endpoint_id=7,
        source_vmid=9000,
        source_node="pve-a",
        target_node="pve-b",
        name="nested-pve",
    )
    adapter = vm_clone._CloneAdapter(9000, "pve-b", None, 120, "nested-pve", True)

    with pytest.raises(Exception) as caught:
        await vm_clone._source_node(proxmox, request, adapter)

    assert getattr(caught.value, "status_code", None) == 409


@pytest.mark.parametrize(
    "name",
    ["-node", "node..x", "node;id", "node\nname", "node\x00name", "--help"],
)
def test_clone_rejects_hostile_names(name: str) -> None:
    with pytest.raises(ValidationError):
        vm_clone.TemplateCloneRequest(
            endpoint_id=7,
            source_vmid=9000,
            target_node="pve",
            name=name,
        )


def test_net_device_round_trip_preserves_model_mac_and_options() -> None:
    original = "virtio=AA:BB:CC:DD:EE:FF,bridge=vmbr0,firewall=1,queues=4"
    parsed = vm_hardware.parse_network_device(original)
    assert parsed is not None
    assert vm_hardware.render_network_device(parsed) == original
    edited = vm_hardware.edit_network_device(
        original,
        vm_hardware.NetworkDeviceEdit(device="net0", link_down=True, vlan_tag=3001),
    )
    assert edited == (
        "virtio=AA:BB:CC:DD:EE:FF,bridge=vmbr0,firewall=1,queues=4,link_down=1,tag=3001"
    )


@pytest.mark.asyncio
async def test_hardware_refuses_offline_only_changes_while_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox()
    qemu = proxmox.session.nodes.return_value.qemu.return_value
    qemu.config.get = AsyncMock(return_value={"net0": "virtio=AA:BB,bridge=vmbr0"})
    qemu.status.current.get = AsyncMock(return_value={"status": "running"})
    qemu.config.put = AsyncMock()
    monkeypatch.setattr(vm_hardware, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(vm_hardware, "_open_proxmox_session", AsyncMock(return_value=proxmox))

    response = await vm_hardware.patch_vm_hardware(
        120,
        vm_hardware.VMHardwarePatchRequest(memory_mb=8192),
        object(),
        7,
        "pve",
        "operator@example",
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    qemu.config.put.assert_not_awaited()


@pytest.mark.asyncio
async def test_hardware_allows_link_down_while_running(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    qemu = proxmox.session.nodes.return_value.qemu.return_value
    qemu.config.get = AsyncMock(
        return_value={
            "digest": "0123456789abcdef",
            "net0": "e1000=02:00:00:00:00:01,bridge=vmbr0,firewall=1",
        }
    )
    qemu.status.current.get = AsyncMock(return_value={"status": "running"})
    qemu.config.put = AsyncMock(return_value=None)
    monkeypatch.setattr(vm_hardware, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(vm_hardware, "_open_proxmox_session", AsyncMock(return_value=proxmox))

    response = await vm_hardware.patch_vm_hardware(
        120,
        vm_hardware.VMHardwarePatchRequest(
            network_devices=[vm_hardware.NetworkDeviceEdit(device="net0", link_down=True)]
        ),
        object(),
        7,
        "pve",
        "operator@example",
    )

    assert isinstance(response, vm_hardware.VMHardwarePatchResponse)
    qemu.config.put.assert_awaited_once_with(
        net0="e1000=02:00:00:00:00:01,bridge=vmbr0,firewall=1,link_down=1",
        digest="0123456789abcdef",
    )


@pytest.mark.asyncio
async def test_hardware_digest_conflict_is_typed_409_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DigestConflict(Exception):
        status_code = 409
        status_message = "configuration modified"
        content = "digest does not match"
        errors = None

    proxmox = _proxmox()
    qemu = proxmox.session.nodes.return_value.qemu.return_value
    qemu.config.get = AsyncMock(
        return_value={
            "digest": "0123456789abcdef",
            "net0": "virtio=AA:BB,bridge=vmbr0",
        }
    )
    qemu.status.current.get = AsyncMock(return_value={"status": "running"})
    qemu.config.put = AsyncMock(side_effect=DigestConflict())
    monkeypatch.setattr(vm_hardware, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(vm_hardware, "_open_proxmox_session", AsyncMock(return_value=proxmox))

    response = await vm_hardware.patch_vm_hardware(
        120,
        vm_hardware.VMHardwarePatchRequest(
            network_devices=[vm_hardware.NetworkDeviceEdit(device="net0", link_down=True)]
        ),
        object(),
        7,
        "pve",
        "operator@example",
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert json.loads(response.body)["reason"] == "vm_config_digest_conflict"
    assert qemu.config.put.await_count == 1


@pytest.mark.asyncio
async def test_hardware_missing_status_refuses_offline_only_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox()
    qemu = proxmox.session.nodes.return_value.qemu.return_value
    qemu.config.get = AsyncMock(return_value={"digest": "0123456789abcdef"})
    qemu.status.current.get = AsyncMock(return_value={})
    qemu.config.put = AsyncMock()
    monkeypatch.setattr(vm_hardware, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(vm_hardware, "_open_proxmox_session", AsyncMock(return_value=proxmox))

    response = await vm_hardware.patch_vm_hardware(
        120,
        vm_hardware.VMHardwarePatchRequest(memory_mb=4096),
        object(),
        7,
        "pve",
        "operator@example",
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    qemu.config.put.assert_not_awaited()


@pytest.mark.asyncio
async def test_clone_tag_write_uses_fresh_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    config = proxmox.session.nodes.return_value.qemu.return_value.config
    config.get = AsyncMock(return_value={"digest": "fedcba9876543210"})
    config.put = AsyncMock(return_value=None)
    request = vm_clone.TemplateCloneRequest(
        endpoint_id=7,
        source_vmid=9000,
        target_node="pve",
        new_vmid=120,
        name="nested-pve",
        tags=["nested"],
    )

    await vm_clone._write_tags(proxmox, request=request, vmid=120)

    config.get.assert_awaited_once_with(current=1)
    config.put.assert_awaited_once_with(tags="nested", digest="fedcba9876543210")


@pytest.mark.parametrize("bridge", ["-vmbr0", "vmbr..0", "vmbr;0", "vmbr\n0", "vmbr\x000"])
def test_hardware_rejects_hostile_bridge_names(bridge: str) -> None:
    with pytest.raises(ValidationError):
        vm_hardware.NetworkDeviceEdit(device="net0", bridge=bridge)


def test_network_template_matches_fixed_expected_string() -> None:
    assert guest_identity.render_network_interfaces(_identity_request()) == (
        "# Managed by proxbox-api.\n"
        "auto lo\n"
        "iface lo inet loopback\n"
        "\n"
        "auto vmbr0\n"
        "iface vmbr0 inet static\n"
        "    address 10.20.30.40/24\n"
        "    gateway 10.20.30.1\n"
        "    bridge-ports ens18\n"
        "    bridge-stp off\n"
        "    bridge-fd 0\n"
    )


@pytest.mark.asyncio
async def test_identity_refuses_until_every_link_is_down() -> None:
    proxmox = _proxmox()
    proxmox.session.nodes.return_value.qemu.return_value.config.get = AsyncMock(
        return_value={
            "net0": "virtio=AA:BB:CC:DD:EE:01,bridge=vmbr0,link_down=1",
            "net1": "virtio=AA:BB:CC:DD:EE:02,bridge=vmbr1",
        }
    )
    response = await guest_identity._require_all_links_down(proxmox, node="pve", vmid=120)
    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert b'"devices":["net1"]' in response.body


@pytest.mark.asyncio
async def test_identity_refuses_pending_only_link_down() -> None:
    proxmox = _proxmox()
    qemu = proxmox.session.nodes.return_value.qemu.return_value

    async def config_get(**kwargs: object) -> dict[str, str]:
        if kwargs == {"current": 1}:
            return {"net0": "virtio=AA:BB:CC:DD:EE:01,bridge=vmbr0"}
        return {"net0": "virtio=AA:BB:CC:DD:EE:01,bridge=vmbr0,link_down=1"}

    qemu.config.get = AsyncMock(side_effect=config_get)
    qemu.pending.get = AsyncMock(
        return_value=[
            {
                "key": "net0",
                "value": "virtio=AA:BB:CC:DD:EE:01,bridge=vmbr0,link_down=1",
            }
        ]
    )

    response = await guest_identity._require_all_links_down(proxmox, node="pve", vmid=120)

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert json.loads(response.body) == {
        "reason": "network_device_pending_change",
        "message": "Identity changes require every network device to have no pending change.",
        "devices": ["net0"],
    }
    qemu.config.get.assert_awaited_once_with(current=1)


@pytest.mark.asyncio
async def test_identity_revalidates_links_before_first_file_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox()
    qemu = proxmox.session.nodes.return_value.qemu.return_value
    qemu.config.get = AsyncMock(return_value={"net0": "virtio=AA:BB:CC:DD:EE:01,bridge=vmbr0"})
    qemu.pending.get = AsyncMock(return_value=[])
    operation = _operation("identity_change", vmid=120)
    monkeypatch.setattr(
        guest_identity, "_cloud_provision_gate", AsyncMock(return_value=_endpoint())
    )
    monkeypatch.setattr(guest_identity, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(guest_identity, "resolve_qemu_node", AsyncMock(return_value="pve"))
    monkeypatch.setattr(
        guest_identity,
        "_identity_preconditions",
        AsyncMock(return_value=({}, "pve-nested")),
    )
    monkeypatch.setattr(
        guest_identity,
        "admit_operation",
        AsyncMock(return_value=OperationAdmission(operation)),
    )
    monkeypatch.setattr(
        guest_identity,
        "_read_identity_files",
        AsyncMock(
            return_value={
                "/etc/network/interfaces": b"interfaces",
                "/etc/hosts": b"hosts",
                "/etc/hostname": b"hostname",
                "/etc/resolv.conf": b"resolv",
            }
        ),
    )
    write = AsyncMock()
    monkeypatch.setattr(guest_identity, "write_guest_file", write)
    monkeypatch.setattr(guest_identity, "update_operation", _update_operation_mock)

    response = await guest_identity.set_guest_identity(
        120,
        _identity_request(hostname="pve-nested", old_hostname=None),
        object(),
        7,
        "operator@example",
        "pve",
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert json.loads(response.body)["reason"] == "network_links_not_down"
    write.assert_not_awaited()


@pytest.mark.asyncio
async def test_identity_write_uses_fixed_hostnamectl_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    request = _identity_request(hostname="pve-old", old_hostname=None)
    monkeypatch.setattr(
        guest_identity, "_cloud_provision_gate", AsyncMock(return_value=_endpoint())
    )
    monkeypatch.setattr(guest_identity, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(guest_identity, "resolve_qemu_node", AsyncMock(return_value="pve-host"))
    monkeypatch.setattr(
        guest_identity,
        "_identity_preconditions",
        AsyncMock(return_value=({}, "pve-old")),
    )
    operation = _operation("identity_change", vmid=120, node="pve-host")
    monkeypatch.setattr(
        guest_identity,
        "admit_operation",
        AsyncMock(return_value=OperationAdmission(operation)),
    )
    originals = {
        "/etc/network/interfaces": b"interfaces",
        "/etc/hosts": b"hosts",
        "/etc/hostname": b"hostname",
        "/etc/resolv.conf": b"resolv",
    }
    monkeypatch.setattr(guest_identity, "_read_identity_files", AsyncMock(return_value=originals))
    monkeypatch.setattr(guest_identity, "_require_all_links_down", AsyncMock(return_value=None))
    monkeypatch.setattr(guest_identity, "_write_backups", AsyncMock(return_value=None))
    monkeypatch.setattr(guest_identity, "_write_replacements", AsyncMock(return_value=[]))
    monkeypatch.setattr(guest_identity, "update_operation", _update_operation_mock)
    run = AsyncMock(return_value=GuestExecResult(0, "", ""))
    monkeypatch.setattr(guest_identity, "run_guest_argv", run)

    response = await guest_identity.set_guest_identity(
        120,
        request,
        object(),
        7,
        "operator@example",
        "pve-host",
    )

    assert isinstance(response, guest_identity.GuestIdentityWriteResponse)
    assert run.await_args.kwargs["argv"] == ["hostnamectl", "set-hostname", "pve-old"]
    assert response.restart_required is True


@pytest.mark.asyncio
async def test_identity_refuses_rename_when_current_hostname_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox()
    monkeypatch.setattr(
        guest_identity, "_cloud_provision_gate", AsyncMock(return_value=_endpoint())
    )
    monkeypatch.setattr(guest_identity, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(guest_identity, "resolve_qemu_node", AsyncMock(return_value="pve"))
    monkeypatch.setattr(
        guest_identity,
        "_identity_preconditions",
        AsyncMock(return_value=({}, None)),
    )
    write = AsyncMock()
    monkeypatch.setattr(guest_identity, "write_guest_file", write)

    response = await guest_identity.set_guest_identity(
        120,
        _identity_request(hostname="pve-new", old_hostname="pve-old"),
        object(),
        7,
        "operator@example",
        "pve",
    )

    assert isinstance(response, JSONResponse)
    assert json.loads(response.body)["reason"] == "guest_hostname_unavailable"
    write.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    ["execution_error", "timeout", "malformed", "lost_connectivity", "nonzero"],
)
async def test_identity_rename_cluster_probe_failures_never_write(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    proxmox = _proxmox()
    probes: list[object] = [
        GuestExecResult(0, "", ""),
        GuestExecResult(0, "", ""),
    ]
    if failure == "execution_error":
        probes.append(RuntimeError("pvecm failed"))
    elif failure == "timeout":
        probes.append(TimeoutError())
    elif failure == "malformed":
        probes.append(GuestExecResult(None, "", ""))
    elif failure == "lost_connectivity":
        probes.append(ConnectionError("agent disconnected"))
    else:
        probes.append(GuestExecResult(2, "", "cluster status unavailable"))
    monkeypatch.setattr(
        guest_identity, "_cloud_provision_gate", AsyncMock(return_value=_endpoint())
    )
    monkeypatch.setattr(guest_identity, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(guest_identity, "resolve_qemu_node", AsyncMock(return_value="pve"))
    monkeypatch.setattr(
        guest_identity,
        "_identity_preconditions",
        AsyncMock(return_value=({}, "pve-old")),
    )
    monkeypatch.setattr(guest_identity, "run_guest_argv", AsyncMock(side_effect=probes))
    write = AsyncMock()
    monkeypatch.setattr(guest_identity, "write_guest_file", write)

    response = await guest_identity.set_guest_identity(
        120,
        _identity_request(hostname="pve-new", old_hostname="pve-old"),
        object(),
        7,
        "operator@example",
        "pve",
    )

    assert isinstance(response, JSONResponse)
    assert json.loads(response.body)["reason"] == "cluster_status_unavailable"
    write.assert_not_awaited()


@pytest.mark.asyncio
async def test_identity_rename_allows_explicitly_missing_pvecm_binary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = AsyncMock(
        side_effect=[
            GuestExecResult(0, "", ""),
            GuestExecResult(1, "", ""),
        ]
    )
    monkeypatch.setattr(guest_identity, "run_guest_argv", run)

    refusal = await guest_identity._standalone_rename_refusal(_proxmox(), node="pve", vmid=120)

    assert refusal is None
    assert run.await_args_list[1].kwargs["argv"] == ["test", "-x", "/usr/bin/pvecm"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_boundary", [0, 1, 2, 3, 4, 5, 6, 7, 8])
async def test_identity_failure_restores_every_already_written_file(
    monkeypatch: pytest.MonkeyPatch,
    failure_boundary: int,
) -> None:
    proxmox = _proxmox()
    operation = _operation("identity_change", vmid=120)
    session = SimpleNamespace(get=AsyncMock(return_value=operation))
    originals = {
        "/etc/network/interfaces": b"old interfaces",
        "/etc/hosts": b"old hosts",
        "/etc/hostname": b"old hostname",
        "/etc/resolv.conf": b"old resolv",
    }
    backups: dict[str, bytes] = {}
    write_attempts = 0
    injected = False

    async def write_file(
        _proxmox: object,
        *,
        node: str,
        vmid: int,
        path: str,
        content: str | bytes,
    ) -> None:
        nonlocal write_attempts, injected
        assert node == "pve"
        assert vmid == 120
        encoded = content.encode() if isinstance(content, str) else content
        if not injected and failure_boundary < 8 and write_attempts == failure_boundary:
            injected = True
            raise RuntimeError("injected write failure")
        write_attempts += 1
        if ".proxbox-backup-" in path:
            backups[path] = encoded

    async def read_file(
        _proxmox: object,
        *,
        node: str,
        vmid: int,
        path: str,
    ) -> bytes:
        assert node == "pve"
        assert vmid == 120
        return backups[path]

    monkeypatch.setattr(
        guest_identity, "_cloud_provision_gate", AsyncMock(return_value=_endpoint())
    )
    monkeypatch.setattr(guest_identity, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(guest_identity, "resolve_qemu_node", AsyncMock(return_value="pve"))
    monkeypatch.setattr(
        guest_identity,
        "_identity_preconditions",
        AsyncMock(return_value=({}, "pve-nested")),
    )
    monkeypatch.setattr(
        guest_identity,
        "admit_operation",
        AsyncMock(return_value=OperationAdmission(operation)),
    )
    monkeypatch.setattr(guest_identity, "_read_identity_files", AsyncMock(return_value=originals))
    monkeypatch.setattr(guest_identity, "_require_all_links_down", AsyncMock(return_value=None))
    monkeypatch.setattr(guest_identity, "write_guest_file", write_file)
    monkeypatch.setattr(guest_identity, "read_guest_file", read_file)
    monkeypatch.setattr(guest_identity, "update_operation", _update_operation_mock)
    hostname = GuestExecResult(1 if failure_boundary == 8 else 0, "", "")
    monkeypatch.setattr(guest_identity, "run_guest_argv", AsyncMock(return_value=hostname))

    response = await guest_identity.set_guest_identity(
        120,
        _identity_request(hostname="pve-nested", old_hostname=None),
        session,
        7,
        "operator@example",
        "pve",
    )

    assert isinstance(response, JSONResponse)
    body = json.loads(response.body)
    assert body["operation_id"] == operation.id
    assert len(body["files"]) == 4
    assert all(operation.id in row["backup_path"] for row in body["files"])
    expected_written = 4 if failure_boundary == 8 else min(4, max(0, failure_boundary - 3))
    assert sum(row["written"] for row in body["files"]) == expected_written
    assert sum(row["restored"] for row in body["files"]) == expected_written
    assert not any(row["restore_failed"] for row in body["files"])
    assert operation.state == "failed"


@pytest.mark.asyncio
async def test_identity_restore_failure_does_not_skip_later_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recovery = [
        guest_identity.IdentityFileRecovery(
            path="/etc/hosts",
            backup_path="/etc/hosts.proxbox-backup-op",
            sha256="a" * 64,
            written=True,
        ),
        guest_identity.IdentityFileRecovery(
            path="/etc/hostname",
            backup_path="/etc/hostname.proxbox-backup-op",
            sha256="b" * 64,
            written=True,
        ),
    ]
    monkeypatch.setattr(guest_identity, "read_guest_file", AsyncMock(return_value=b"backup"))
    write = AsyncMock(side_effect=[RuntimeError("first restore failed"), None])
    monkeypatch.setattr(guest_identity, "write_guest_file", write)

    await guest_identity._restore_written_files(_proxmox(), node="pve", vmid=120, recovery=recovery)

    assert recovery[0].restore_failed is True
    assert recovery[1].restored is True
    assert write.await_count == 2


@pytest.mark.asyncio
async def test_get_identity_returns_agent_hostname_and_interfaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox()
    monkeypatch.setattr(guest_identity, "_endpoint_for_read", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(guest_identity, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(guest_identity, "resolve_qemu_node", AsyncMock(return_value="pve-host"))
    monkeypatch.setattr(guest_identity, "require_running", AsyncMock(return_value=None))
    monkeypatch.setattr(guest_identity, "require_agent_ping", AsyncMock(return_value=None))
    monkeypatch.setattr(
        guest_identity,
        "guest_agent_get",
        AsyncMock(
            side_effect=[
                {"result": {"host-name": "nested-pve"}},
                {"result": [{"name": "vmbr0", "hardware-address": "AA:BB"}]},
            ]
        ),
    )

    response = await guest_identity.get_guest_identity(120, object(), 7, None)

    assert isinstance(response, guest_identity.GuestIdentityResponse)
    assert response.hostname == "nested-pve"
    assert response.interfaces == [{"name": "vmbr0", "hardware-address": "AA:BB"}]
    proxmox.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_identity_refuses_non_debian_guest(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    monkeypatch.setattr(guest_identity, "require_running", AsyncMock(return_value=None))
    monkeypatch.setattr(guest_identity, "require_agent_ping", AsyncMock(return_value=None))
    monkeypatch.setattr(guest_identity, "_require_all_links_down", AsyncMock(return_value=None))
    monkeypatch.setattr(
        guest_identity,
        "guest_agent_get",
        AsyncMock(side_effect=[{"result": {"id": "rhel"}}, {"result": {"host-name": "node"}}]),
    )

    response = await guest_identity._identity_preconditions(proxmox, node="pve", vmid=120)

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert b'"reason":"guest_os_not_debian_family"' in response.body


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("hostname", "-pve"),
        ("hostname", "pve;id"),
        ("hostname", "pve\nnode"),
        ("hostname", "pve\x00node"),
        ("hostname", "node..name"),
        ("interface", "-vmbr0"),
        ("interface", "vmbr0;id"),
        ("interface", "vmbr0\n"),
        ("bridge_port", "eno1..x"),
        ("address", "10.0.0.1/24;id"),
    ],
)
def test_identity_rejects_hostile_values(field: str, value: str) -> None:
    values = _identity_request().model_dump(mode="json")
    values[field] = value
    with pytest.raises(ValidationError):
        guest_identity.GuestIdentityRequest.model_validate(values)


def test_pveversion_parser_is_bounded_and_typed() -> None:
    rows = guest_packages.parse_pve_versions(
        "proxmox-ve: 8.4.1 (running kernel: 6.8.12)\npve-manager: 8.4.1\ninvalid\n"
    )
    assert [row.model_dump() for row in rows] == [
        {"name": "proxmox-ve", "version": "8.4.1 (running kernel: 6.8.12)"},
        {"name": "pve-manager", "version": "8.4.1"},
    ]


@pytest.mark.asyncio
async def test_get_package_versions_uses_fixed_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    run = AsyncMock(return_value=GuestExecResult(0, "pve-manager: 8.4.1\n", ""))
    monkeypatch.setattr(guest_packages, "_endpoint_for_read", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(guest_packages, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(guest_packages, "resolve_qemu_node", AsyncMock(return_value="pve"))
    monkeypatch.setattr(guest_packages, "_require_debian_guest", AsyncMock(return_value=None))
    monkeypatch.setattr(guest_packages, "run_guest_argv", run)

    response = await guest_packages.get_guest_package_versions(120, object(), 7, None)

    assert isinstance(response, guest_packages.GuestPackageVersionsResponse)
    assert [row.name for row in response.packages] == ["pve-manager"]
    assert run.await_args.kwargs["argv"] == ["pveversion", "--verbose"]


@pytest.mark.asyncio
async def test_start_and_read_upgrade_operation(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    operation = _operation("package_upgrade", vmid=120)
    tracked: list[str] = []
    monkeypatch.setattr(
        guest_packages, "_cloud_provision_gate", AsyncMock(return_value=_endpoint())
    )
    monkeypatch.setattr(guest_packages, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(guest_packages, "resolve_qemu_node", AsyncMock(return_value="pve"))
    monkeypatch.setattr(guest_packages, "_require_debian_guest", AsyncMock(return_value=None))
    monkeypatch.setattr(
        guest_packages,
        "admit_operation",
        AsyncMock(return_value=OperationAdmission(operation)),
    )
    monkeypatch.setattr(
        guest_packages,
        "_track_upgrade",
        lambda _proxmox, operation_id: tracked.append(operation_id),
    )

    accepted = await guest_packages.start_guest_package_upgrade(
        120,
        guest_packages.GuestPackageUpgradeRequest(confirm_vmid=120),
        object(),
        7,
        "operator@example",
        None,
    )
    assert isinstance(accepted, guest_packages.GuestPackageUpgradeAccepted)
    assert tracked == [accepted.operation_id]

    monkeypatch.setattr(
        guest_packages,
        "get_endpoint_operation",
        AsyncMock(return_value=operation),
    )
    monkeypatch.setattr(
        guest_packages,
        "_reconcile_upgrade_status",
        AsyncMock(return_value=operation),
    )
    status_response = await guest_packages.get_guest_package_upgrade(
        120, accepted.operation_id, object(), 7
    )
    assert isinstance(status_response, guest_packages.GuestPackageUpgradeStatus)
    assert status_response.state == "running"


@pytest.mark.asyncio
async def test_upgrade_uses_only_fixed_argv_and_redacts_tail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox()
    operation = _operation("package_upgrade", vmid=120)
    calls: list[list[str]] = []

    async def start(*args: object, **kwargs: object) -> int:
        calls.append(list(kwargs["argv"]))
        return len(calls)

    results = [
        GuestExecResult(0, "token=topsecret", ""),
        GuestExecResult(0, "upgrade complete", ""),
    ]

    async def persist_result(
        _operation_id: str,
        result: GuestExecResult,
        *,
        terminal: bool,
    ) -> NestedNodeOperationRecord:
        operation.output_tail = guest_packages._appended_output(operation, result)
        operation.state = "succeeded" if terminal else "running"
        return operation

    async def persist_reboot(_operation_id: str, required: bool) -> None:
        operation.reboot_required = required

    monkeypatch.setattr(
        guest_packages, "_load_persisted_operation", AsyncMock(return_value=operation)
    )
    monkeypatch.setattr(guest_packages, "start_guest_argv", start)
    monkeypatch.setattr(guest_packages, "poll_guest_pid", AsyncMock(side_effect=results))
    monkeypatch.setattr(guest_packages, "_persist_upgrade_step", AsyncMock(return_value=operation))
    monkeypatch.setattr(guest_packages, "_persist_upgrade_result", persist_result)
    monkeypatch.setattr(guest_packages, "_persist_reboot_required", persist_reboot)
    monkeypatch.setattr(guest_packages, "_detect_reboot_required", AsyncMock(return_value=True))
    await guest_packages._run_upgrade(proxmox, operation.id)

    assert calls == [guest_packages._APT_UPDATE_ARGV, guest_packages._APT_UPGRADE_ARGV]
    assert operation.state == "succeeded"
    assert operation.reboot_required is True
    assert "topsecret" not in operation.output_tail
    assert "token=[redacted]" in operation.output_tail


@pytest.mark.asyncio
async def test_upgrade_confirmation_mismatch_stops_before_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = AsyncMock()
    monkeypatch.setattr(guest_packages, "_cloud_provision_gate", gate)
    response = await guest_packages.start_guest_package_upgrade(
        120,
        guest_packages.GuestPackageUpgradeRequest(confirm_vmid=121),
        object(),
        7,
        "operator@example",
        "pve",
    )
    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    gate.assert_not_awaited()


def _standalone_status(
    endpoint_id: int, version: str = "pve-manager/8.4.1/abc"
) -> cluster_lifecycle.ClusterStatusResponse:
    return cluster_lifecycle.ClusterStatusResponse(
        endpoint_id=endpoint_id,
        cluster_name=None,
        quorate=True,
        nodes=[cluster_lifecycle.ClusterNodeStatus(name="pve", local=True, online=True)],
        standalone=True,
        api_version=1,
        pve_version=version,
    )


def _peer_status(
    endpoint_id: int, version: str = "pve-manager/8.4.2/def"
) -> cluster_lifecycle.ClusterStatusResponse:
    return cluster_lifecycle.ClusterStatusResponse(
        endpoint_id=endpoint_id,
        cluster_name="nestedlab",
        quorate=True,
        nodes=[cluster_lifecycle.ClusterNodeStatus(name="peer", local=True, online=True)],
        standalone=False,
        api_version=1,
        pve_version=version,
    )


@pytest.mark.asyncio
async def test_cluster_create_refuses_existing_cluster(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    monkeypatch.setattr(
        cluster_lifecycle, "_cloud_provision_gate", AsyncMock(return_value=_endpoint())
    )
    monkeypatch.setattr(cluster_lifecycle, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(
        cluster_lifecycle, "_status_snapshot", AsyncMock(return_value=_peer_status(7))
    )
    response = await cluster_lifecycle.create_cluster(
        7,
        cluster_lifecycle.ClusterCreateRequest(
            cluster_name="nestedlab",
            confirm_cluster_name="nestedlab",
        ),
        object(),
        "operator@example",
    )
    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    proxmox.session.cluster.config.post.assert_not_called()


@pytest.mark.asyncio
async def test_cluster_status_success(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    expected = _peer_status(7)
    monkeypatch.setattr(
        cluster_lifecycle, "_endpoint_for_read", AsyncMock(return_value=_endpoint())
    )
    monkeypatch.setattr(cluster_lifecycle, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(cluster_lifecycle, "_status_snapshot", AsyncMock(return_value=expected))

    response = await cluster_lifecycle.get_cluster_status(7, object())

    assert response is expected
    proxmox.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_cluster_create_success(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    proxmox.session.cluster.config.post = AsyncMock(return_value="UPID:pve:create")
    monkeypatch.setattr(
        cluster_lifecycle, "_cloud_provision_gate", AsyncMock(return_value=_endpoint())
    )
    monkeypatch.setattr(cluster_lifecycle, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(
        cluster_lifecycle, "_status_snapshot", AsyncMock(return_value=_standalone_status(7))
    )
    operation = _operation("cluster_create", cluster_name="nestedlab")
    monkeypatch.setattr(
        cluster_lifecycle,
        "admit_operation",
        AsyncMock(return_value=OperationAdmission(operation)),
    )
    monkeypatch.setattr(cluster_lifecycle, "update_operation", _update_operation_mock)

    response = await cluster_lifecycle.create_cluster(
        7,
        cluster_lifecycle.ClusterCreateRequest(
            cluster_name="nestedlab",
            confirm_cluster_name="nestedlab",
            link0="10.0.0.2",
        ),
        object(),
        "operator@example",
    )

    assert response == cluster_lifecycle.ClusterMutationResponse(
        endpoint_id=7,
        cluster_name="nestedlab",
        action="create",
        operation_id=operation.id,
        task_upid="UPID:pve:create",
    )
    proxmox.session.cluster.config.post.assert_awaited_once_with(
        clustername="nestedlab", link0="10.0.0.2"
    )


@pytest.mark.asyncio
async def test_join_refuses_node_with_any_guest(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox()
    monkeypatch.setattr(
        cluster_lifecycle,
        "get_cluster_resources",
        AsyncMock(return_value=[SimpleNamespace(type="qemu", vmid=120)]),
    )
    response = await cluster_lifecycle._joining_guest_refusal(proxmox)
    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert b'"guest_count":1' in response.body


@pytest.mark.parametrize(
    "name",
    ["-cluster", "cluster..x", "cluster;id", "cluster\nname", "cluster\x00name", "--help"],
)
def test_cluster_name_rejects_hostile_values(name: str) -> None:
    with pytest.raises(ValidationError):
        cluster_lifecycle.ClusterCreateRequest(
            cluster_name=name,
            confirm_cluster_name=name,
        )


@pytest.mark.asyncio
async def test_join_password_never_appears_in_response_or_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "join-password-test-value"
    joining = _proxmox()
    peer = _proxmox()
    joining.session.cluster.config.join.post = AsyncMock(
        side_effect=RuntimeError(f"failed password={secret}")
    )
    joining_endpoint = _endpoint(7)
    peer_endpoint = _endpoint(8, password=secret)
    monkeypatch.setattr(
        cluster_lifecycle,
        "_cloud_provision_gate",
        AsyncMock(return_value=joining_endpoint),
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "_endpoint_for_read",
        AsyncMock(return_value=peer_endpoint),
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "_open_join_sessions",
        AsyncMock(return_value=(joining, peer)),
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "_validate_joining_node",
        AsyncMock(return_value=_standalone_status(7)),
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "_status_snapshot",
        AsyncMock(return_value=_peer_status(8)),
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "_join_authority",
        AsyncMock(return_value=("nestedlab", "AA:BB", "10.0.0.2", secret)),
    )
    operation = _operation(
        "cluster_join",
        peer_endpoint_id=8,
        cluster_name="nestedlab",
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "admit_operation",
        AsyncMock(return_value=OperationAdmission(operation)),
    )
    monkeypatch.setattr(cluster_lifecycle, "update_operation", _update_operation_mock)
    caplog.set_level(logging.DEBUG)

    response = await cluster_lifecycle.join_cluster(
        7,
        cluster_lifecycle.ClusterJoinRequest(
            peer_endpoint_id=8,
            confirm_cluster_name="nestedlab",
        ),
        object(),
        "operator@example",
    )

    assert isinstance(response, JSONResponse)
    combined = (
        response.body.decode() + "\n" + "\n".join(record.getMessage() for record in caplog.records)
    )
    assert secret not in combined


@pytest.mark.parametrize(
    ("joining", "peer", "confirm_name", "reason"),
    [
        (_standalone_status(7), _standalone_status(8), "nestedlab", "peer_not_clustered"),
        (_standalone_status(7), _peer_status(8), "other", "confirm_cluster_name_mismatch"),
        (
            _standalone_status(7),
            _peer_status(8).model_copy(update={"api_version": 2}),
            "nestedlab",
            "cluster_api_version_mismatch",
        ),
        (
            _standalone_status(7, "pve-manager/7.4.1/abc"),
            _peer_status(8),
            "nestedlab",
            "pve_major_version_mismatch",
        ),
    ],
)
def test_join_compatibility_refusals(
    joining: cluster_lifecycle.ClusterStatusResponse,
    peer: cluster_lifecycle.ClusterStatusResponse,
    confirm_name: str,
    reason: str,
) -> None:
    response = cluster_lifecycle._compatibility_refusal(joining, peer, confirm_name)
    assert isinstance(response, JSONResponse)
    assert json.loads(response.body)["reason"] == reason


@pytest.mark.asyncio
async def test_join_refuses_peer_without_password(monkeypatch: pytest.MonkeyPatch) -> None:
    peer = _proxmox()
    peer.session.cluster.config.join.get = AsyncMock(
        return_value={
            "totem": {"cluster_name": "nestedlab"},
            "preferred_node": "peer",
            "nodelist": [{"name": "peer", "pve_fp": "AA:BB", "pve_addr": "10.0.0.2"}],
        }
    )
    response = await cluster_lifecycle._join_authority(
        peer,
        _endpoint(8, password=None),
        _peer_status(8),
        "nestedlab",
    )
    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert b'"reason":"peer_password_required"' in response.body


@pytest.mark.asyncio
async def test_cluster_join_success_uses_server_side_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "server-side-only"
    joining = _proxmox()
    peer = _proxmox()
    joining.session.cluster.config.join.post = AsyncMock(return_value="UPID:pve:join")
    monkeypatch.setattr(
        cluster_lifecycle, "_cloud_provision_gate", AsyncMock(return_value=_endpoint(7))
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "_endpoint_for_read",
        AsyncMock(return_value=_endpoint(8, password=secret)),
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "_open_join_sessions",
        AsyncMock(return_value=(joining, peer)),
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "_validate_joining_node",
        AsyncMock(return_value=_standalone_status(7)),
    )
    monkeypatch.setattr(
        cluster_lifecycle, "_status_snapshot", AsyncMock(return_value=_peer_status(8))
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "_join_authority",
        AsyncMock(return_value=("nestedlab", "AA:BB", "10.0.0.2", secret)),
    )
    operation = _operation(
        "cluster_join",
        peer_endpoint_id=8,
        cluster_name="nestedlab",
    )
    monkeypatch.setattr(
        cluster_lifecycle,
        "admit_operation",
        AsyncMock(return_value=OperationAdmission(operation)),
    )
    monkeypatch.setattr(cluster_lifecycle, "update_operation", _update_operation_mock)

    response = await cluster_lifecycle.join_cluster(
        7,
        cluster_lifecycle.ClusterJoinRequest(
            peer_endpoint_id=8,
            confirm_cluster_name="nestedlab",
            link0="10.0.0.3",
        ),
        object(),
        "operator@example",
    )

    assert response == cluster_lifecycle.ClusterMutationResponse(
        endpoint_id=7,
        cluster_name="nestedlab",
        action="join",
        operation_id=operation.id,
        task_upid="UPID:pve:join",
    )
    joining.session.cluster.config.join.post.assert_awaited_once_with(
        hostname="10.0.0.2",
        fingerprint="AA:BB",
        password=secret,
        link0="10.0.0.3",
    )


WRITE_ROUTE_METHODS = (
    ("POST", "/cloud/vm/clone", "clone"),
    ("PATCH", "/cloud/vm/{vmid}/hardware", "hardware"),
    ("POST", "/cloud/vm/{vmid}/guest/identity", "identity"),
    ("POST", "/cloud/vm/{vmid}/guest/packages/upgrade", "packages"),
    ("POST", "/cloud/cluster/{endpoint_id}/create", "cluster_create"),
    ("POST", "/cloud/cluster/{endpoint_id}/join", "cluster_join"),
    (
        "POST",
        "/cloud/cluster/operations/{operation_id}/acknowledge",
        "cluster_acknowledge",
    ),
)


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "route_name"), WRITE_ROUTE_METHODS)
async def test_every_new_write_route_stops_at_allow_writes_gate(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    route_name: str,
) -> None:
    assert method in {"POST", "PATCH"}
    assert path.startswith("/cloud/")
    refusal = JSONResponse(
        status_code=403,
        content={"reason": "writes_disabled_for_endpoint"},
    )
    modules = (vm_clone, vm_hardware, guest_identity, guest_packages, cluster_lifecycle)
    for module in modules:
        monkeypatch.setattr(module, "_cloud_provision_gate", AsyncMock(return_value=refusal))
    opened = AsyncMock()
    for module in modules:
        monkeypatch.setattr(module, "_open_proxmox_session", opened, raising=False)

    if route_name == "clone":
        response = await vm_clone.clone_template_without_cloud_init(
            vm_clone.TemplateCloneRequest(
                endpoint_id=7,
                source_vmid=9000,
                target_node="pve",
                name="nested-pve",
            ),
            object(),
            "operator@example",
        )
    elif route_name == "hardware":
        response = await vm_hardware.patch_vm_hardware(
            120,
            vm_hardware.VMHardwarePatchRequest(memory_mb=4096),
            object(),
            7,
            "pve",
            "operator@example",
        )
    elif route_name == "identity":
        response = await guest_identity.set_guest_identity(
            120,
            _identity_request(),
            object(),
            7,
            "operator@example",
            "pve",
        )
    elif route_name == "packages":
        response = await guest_packages.start_guest_package_upgrade(
            120,
            guest_packages.GuestPackageUpgradeRequest(confirm_vmid=120),
            object(),
            7,
            "operator@example",
            "pve",
        )
    elif route_name == "cluster_create":
        response = await cluster_lifecycle.create_cluster(
            7,
            cluster_lifecycle.ClusterCreateRequest(
                cluster_name="nestedlab",
                confirm_cluster_name="nestedlab",
            ),
            object(),
            "operator@example",
        )
    elif route_name == "cluster_join":
        response = await cluster_lifecycle.join_cluster(
            7,
            cluster_lifecycle.ClusterJoinRequest(
                peer_endpoint_id=8,
                confirm_cluster_name="nestedlab",
            ),
            object(),
            "operator@example",
        )
    else:
        response = await cluster_lifecycle.acknowledge_cluster_operation(
            "11111111-1111-4111-8111-111111111111",
            cluster_lifecycle.ClusterOperationAcknowledgeRequest(
                confirm_operation_id="11111111-1111-4111-8111-111111111111"
            ),
            object(),
            7,
            "operator@example",
        )

    assert response is refusal
    opened.assert_not_awaited()


def test_join_response_shape_contains_no_secret_fields() -> None:
    response = cluster_lifecycle.ClusterMutationResponse(
        endpoint_id=7,
        cluster_name="nestedlab",
        action="join",
    )
    encoded = json.dumps(response.model_dump())
    assert "password" not in encoded
    assert "token" not in encoded
