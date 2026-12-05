"""Normalize Proxmox backup values for the netbox-proxbox contract."""

from __future__ import annotations

_BACKUP_SUBTYPE_ALIASES: dict[str, str] = {
    "ct": "lxc",
    "lxc": "lxc",
    "pbs-ct": "lxc",
    "pbs-vm": "qemu",
    "qemu": "qemu",
    "vm": "qemu",
}

_BACKUP_FORMAT_ALIASES: dict[str, str] = {
    "zst": "tzst",
    "vma.zst": "tzst",
    "vma.zstd": "tzst",
    "pbs-ct": "pbs-ct",
    "pbs-vm": "pbs-vm",
    "qcow2": "qcow2",
    "raw": "raw",
    "tgz": "tgz",
    "tbz": "tbz",
    "tar": "tar",
    "iso": "iso",
    "tzst": "tzst",
}


def normalize_backup_subtype(raw_subtype: object, volume_id: object) -> str:
    """Return a backup subtype accepted by the netbox-proxbox serializer."""
    text = str(raw_subtype or "").strip().lower()
    if text in _BACKUP_SUBTYPE_ALIASES:
        return _BACKUP_SUBTYPE_ALIASES[text]

    volid = str(volume_id or "").lower()
    if "/ct/" in volid:
        return "lxc"
    if "/vm/" in volid:
        return "qemu"
    return "undefined"


def normalize_backup_format(raw_format: object, volume_id: object) -> str:
    """Return a backup format accepted by the netbox-proxbox serializer."""
    text = str(raw_format or "").strip().lower()
    if text in _BACKUP_FORMAT_ALIASES:
        return _BACKUP_FORMAT_ALIASES[text]

    volid = str(volume_id or "").lower()
    if "/ct/" in volid:
        return "pbs-ct"
    if "/vm/" in volid:
        return "pbs-vm"
    return "undefined"
