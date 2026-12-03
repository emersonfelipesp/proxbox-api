"""Individual sync route handlers."""

from fastapi import APIRouter, Depends

from proxbox_api.routes.sync.branch_scope import NETBOX_BRANCH_SCOPE_DEPENDENCY
from proxbox_api.routes.sync.individual import (
    backup,
    backup_routine,
    cluster,
    device,
    disk,
    interface,
    ip,
    replication,
    snapshot,
    storage,
    task_history,
    vm,
)
from proxbox_api.services.sync.sync_state_writer import reset_sidecar_availability_cache

router = APIRouter(dependencies=[Depends(reset_sidecar_availability_cache)])

_branch_dependencies = [NETBOX_BRANCH_SCOPE_DEPENDENCY]

router.include_router(
    backup.router,
    tags=["sync / individual / backup"],
    dependencies=_branch_dependencies,
)
router.include_router(
    backup_routine.router,
    tags=["sync / individual / backup-routine"],
    dependencies=_branch_dependencies,
)
router.include_router(cluster.router, tags=["sync / individual / cluster"])
router.include_router(
    device.router,
    tags=["sync / individual / device"],
    dependencies=_branch_dependencies,
)
router.include_router(vm.router, tags=["sync / individual / vm"], dependencies=_branch_dependencies)
router.include_router(
    interface.router,
    tags=["sync / individual / interface"],
    dependencies=_branch_dependencies,
)
router.include_router(ip.router, tags=["sync / individual / ip"], dependencies=_branch_dependencies)
router.include_router(
    disk.router,
    tags=["sync / individual / disk"],
    dependencies=_branch_dependencies,
)
router.include_router(
    storage.router,
    tags=["sync / individual / storage"],
    dependencies=_branch_dependencies,
)
router.include_router(
    snapshot.router,
    tags=["sync / individual / snapshot"],
    dependencies=_branch_dependencies,
)
router.include_router(
    task_history.router,
    tags=["sync / individual / task-history"],
    dependencies=_branch_dependencies,
)
router.include_router(
    replication.router,
    tags=["sync / individual / replication"],
    dependencies=_branch_dependencies,
)
