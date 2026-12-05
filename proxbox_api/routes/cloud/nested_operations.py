"""Durable admission and state transitions for nested-node operations."""

from __future__ import annotations

import json
import time
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from proxbox_api.database import NestedNodeOperationLeaseRecord, NestedNodeOperationRecord

ACTIVE_OPERATION_STATES = frozenset({"running", "recovery_required"})
TERMINAL_OPERATION_STATES = frozenset({"succeeded", "failed", "acknowledged"})
_MAX_RESULT_SUMMARY_BYTES = 32_768


@dataclass(frozen=True, slots=True)
class OperationAdmission:
    """Either a new operation or the durable owner that blocked admission."""

    operation: NestedNodeOperationRecord | None
    blocking_operation_id: str | None = None


def guest_scope(endpoint_id: int, vmid: int) -> str:
    """Return the database uniqueness key for one endpoint-bound guest."""

    return f"guest:{endpoint_id}:{vmid}"


def cluster_scope(endpoint_id: int) -> str:
    """Return the database uniqueness key for one cluster endpoint."""

    return f"cluster:{endpoint_id}"


async def _blocking_operation_id(session: AsyncSession, scopes: Iterable[str]) -> str | None:
    scope_set = tuple(scopes)
    if not scope_set:
        return None
    result = await session.exec(
        select(NestedNodeOperationLeaseRecord).where(
            NestedNodeOperationLeaseRecord.scope_key.in_(scope_set)
        )
    )
    lease = result.first()
    return lease.operation_id if lease is not None else None


async def admit_operation(
    session: AsyncSession,
    *,
    endpoint_id: int,
    kind: str,
    actor: str,
    scopes: Iterable[str],
    vmid: int | None = None,
    node: str | None = None,
    peer_endpoint_id: int | None = None,
    cluster_name: str | None = None,
) -> OperationAdmission:
    """Atomically persist intent and acquire every required uniqueness scope."""

    operation_id = str(uuid4())
    scope_keys = tuple(dict.fromkeys(scopes))
    operation = NestedNodeOperationRecord(
        id=operation_id,
        endpoint_id=endpoint_id,
        peer_endpoint_id=peer_endpoint_id,
        vmid=vmid,
        node=node,
        kind=kind,
        actor=actor[:255],
        cluster_name=cluster_name,
    )
    session.add(operation)
    for scope_key in scope_keys:
        session.add(
            NestedNodeOperationLeaseRecord(
                scope_key=scope_key,
                operation_id=operation_id,
            )
        )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return OperationAdmission(
            operation=None,
            blocking_operation_id=await _blocking_operation_id(session, scope_keys),
        )
    await session.refresh(operation)
    return OperationAdmission(operation=operation)


async def get_operation(
    session: AsyncSession,
    operation_id: str,
) -> NestedNodeOperationRecord | None:
    """Load one durable nested-node operation."""

    return await session.get(NestedNodeOperationRecord, operation_id)


async def get_endpoint_operation(
    session: AsyncSession,
    operation_id: str,
    endpoint_id: int,
) -> NestedNodeOperationRecord | None:
    """Load one operation while hiding records owned by another endpoint."""

    operation = await get_operation(session, operation_id)
    if operation is None or operation.endpoint_id != endpoint_id:
        return None
    return operation


async def update_operation(
    session: AsyncSession,
    operation: NestedNodeOperationRecord,
    *,
    state: str | None = None,
    guest_pid: int | None = None,
    clear_guest_pid: bool = False,
    task_upid: str | None = None,
    exit_code: int | None = None,
    output_tail: str | None = None,
    reboot_required: bool | None = None,
    result_summary: dict[str, object] | None = None,
    release: bool = False,
) -> NestedNodeOperationRecord:
    """Persist bounded state and optionally release all active ownership."""

    if result_summary is not None:
        _validate_result_summary(result_summary)
    updates = (
        ("state", state),
        ("guest_pid", guest_pid),
        ("task_upid", task_upid[:512] if task_upid is not None else None),
        ("exit_code", exit_code),
        ("output_tail", output_tail[-16384:] if output_tail is not None else None),
        ("reboot_required", reboot_required),
        ("result_summary", result_summary),
    )
    for field_name, value in updates:
        if value is not None:
            setattr(operation, field_name, value)
    if clear_guest_pid:
        operation.guest_pid = None
    operation.updated_at = time.time()
    if state in TERMINAL_OPERATION_STATES:
        operation.finished_at = operation.updated_at
    session.add(operation)
    if release:
        result = await session.exec(
            select(NestedNodeOperationLeaseRecord).where(
                NestedNodeOperationLeaseRecord.operation_id == operation.id
            )
        )
        for lease in result.all():
            await session.delete(lease)
    await session.commit()
    await session.refresh(operation)
    return operation


def _validate_result_summary(result_summary: dict[str, object]) -> None:
    encoded_summary = json.dumps(
        result_summary,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    if len(encoded_summary) > _MAX_RESULT_SUMMARY_BYTES:
        raise ValueError("nested_operation_result_summary_too_large")


async def mark_recovery_required(
    session: AsyncSession,
    operation_id: str,
    *,
    result_summary: dict[str, object] | None = None,
) -> NestedNodeOperationRecord | None:
    """Retain ownership and durably mark an uncertain operation."""

    operation = await get_operation(session, operation_id)
    if operation is None:
        return None
    return await update_operation(
        session,
        operation,
        state="recovery_required",
        result_summary=result_summary,
    )


__all__ = [
    "ACTIVE_OPERATION_STATES",
    "OperationAdmission",
    "admit_operation",
    "cluster_scope",
    "get_endpoint_operation",
    "get_operation",
    "guest_scope",
    "mark_recovery_required",
    "update_operation",
]
