"""Contract tests: no field the plugin sends may be dropped without a trace.

The payload shapes below are transcribed from the ``netbox-proxbox`` payload
builders. ``LEGACY_*`` is what the published plugin sends; ``CANONICAL_*`` is
what the plugin sends once it uses the schema field names. Both must produce
the same Proxmox change.
"""

from __future__ import annotations

import pytest

from proxbox_api.routes.intent.dispatchers.common import (
    unapplied_fields,
    with_unapplied_note,
)
from proxbox_api.routes.intent.dispatchers.lxc_create import _build_lxc_create_params
from proxbox_api.routes.intent.dispatchers.lxc_update import _build_lxc_update_delta
from proxbox_api.routes.intent.dispatchers.qemu_create import _build_qemu_create_params
from proxbox_api.routes.intent.dispatchers.qemu_update import _build_qemu_update_delta
from proxbox_api.routes.intent.schemas import ApplyDiff, LXCIntentPayload, VMIntentPayload

LEGACY_QEMU = {
    "vmid": 101,
    "name": "vm-101",
    "node": "pve01",
    "cores": 4,
    "memory": 8192,
    "disk_gb": 50,
    "storage": "local-lvm",
    "iso": "local:iso/debian-12.iso",
    "template_vmid": None,
    "tags": ["prod"],
    "description": "edge router",
}
CANONICAL_QEMU = {
    **{key: value for key, value in LEGACY_QEMU.items() if key != "memory"},
    "memory_mib": 8192,
}
LEGACY_LXC = {
    "vmid": 201,
    "name": "ct-201",
    "node": "pve01",
    "cores": 2,
    "memory": 2048,
    "swap": 512,
    "rootfs": "local-lvm:8",
    "storage": "local-lvm",
    "ostemplate": "local:vztmpl/debian-12.tar.zst",
    "tags": ["prod"],
    "description": "dns cache",
}
CANONICAL_LXC = {
    **{key: value for key, value in LEGACY_LXC.items() if key not in ("memory", "name")},
    "memory_mib": 2048,
    "hostname": "ct-201",
}
CURRENT_QEMU = {"name": "vm-old", "cores": 2, "memory": 2048, "tags": "old", "description": "x\n"}
CURRENT_LXC = {"hostname": "ct-old", "cores": 1, "memory": 512, "swap": 0, "tags": "old"}


@pytest.mark.parametrize("raw", [LEGACY_QEMU, CANONICAL_QEMU], ids=["legacy", "canonical"])
def test_qemu_update_applies_every_supported_plugin_field(raw):
    payload = VMIntentPayload.model_validate(raw)

    assert _build_qemu_update_delta(payload, CURRENT_QEMU) == {
        "name": "vm-101",
        "cores": 4,
        "memory": 8192,
        "tags": "prod",
        "description": "edge router",
    }
    assert unapplied_fields(payload) == ["disk_gb"]


@pytest.mark.parametrize("raw", [LEGACY_LXC, CANONICAL_LXC], ids=["legacy", "canonical"])
def test_lxc_update_applies_every_supported_plugin_field(raw):
    payload = LXCIntentPayload.model_validate(raw)

    assert _build_lxc_update_delta(payload, CURRENT_LXC) == {
        "hostname": "ct-201",
        "cores": 2,
        "memory": 2048,
        "swap": 512,
        "tags": "prod",
        "description": "dns cache",
    }
    assert unapplied_fields(payload) == []


@pytest.mark.parametrize("raw", [LEGACY_QEMU, CANONICAL_QEMU], ids=["legacy", "canonical"])
def test_qemu_create_params_carry_memory_description_and_iso(raw):
    params = _build_qemu_create_params(VMIntentPayload.model_validate(raw))

    assert params["memory"] == 8192
    assert params["description"] == "edge router"
    assert params["ide2"] == "local:iso/debian-12.iso,media=cdrom"


@pytest.mark.parametrize("raw", [LEGACY_LXC, CANONICAL_LXC], ids=["legacy", "canonical"])
def test_lxc_create_params_carry_hostname_memory_swap_rootfs_and_description(raw):
    params = _build_lxc_create_params(LXCIntentPayload.model_validate(raw))

    assert params["hostname"] == "ct-201"
    assert params["memory"] == 2048
    assert params["swap"] == 512
    assert params["rootfs"] == "local-lvm:8"
    assert params["description"] == "dns cache"


def test_apply_diff_coercion_keeps_legacy_aliases():
    diff = ApplyDiff(op="update", kind="lxc", payload=LEGACY_LXC)

    assert isinstance(diff.payload, LXCIntentPayload)
    assert diff.payload.hostname == "ct-201"
    assert diff.payload.memory_mib == 2048


def test_description_matching_ignores_the_trailing_newline_proxmox_appends():
    payload = VMIntentPayload.model_validate(
        {"vmid": 101, "node": "pve01", "description": "edge router"}
    )

    assert _build_qemu_update_delta(payload, {"description": "edge router\n"}) == {}


def test_null_description_and_swap_request_no_change():
    payload = LXCIntentPayload.model_validate(
        {"vmid": 201, "node": "pve01", "description": None, "swap": None}
    )

    assert _build_lxc_update_delta(payload, {"description": "kept", "swap": 256}) == {}


def test_unknown_keys_are_reported_and_empty_values_are_not():
    payload = VMIntentPayload.model_validate(
        {"vmid": 101, "node": "pve01", "bogus": "x", "also_bogus": None, "disk_gb": None}
    )

    assert unapplied_fields(payload) == ["bogus"]
    assert with_unapplied_note("Done", payload) == "Done. Not applied (unsupported fields): bogus"
    assert with_unapplied_note("", payload) == "Not applied (unsupported fields): bogus"


def test_note_is_absent_when_every_field_was_applied():
    payload = VMIntentPayload.model_validate({"vmid": 101, "node": "pve01", "cores": 2})

    assert with_unapplied_note("Done", payload) == "Done"
