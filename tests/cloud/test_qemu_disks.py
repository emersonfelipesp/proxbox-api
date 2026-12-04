"""Typed QEMU disk inventory and move route tests."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from proxbox_api.routes.cloud import qemu_disks


def _proxmox(config: dict[str, object], move_result: object = "UPID:pve1:move") -> SimpleNamespace:
    sdk = MagicMock()
    qemu = sdk.nodes.return_value.qemu.return_value
    qemu.config.get = AsyncMock(return_value=config)
    qemu.move_disk.post = AsyncMock(return_value=move_result)
    return SimpleNamespace(session=sdk, aclose=AsyncMock())


def _endpoint() -> SimpleNamespace:
    return SimpleNamespace(id=7, name="pve")


@pytest.mark.asyncio
async def test_list_qemu_disks_parses_supported_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox(
        {
            "template": "0",
            "scsi0": "local:100/vm-100-disk-0.qcow2,size=32G",
            "virtio1": "local-lvm:vm-100-disk-1,format=raw,size=8G",
            "efidisk0": "local-lvm:vm-100-disk-2,efitype=4m,size=4M",
            "tpmstate0": "local-lvm:vm-100-disk-3,size=4M",
            "unused0": "local:100/vm-100-disk-4.raw,size=1G",
            "ide2": "local:iso/debian.iso,media=cdrom",
            "sata0": "none,media=cdrom",
            "net0": "virtio=00:11:22:33:44:55,bridge=vmbr0",
        }
    )
    monkeypatch.setattr(qemu_disks, "_endpoint_for_read", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(qemu_disks, "_open_proxmox_session", AsyncMock(return_value=proxmox))

    response = await qemu_disks.list_qemu_disks(100, object(), 7, "pve1")

    assert isinstance(response, qemu_disks.QemuDiskListResponse)
    assert response.template is False
    assert [disk.disk for disk in response.disks] == [
        "efidisk0",
        "scsi0",
        "tpmstate0",
        "unused0",
        "virtio1",
    ]
    assert response.disks[1].model_dump() == {
        "disk": "scsi0",
        "volume_id": "local:100/vm-100-disk-0.qcow2",
        "storage": "local",
        "format": "qcow2",
        "size": "32G",
        "movable": True,
        "refusal_reason": None,
    }
    assert response.disks[3].movable is False
    assert response.disks[3].refusal_reason == "unused_disk"
    proxmox.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_move_qemu_disk_dispatches_once_and_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox({"scsi0": "local:100/vm-100-disk-0.qcow2,size=32G"})
    monkeypatch.setattr(qemu_disks, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(qemu_disks, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(
        qemu_disks,
        "get_node_task_status",
        AsyncMock(return_value=SimpleNamespace(status="stopped", exitstatus="OK")),
    )
    request = qemu_disks.QemuDiskMoveRequest(
        endpoint_id=7,
        node="pve1",
        disk="scsi0",
        target_storage="local-lvm",
        format="raw",
        delete_source=True,
        wait=True,
        timeout_seconds=30,
    )

    response = await qemu_disks.move_qemu_disk(100, request, object())

    assert isinstance(response, qemu_disks.QemuDiskMoveResponse)
    assert response.model_dump() == {
        "endpoint_id": 7,
        "node": "pve1",
        "vmid": 100,
        "disk": "scsi0",
        "source_storage": "local",
        "target_storage": "local-lvm",
        "upid": "UPID:pve1:move",
        "task_status": "stopped",
        "exitstatus": "OK",
    }
    proxmox.session.nodes.return_value.qemu.return_value.move_disk.post.assert_awaited_once_with(
        disk="scsi0",
        storage="local-lvm",
        delete=1,
        format="raw",
    )


@pytest.mark.asyncio
async def test_move_qemu_disk_refuses_template_without_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox({"template": 1, "scsi0": "local:100/base-100-disk-0.qcow2,size=32G"})
    monkeypatch.setattr(qemu_disks, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(qemu_disks, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    request = qemu_disks.QemuDiskMoveRequest(
        endpoint_id=7,
        node="pve1",
        disk="scsi0",
        target_storage="local-lvm",
    )

    response = await qemu_disks.move_qemu_disk(100, request, object())

    assert response.status_code == 409
    proxmox.session.nodes.return_value.qemu.return_value.move_disk.post.assert_not_awaited()


@pytest.mark.asyncio
async def test_move_qemu_disk_does_not_retry_post(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox({"scsi0": "local:100/vm-100-disk-0.qcow2,size=32G"})
    post = proxmox.session.nodes.return_value.qemu.return_value.move_disk.post
    refusal = RuntimeError("disk is locked by backup")
    refusal.status_code = 400  # type: ignore[attr-defined]
    post.side_effect = refusal
    monkeypatch.setattr(qemu_disks, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(qemu_disks, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    request = qemu_disks.QemuDiskMoveRequest(
        endpoint_id=7,
        node="pve1",
        disk="scsi0",
        target_storage="local-lvm",
    )

    response = await qemu_disks.move_qemu_disk(100, request, object())

    assert response.status_code == 409
    post.assert_awaited_once()


@pytest.mark.parametrize(
    ("field", "value"),
    [("disk", "unused0"), ("disk", "scsi-1"), ("target_storage", "bad/storage")],
)
def test_move_request_rejects_invalid_identifiers(field: str, value: str) -> None:
    payload = {
        "endpoint_id": 7,
        "node": "pve1",
        "disk": "scsi0",
        "target_storage": "local-lvm",
    }
    payload[field] = value

    with pytest.raises(ValidationError):
        qemu_disks.QemuDiskMoveRequest.model_validate(payload)


def test_task_succeeded_accepts_ok_and_warnings_only() -> None:
    from proxbox_api.routes.cloud.qemu_disks import _task_succeeded

    assert _task_succeeded(None)
    assert _task_succeeded("OK")
    assert _task_succeeded("WARNINGS: 2")
    assert not _task_succeeded("storage migration failed: no space left")
