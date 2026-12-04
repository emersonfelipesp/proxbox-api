"""Typed Proxmox node network route tests."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from proxbox_api.routes.cloud import node_network


def _proxmox(
    rows: list[dict[str, object]],
    *,
    changes: str | None = None,
) -> SimpleNamespace:
    sdk = MagicMock()
    network = sdk.nodes.return_value.network
    attributes = {} if changes is None else {"changes": changes}
    network.get_envelope_bounded = AsyncMock(
        return_value=SimpleNamespace(data=rows, attributes=attributes)
    )
    network.put = AsyncMock(return_value="UPID:vpve:apply")
    network.delete = AsyncMock(return_value=None)
    network.return_value.put = AsyncMock(return_value=None)
    return SimpleNamespace(session=sdk, aclose=AsyncMock())


def _endpoint() -> SimpleNamespace:
    return SimpleNamespace(id=15, name="vpve")


def _bridge(**updates: object) -> dict[str, object]:
    row: dict[str, object] = {
        "iface": "vmbr1",
        "type": "bridge",
        "active": 1,
        "bridge_ports": "eno2",
        "bridge_vlan_aware": 0,
        "bridge_vids": "2-4094",
        "autostart": 1,
        "cidr": "10.0.30.58/24",
        "comments": "VM trunk bridge",
    }
    row.update(updates)
    return row


def _pending_diff(iface: str, *changed_lines: str) -> str:
    changes = "\n".join(f"+\t{line}" for line in changed_lines)
    return (
        "--- /etc/network/interfaces\n"
        "+++ /etc/network/interfaces.new\n"
        "@@ -10,2 +10,4 @@\n"
        f" iface {iface} inet manual\n"
        f"{changes}\n"
    )


@pytest.mark.asyncio
async def test_list_node_network_normalizes_interfaces_and_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    diff = _pending_diff("vmbr2", "comments new")
    proxmox = _proxmox(
        [
            _bridge(),
            {
                "iface": "vmbr2",
                "type": "bridge",
            },
        ],
        changes=diff,
    )
    monkeypatch.setattr(node_network, "_endpoint_for_read", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(
        node_network,
        "_open_proxmox_session",
        AsyncMock(return_value=proxmox),
    )

    response = await node_network.list_node_network("vpve", object(), 15)

    assert isinstance(response, node_network.NodeNetworkResponse)
    assert response.interfaces[0].iface == "vmbr1"
    assert response.interfaces[0].bridge_vlan_aware is False
    assert response.pending[0].model_dump() == {
        "iface": "vmbr2",
        "fields": ["comments"],
    }
    assert response.pending_diff == diff
    assert response.has_pending is True
    assert response.pending_diff_truncated is False
    proxmox.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_list_node_network_accepts_absent_changes_attribute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox([_bridge()])
    monkeypatch.setattr(node_network, "_endpoint_for_read", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(node_network, "_open_proxmox_session", AsyncMock(return_value=proxmox))

    response = await node_network.list_node_network("vpve", object(), 15)

    assert isinstance(response, node_network.NodeNetworkResponse)
    assert response.pending == []
    assert response.pending_diff is None
    assert response.has_pending is False


@pytest.mark.asyncio
async def test_list_node_network_bounds_pending_diff_without_losing_safety_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    diff = _pending_diff("vmbr2", f"comments {'x' * 70000}")
    proxmox = _proxmox(
        [_bridge(), {"iface": "vmbr2", "type": "bridge"}],
        changes=diff,
    )
    monkeypatch.setattr(node_network, "_endpoint_for_read", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(node_network, "_open_proxmox_session", AsyncMock(return_value=proxmox))

    response = await node_network.list_node_network("vpve", object(), 15)

    assert isinstance(response, node_network.NodeNetworkResponse)
    assert response.pending == [
        node_network.PendingNetworkChange(iface="vmbr2", fields=["comments"])
    ]
    assert response.pending_diff is not None
    assert len(response.pending_diff.encode("utf-8")) <= 64 * 1024
    assert response.pending_diff_truncated is True


@pytest.mark.asyncio
async def test_vlan_aware_noop_does_not_put(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox([_bridge(bridge_vlan_aware=1)])
    monkeypatch.setattr(
        node_network,
        "_cloud_provision_gate",
        AsyncMock(return_value=_endpoint()),
    )
    monkeypatch.setattr(
        node_network,
        "_open_proxmox_session",
        AsyncMock(return_value=proxmox),
    )
    request = node_network.NodeNetworkVlanAwareRequest(endpoint_id=15, vlan_aware=True)

    response = await node_network.set_node_bridge_vlan_aware(
        "vpve",
        "vmbr1",
        request,
        object(),
    )

    assert isinstance(response, node_network.NodeNetworkVlanAwareResponse)
    assert response.changed is False
    assert response.applied is False
    proxmox.session.nodes.return_value.network.return_value.put.assert_not_awaited()
    proxmox.session.nodes.return_value.network.put.assert_not_awaited()


@pytest.mark.asyncio
async def test_vlan_aware_change_applies_and_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox([_bridge()])
    monkeypatch.setattr(
        node_network,
        "_cloud_provision_gate",
        AsyncMock(return_value=_endpoint()),
    )
    monkeypatch.setattr(
        node_network,
        "_open_proxmox_session",
        AsyncMock(return_value=proxmox),
    )
    monkeypatch.setattr(
        node_network,
        "get_node_task_status",
        AsyncMock(return_value=SimpleNamespace(status="stopped", exitstatus="OK")),
    )
    request = node_network.NodeNetworkVlanAwareRequest(
        endpoint_id=15,
        vlan_aware=True,
        bridge_vids="3000-3499",
        wait=True,
        timeout_seconds=30,
    )

    response = await node_network.set_node_bridge_vlan_aware(
        "vpve",
        "vmbr1",
        request,
        object(),
    )

    assert isinstance(response, node_network.NodeNetworkVlanAwareResponse)
    assert response.changed is True
    assert response.applied is True
    assert response.upid == "UPID:vpve:apply"
    assert response.task_status == "stopped"
    assert response.after.bridge_vlan_aware is True
    assert response.after.bridge_vids == "3000-3499"
    proxmox.session.nodes.return_value.network.return_value.put.assert_awaited_once_with(
        type="bridge",
        bridge_vlan_aware=True,
        bridge_vids="3000-3499",
    )
    proxmox.session.nodes.return_value.network.put.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_vlan_aware_refuses_non_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    proxmox = _proxmox([{"iface": "eno2", "type": "eth"}])
    monkeypatch.setattr(
        node_network,
        "_cloud_provision_gate",
        AsyncMock(return_value=_endpoint()),
    )
    monkeypatch.setattr(
        node_network,
        "_open_proxmox_session",
        AsyncMock(return_value=proxmox),
    )
    request = node_network.NodeNetworkVlanAwareRequest(endpoint_id=15, vlan_aware=True)

    response = await node_network.set_node_bridge_vlan_aware(
        "vpve",
        "eno2",
        request,
        object(),
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    proxmox.session.nodes.return_value.network.return_value.put.assert_not_awaited()


@pytest.mark.asyncio
async def test_vlan_aware_refuses_other_pending_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox(
        [
            _bridge(),
            {
                "iface": "vmbr2",
                "type": "bridge",
            },
        ],
        changes=_pending_diff("vmbr2", "comments new"),
    )
    monkeypatch.setattr(
        node_network,
        "_cloud_provision_gate",
        AsyncMock(return_value=_endpoint()),
    )
    monkeypatch.setattr(
        node_network,
        "_open_proxmox_session",
        AsyncMock(return_value=proxmox),
    )
    request = node_network.NodeNetworkVlanAwareRequest(endpoint_id=15, vlan_aware=True)

    response = await node_network.set_node_bridge_vlan_aware(
        "vpve",
        "vmbr1",
        request,
        object(),
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert b'"pending_ifaces":["vmbr2"]' in response.body


@pytest.mark.asyncio
async def test_vlan_aware_refuses_unrelated_pending_change_on_target_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox(
        [_bridge()],
        changes=_pending_diff("vmbr1", "comments new"),
    )
    monkeypatch.setattr(
        node_network,
        "_cloud_provision_gate",
        AsyncMock(return_value=_endpoint()),
    )
    monkeypatch.setattr(
        node_network,
        "_open_proxmox_session",
        AsyncMock(return_value=proxmox),
    )
    request = node_network.NodeNetworkVlanAwareRequest(endpoint_id=15, vlan_aware=True)

    response = await node_network.set_node_bridge_vlan_aware(
        "vpve",
        "vmbr1",
        request,
        object(),
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert b'"pending_ifaces":["vmbr1"]' in response.body
    proxmox.session.nodes.return_value.network.return_value.put.assert_not_awaited()


@pytest.mark.asyncio
async def test_vlan_aware_refuses_context_free_change_in_later_diff_hunk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    diff = (
        _pending_diff("vmbr1", "bridge-vlan-aware yes")
        + "@@ -80,1 +80,2 @@\n"
        + "+\tbridge-vlan-aware yes\n"
    )
    proxmox = _proxmox([_bridge()], changes=diff)
    monkeypatch.setattr(node_network, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(node_network, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    request = node_network.NodeNetworkVlanAwareRequest(endpoint_id=15, vlan_aware=True)

    response = await node_network.set_node_bridge_vlan_aware(
        "vpve",
        "vmbr1",
        request,
        object(),
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert b'"pending_ifaces":["*"]' in response.body
    proxmox.session.nodes.return_value.network.return_value.put.assert_not_awaited()
    proxmox.session.nodes.return_value.network.put.assert_not_awaited()


@pytest.mark.asyncio
async def test_vlan_aware_allows_reviewed_other_pending_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxmox = _proxmox(
        [
            _bridge(),
            {"iface": "vmbr2", "type": "bridge"},
        ],
        changes=_pending_diff("vmbr2", "comments new"),
    )
    monkeypatch.setattr(
        node_network,
        "_cloud_provision_gate",
        AsyncMock(return_value=_endpoint()),
    )
    monkeypatch.setattr(
        node_network,
        "_open_proxmox_session",
        AsyncMock(return_value=proxmox),
    )
    request = node_network.NodeNetworkVlanAwareRequest(
        endpoint_id=15,
        vlan_aware=True,
        allow_other_pending=True,
    )

    response = await node_network.set_node_bridge_vlan_aware(
        "vpve",
        "vmbr1",
        request,
        object(),
    )

    assert isinstance(response, node_network.NodeNetworkVlanAwareResponse)
    assert response.changed is True
    assert response.applied is True
    proxmox.session.nodes.return_value.network.put.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_vlan_aware_applies_existing_target_stage_without_second_put(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    diff = _pending_diff("vmbr1", "bridge-vlan-aware yes", "bridge-vids 2-4094")
    proxmox = _proxmox([_bridge(bridge_vlan_aware=1)], changes=diff)
    monkeypatch.setattr(node_network, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(node_network, "_open_proxmox_session", AsyncMock(return_value=proxmox))
    request = node_network.NodeNetworkVlanAwareRequest(endpoint_id=15, vlan_aware=True)

    response = await node_network.set_node_bridge_vlan_aware(
        "vpve",
        "vmbr1",
        request,
        object(),
    )

    assert isinstance(response, node_network.NodeNetworkVlanAwareResponse)
    assert response.changed is False
    assert response.applied is True
    assert response.staged_only_applied is True
    proxmox.session.nodes.return_value.network.return_value.put.assert_not_awaited()
    proxmox.session.nodes.return_value.network.put.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_revert_pending_returns_discarded_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    diff = _pending_diff("vmbr1", "bridge-vlan-aware yes")
    proxmox = _proxmox([_bridge(bridge_vlan_aware=1)], changes=diff)
    monkeypatch.setattr(node_network, "_cloud_provision_gate", AsyncMock(return_value=_endpoint()))
    monkeypatch.setattr(node_network, "_open_proxmox_session", AsyncMock(return_value=proxmox))

    response = await node_network.revert_pending_node_network("vpve", object(), 15)

    assert isinstance(response, node_network.NodeNetworkPendingRevertResponse)
    assert response.discarded_diff == diff
    assert response.had_pending is True
    assert response.pending_diff_truncated is False
    proxmox.session.nodes.return_value.network.delete.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_revert_pending_gate_refusal_stops_before_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refusal = JSONResponse(status_code=403, content={"reason": "endpoint_writes_disabled"})
    open_session = AsyncMock()
    monkeypatch.setattr(node_network, "_cloud_provision_gate", AsyncMock(return_value=refusal))
    monkeypatch.setattr(node_network, "_open_proxmox_session", open_session)

    response = await node_network.revert_pending_node_network("vpve", object(), 15)

    assert response is refusal
    open_session.assert_not_awaited()


class _UpstreamError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("upstream_status", "expected_status", "detail"),
    [(400, 400, "invalid bridge option"), (403, 403, "permission check failed")],
)
async def test_vlan_aware_surfaces_bounded_proxmox_detail(
    monkeypatch: pytest.MonkeyPatch,
    upstream_status: int,
    expected_status: int,
    detail: str,
) -> None:
    proxmox = _proxmox([_bridge()])
    proxmox.session.nodes.return_value.network.return_value.put = AsyncMock(
        side_effect=_UpstreamError(upstream_status, detail)
    )
    monkeypatch.setattr(
        node_network,
        "_cloud_provision_gate",
        AsyncMock(return_value=_endpoint()),
    )
    monkeypatch.setattr(
        node_network,
        "_open_proxmox_session",
        AsyncMock(return_value=proxmox),
    )
    request = node_network.NodeNetworkVlanAwareRequest(endpoint_id=15, vlan_aware=True)

    response = await node_network.set_node_bridge_vlan_aware(
        "vpve",
        "vmbr1",
        request,
        object(),
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == expected_status
    assert detail.encode() in response.body
    if upstream_status == 403:
        assert b"Sys.Modify" in response.body
        assert b"/nodes/vpve" in response.body


@pytest.mark.asyncio
async def test_vlan_aware_gate_refusal_stops_before_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refusal = JSONResponse(status_code=403, content={"reason": "endpoint_writes_disabled"})
    open_session = AsyncMock()
    monkeypatch.setattr(
        node_network,
        "_cloud_provision_gate",
        AsyncMock(return_value=refusal),
    )
    monkeypatch.setattr(node_network, "_open_proxmox_session", open_session)
    request = node_network.NodeNetworkVlanAwareRequest(endpoint_id=15, vlan_aware=True)

    response = await node_network.set_node_bridge_vlan_aware(
        "vpve",
        "vmbr1",
        request,
        object(),
    )

    assert response is refusal
    open_session.assert_not_awaited()


@pytest.mark.parametrize("value", ["1", "4095", "20-10", "2,3", "abc"])
def test_bridge_vids_rejects_invalid_values(value: str) -> None:
    with pytest.raises(ValidationError):
        node_network.NodeNetworkVlanAwareRequest(
            endpoint_id=15,
            vlan_aware=True,
            bridge_vids=value,
        )
