"""Durable nested-node operation admission and recovery tests."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from proxbox_api.database import NestedNodeOperationLeaseRecord, NestedNodeOperationRecord
from proxbox_api.routes.cloud import cluster_lifecycle, guest_packages
from proxbox_api.routes.cloud.nested_guest import GuestExecResult
from proxbox_api.routes.cloud.nested_operations import (
    admit_operation,
    cluster_scope,
    get_operation,
    guest_scope,
    update_operation,
)


def _factory(db_engine):
    url = str(db_engine.url).replace("sqlite:///", "sqlite+aiosqlite:///")
    engine = create_async_engine(url, connect_args={"check_same_thread": False})
    return engine, async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _proxmox() -> SimpleNamespace:
    return SimpleNamespace(session=MagicMock(), aclose=AsyncMock())


def _endpoint(endpoint_id: int) -> SimpleNamespace:
    return SimpleNamespace(id=endpoint_id, name=f"endpoint-{endpoint_id}")


def _cluster_status(
    endpoint_id: int,
    *,
    local_name: str,
    members: list[str],
    cluster_name: str | None = "nestedlab",
    quorate: bool = True,
) -> cluster_lifecycle.ClusterStatusResponse:
    return cluster_lifecycle.ClusterStatusResponse(
        endpoint_id=endpoint_id,
        cluster_name=cluster_name,
        quorate=quorate,
        nodes=[
            cluster_lifecycle.ClusterNodeStatus(
                name=name,
                local=name == local_name,
                online=True,
            )
            for name in members
        ],
        standalone=cluster_name is None,
        api_version=1,
        pve_version="pve-manager/8.4.1/abc",
    )


@pytest.mark.asyncio
async def test_guest_admission_is_unique_and_visible_to_second_application(db_engine) -> None:
    engine_one, factory_one = _factory(db_engine)
    engine_two, factory_two = _factory(db_engine)
    try:

        async def attempt(factory, kind: str, actor: str):
            async with factory() as session:
                return await admit_operation(
                    session,
                    endpoint_id=7,
                    kind=kind,
                    actor=actor,
                    scopes=[guest_scope(7, 120)],
                    vmid=120,
                    node="pve",
                )

        results = await asyncio.gather(
            attempt(factory_one, "package_upgrade", "operator@example"),
            attempt(factory_two, "identity_change", "second@example"),
        )
        admitted = next(result for result in results if result.operation is not None)
        duplicate = next(result for result in results if result.operation is None)
        assert admitted.operation is not None
        async with factory_two() as second:
            loaded = await get_operation(second, admitted.operation.id)
        assert duplicate.operation is None
        assert duplicate.blocking_operation_id == admitted.operation.id
        assert loaded is not None
        assert loaded.actor in {"operator@example", "second@example"}
    finally:
        await engine_one.dispose()
        await engine_two.dispose()


@pytest.mark.asyncio
async def test_upgrade_timeout_recovers_stored_pid_and_blocks_duplicate(
    db_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = _factory(db_engine)
    proxmox = _proxmox()
    monkeypatch.setattr(guest_packages, "get_async_sessionmaker", lambda: factory)
    monkeypatch.setattr(guest_packages, "start_guest_argv", AsyncMock(return_value=4321))
    monkeypatch.setattr(guest_packages, "poll_guest_pid", AsyncMock(side_effect=TimeoutError()))
    try:
        async with factory() as session:
            admission = await admit_operation(
                session,
                endpoint_id=7,
                kind="package_upgrade",
                actor="operator@example",
                scopes=[guest_scope(7, 120)],
                vmid=120,
                node="pve",
            )
        assert admission.operation is not None
        operation_id = admission.operation.id

        await guest_packages._run_upgrade(proxmox, operation_id)

        async with factory() as session:
            recovered = await get_operation(session, operation_id)
            assert recovered is not None
            recovered_state = recovered.state
            recovered_pid = recovered.guest_pid
            recovered_summary = recovered.result_summary
            duplicate = await admit_operation(
                session,
                endpoint_id=7,
                kind="package_upgrade",
                actor="operator@example",
                scopes=[guest_scope(7, 120)],
                vmid=120,
                node="pve",
            )
        assert recovered_state == "recovery_required"
        assert recovered_pid == 4321
        assert recovered_summary == {
            "stage": "apt_update",
            "recovery_reason": "observation_timeout",
        }
        assert duplicate.operation is None
        assert duplicate.blocking_operation_id == operation_id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_restart_status_reconciles_guest_pid_and_hides_other_endpoint(
    db_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine_one, factory_one = _factory(db_engine)
    engine_two, factory_two = _factory(db_engine)
    proxmox = _proxmox()
    monkeypatch.setattr(guest_packages, "_endpoint_for_read", AsyncMock(return_value=_endpoint(7)))
    monkeypatch.setattr(guest_packages, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    monkeypatch.setattr(
        guest_packages,
        "guest_exec_status",
        AsyncMock(return_value=GuestExecResult(37, "bounded", "")),
    )
    try:
        async with factory_one() as first:
            admission = await admit_operation(
                first,
                endpoint_id=7,
                kind="package_upgrade",
                actor="operator@example",
                scopes=[guest_scope(7, 120)],
                vmid=120,
                node="pve",
            )
            assert admission.operation is not None
            await update_operation(
                first,
                admission.operation,
                guest_pid=99,
                result_summary={"stage": "dist_upgrade"},
            )
        guest_packages._operation_tasks.pop(admission.operation.id, None)

        async with factory_two() as second:
            hidden = await guest_packages.get_guest_package_upgrade(
                120,
                admission.operation.id,
                second,
                8,
            )
            status_response = await guest_packages.get_guest_package_upgrade(
                120,
                admission.operation.id,
                second,
                7,
            )
        assert isinstance(hidden, JSONResponse)
        assert hidden.status_code == 404
        assert isinstance(status_response, guest_packages.GuestPackageUpgradeStatus)
        assert status_response.state == "failed"
        assert status_response.exit_code == 37

        async with factory_one() as first:
            replacement = await admit_operation(
                first,
                endpoint_id=7,
                kind="package_upgrade",
                actor="operator@example",
                scopes=[guest_scope(7, 120)],
                vmid=120,
                node="pve",
            )
        assert replacement.operation is not None
    finally:
        await engine_one.dispose()
        await engine_two.dispose()


@pytest.mark.asyncio
async def test_identity_restore_failure_retains_blocker_for_retry(db_engine) -> None:
    engine, factory = _factory(db_engine)
    try:
        async with factory() as session:
            admission = await admit_operation(
                session,
                endpoint_id=7,
                kind="identity_change",
                actor="operator@example",
                scopes=[guest_scope(7, 120)],
                vmid=120,
                node="pve",
            )
            assert admission.operation is not None
            operation_id = admission.operation.id
            await update_operation(
                session,
                admission.operation,
                state="recovery_required",
                result_summary={
                    "files": [
                        {
                            "path": "/etc/hostname",
                            "backup_path": ("/etc/hostname.proxbox-backup-" + operation_id),
                            "sha256": "a" * 64,
                            "written": True,
                            "restored": False,
                            "restore_failed": True,
                        }
                    ]
                },
            )
            retry = await admit_operation(
                session,
                endpoint_id=7,
                kind="identity_change",
                actor="operator@example",
                scopes=[guest_scope(7, 120)],
                vmid=120,
                node="pve",
            )
        assert retry.operation is None
        assert retry.blocking_operation_id == operation_id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_join_response_loss_is_recovery_required_and_secret_free(
    db_engine,
) -> None:
    engine, factory = _factory(db_engine)
    secret = "join-password-never-persist"
    proxmox = _proxmox()
    proxmox.session.cluster.config.join.post = AsyncMock(
        side_effect=RuntimeError(f"transport lost password={secret}")
    )
    try:
        async with factory() as session:
            admission = await admit_operation(
                session,
                endpoint_id=7,
                peer_endpoint_id=8,
                kind="cluster_join",
                actor="operator@example",
                scopes=[cluster_scope(7), cluster_scope(8)],
                node="joining",
                cluster_name="nestedlab",
            )
            assert admission.operation is not None
            response = await cluster_lifecycle._dispatch_join(
                session,
                proxmox,
                operation=admission.operation,
                authority=("nestedlab", "AA:BB", "10.0.0.2", secret),
                link0=None,
            )
            stored = await get_operation(session, admission.operation.id)
            assert stored is not None
            stored_evidence = json.dumps(stored.model_dump(mode="json"))
            stored_state = stored.state
            second = await admit_operation(
                session,
                endpoint_id=8,
                kind="cluster_create",
                actor="operator@example",
                scopes=[cluster_scope(8)],
                node="peer",
                cluster_name="otherlab",
            )
        assert isinstance(response, JSONResponse)
        assert stored_state == "recovery_required"
        assert second.operation is None
        evidence = response.body.decode() + stored_evidence
        assert secret not in evidence
        assert "fingerprint" not in evidence
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cluster_create_persists_intent_and_task_before_return(db_engine) -> None:
    engine, factory = _factory(db_engine)
    proxmox = _proxmox()
    proxmox.session.cluster.config.post = AsyncMock(return_value="UPID:pve:create")
    try:
        async with factory() as session:
            admission = await admit_operation(
                session,
                endpoint_id=7,
                kind="cluster_create",
                actor="operator@example",
                scopes=[cluster_scope(7)],
                node="pve",
                cluster_name="nestedlab",
            )
            assert admission.operation is not None
            operation_id = admission.operation.id
            response = await cluster_lifecycle._dispatch_cluster_create(
                session,
                proxmox,
                admission.operation,
                {"clustername": "nestedlab"},
            )
            stored = await get_operation(session, admission.operation.id)
            assert stored is not None
            stored_task = stored.task_upid
            blocked = await admit_operation(
                session,
                endpoint_id=7,
                kind="cluster_join",
                actor="operator@example",
                scopes=[cluster_scope(7)],
                node="pve",
                peer_endpoint_id=8,
                cluster_name="nestedlab",
            )
        assert isinstance(response, cluster_lifecycle.ClusterMutationResponse)
        assert response.operation_id == operation_id
        assert stored_task == "UPID:pve:create"
        assert blocked.operation is None
        assert blocked.blocking_operation_id == operation_id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_join_cancellation_durably_requires_recovery(
    db_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = _factory(db_engine)
    proxmox = _proxmox()
    proxmox.session.cluster.config.join.post = AsyncMock(side_effect=asyncio.CancelledError())
    monkeypatch.setattr(cluster_lifecycle, "get_async_sessionmaker", lambda: factory)
    try:
        async with factory() as session:
            admission = await admit_operation(
                session,
                endpoint_id=7,
                peer_endpoint_id=8,
                kind="cluster_join",
                actor="operator@example",
                scopes=[cluster_scope(7), cluster_scope(8)],
                node="joining",
                cluster_name="nestedlab",
            )
            assert admission.operation is not None
            with pytest.raises(asyncio.CancelledError):
                await cluster_lifecycle._dispatch_join(
                    session,
                    proxmox,
                    operation=admission.operation,
                    authority=("nestedlab", "AA:BB", "10.0.0.2", "secret"),
                    link0=None,
                )
        async with factory() as verification:
            stored = await get_operation(verification, admission.operation.id)
        assert stored is not None
        assert stored.state == "recovery_required"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_join_restart_reconciliation_refuses_partial_then_accepts_quorum(
    db_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine_one, factory_one = _factory(db_engine)
    engine_two, factory_two = _factory(db_engine)
    try:
        async with factory_one() as first:
            admission = await admit_operation(
                first,
                endpoint_id=7,
                peer_endpoint_id=8,
                kind="cluster_join",
                actor="operator@example",
                scopes=[cluster_scope(7), cluster_scope(8)],
                node="joining",
                cluster_name="nestedlab",
            )
        assert admission.operation is not None
        joining = _cluster_status(7, local_name="joining", members=["joining"])
        peer_partial = _cluster_status(8, local_name="peer", members=["peer"])
        monkeypatch.setattr(
            cluster_lifecycle,
            "_operation_snapshot",
            AsyncMock(side_effect=[joining, peer_partial]),
        )
        async with factory_two() as second:
            restarted = await get_operation(second, admission.operation.id)
            assert restarted is not None
            partial = await cluster_lifecycle._reconcile_join_operation(second, restarted)
        assert partial.state == "recovery_required"

        peer_complete = _cluster_status(
            8,
            local_name="peer",
            members=["peer", "joining"],
        )
        monkeypatch.setattr(
            cluster_lifecycle,
            "_operation_snapshot",
            AsyncMock(side_effect=[joining, peer_complete]),
        )
        async with factory_one() as first:
            recovered = await get_operation(first, admission.operation.id)
            assert recovered is not None
            succeeded = await cluster_lifecycle._reconcile_join_operation(first, recovered)
            leases = await first.get(NestedNodeOperationLeaseRecord, cluster_scope(7))
        assert succeeded.state == "succeeded"
        assert leases is None
    finally:
        await engine_one.dispose()
        await engine_two.dispose()


@pytest.mark.asyncio
async def test_cluster_operation_is_endpoint_bound_and_acknowledgement_releases_lease(
    db_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = _factory(db_engine)
    monkeypatch.setattr(
        cluster_lifecycle,
        "_cloud_provision_gate",
        AsyncMock(side_effect=lambda _session, endpoint_id: _endpoint(endpoint_id)),
    )
    try:
        async with factory() as session:
            admission = await admit_operation(
                session,
                endpoint_id=7,
                kind="cluster_create",
                actor="operator@example",
                scopes=[cluster_scope(7)],
                node="pve",
                cluster_name="nestedlab",
            )
            assert admission.operation is not None
            operation_id = admission.operation.id
            await update_operation(
                session,
                admission.operation,
                state="recovery_required",
                result_summary={"recovery_reason": "response_lost"},
            )
            hidden = await cluster_lifecycle.get_cluster_operation(
                operation_id,
                session,
                8,
                "administrator@example",
            )
            acknowledged = await cluster_lifecycle.acknowledge_cluster_operation(
                operation_id,
                cluster_lifecycle.ClusterOperationAcknowledgeRequest(
                    confirm_operation_id=operation_id
                ),
                session,
                7,
                "administrator@example",
            )
            lease = await session.get(NestedNodeOperationLeaseRecord, cluster_scope(7))
        assert isinstance(hidden, JSONResponse)
        assert hidden.status_code == 404
        assert isinstance(acknowledged, cluster_lifecycle.ClusterOperationStatus)
        assert acknowledged.state == "acknowledged"
        assert lease is None
    finally:
        await engine.dispose()


def test_nested_operation_tables_are_created_with_database_schema(db_engine) -> None:
    from sqlalchemy import inspect

    tables = set(inspect(db_engine).get_table_names())
    assert NestedNodeOperationRecord.__tablename__ in tables
    assert NestedNodeOperationLeaseRecord.__tablename__ in tables
