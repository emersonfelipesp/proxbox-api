"""Cloud Portal provisioning routes."""

from proxbox_api.routes.cloud.azure_vhd_imports import router as azure_vhd_imports_router
from proxbox_api.routes.cloud.catalog import versions_router
from proxbox_api.routes.cloud.cluster_lifecycle import router as cluster_lifecycle_router
from proxbox_api.routes.cloud.firecracker import router as firecracker_router
from proxbox_api.routes.cloud.guest_identity import router as guest_identity_router
from proxbox_api.routes.cloud.guest_packages import router as guest_packages_router
from proxbox_api.routes.cloud.image_factory import router as image_factory_router
from proxbox_api.routes.cloud.lxc import router as lxc_router
from proxbox_api.routes.cloud.network import router as network_router
from proxbox_api.routes.cloud.node_network import router as node_network_router
from proxbox_api.routes.cloud.provision import router as provision_router
from proxbox_api.routes.cloud.provision_stream import stream_router as provision_stream_router
from proxbox_api.routes.cloud.pve_template import router as pve_template_router
from proxbox_api.routes.cloud.qemu_disks import router as qemu_disks_router
from proxbox_api.routes.cloud.qemu_templates import router as qemu_templates_router
from proxbox_api.routes.cloud.storage_downloads import router as storage_downloads_router
from proxbox_api.routes.cloud.template_images import router as template_images_router
from proxbox_api.routes.cloud.templates import router as templates_router
from proxbox_api.routes.cloud.vm_clone import router as vm_clone_router
from proxbox_api.routes.cloud.vm_hardware import router as vm_hardware_router

__all__ = (
    "azure_vhd_imports_router",
    "cluster_lifecycle_router",
    "guest_identity_router",
    "guest_packages_router",
    "lxc_router",
    "provision_router",
    "provision_stream_router",
    "firecracker_router",
    "image_factory_router",
    "pve_template_router",
    "network_router",
    "node_network_router",
    "qemu_templates_router",
    "qemu_disks_router",
    "storage_downloads_router",
    "template_images_router",
    "templates_router",
    "versions_router",
    "vm_clone_router",
    "vm_hardware_router",
)
