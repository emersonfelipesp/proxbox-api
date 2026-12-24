"""Regression cases for guest-reported floating addresses and global IP ownership."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from proxbox_api import netbox_rest
from proxbox_api.routes.virtualization.virtual_machines import sync_vm
from proxbox_api.services.sync import ip_ownership, network, vm_network
from proxbox_api.services.sync.individual import ip_sync

pytestmark = pytest.mark.asyncio

HOST = "192.0.2.1"
VIP = {
    "id": 21,
    "address": f"{HOST}/32",
    "assigned_object_type": "ipam.fhrpgroup",
    "assigned_object_id": 7,
}


@pytest.mark.parametrize(
    "record",
    [
        VIP,
        {"role": {"value": "vip"}},
        {"role": "vrrp"},
        {"role": "glbp"},
        {"role": "carp"},
        {"role": "hsrp"},
        SimpleNamespace(role="anycast"),
        {
            "role": "vip",
            "assigned_object_type": "virtualization.vminterface",
            "assigned_object_id": 11,
        },
    ],
)
async def test_shared_ip_wins_over_adoption_and_reuse(monkeypatch, record):
    lookup = AsyncMock(return_value=[{"id": 20, "address": f"{HOST}/24"}, record])
    write = AsyncMock(return_value={"id": 20})
    monkeypatch.setattr(ip_ownership, "rest_list_async", lookup)
    monkeypatch.setattr(ip_ownership, "rest_reconcile_async", write)
    result = await ip_ownership._reconcile_interface_ip(
        None,
        ip_addr=f"{HOST}/24",
        interface_id=11,
        interface_name="ens18",
        tag_refs=[],
        now=datetime.now(timezone.utc),
        dns_name=None,
    )
    write.assert_not_awaited()
    assert result == "shared"
    assert lookup.await_args.kwargs["query"]["address"] == HOST


async def test_no_interface_does_not_bypass_ownership(monkeypatch):
    monkeypatch.setattr(
        ip_sync, "BaseIndividualSyncService", Mock(return_value=SimpleNamespace(tag_refs=[]))
    )
    monkeypatch.setattr(ip_sync, "_resolve_dns_name", AsyncMock(return_value=None))
    monkeypatch.setattr(ip_sync, "ensure_vm_record", AsyncMock(return_value=({"id": 33}, None)))
    monkeypatch.setattr(ip_sync, "rest_list_async", AsyncMock(return_value=[VIP]))
    write = AsyncMock(return_value=VIP)
    monkeypatch.setattr(ip_sync, "rest_reconcile_async", write)
    result = await ip_sync.sync_ip_individual(
        None,
        SimpleNamespace(name="cluster"),
        None,
        "node1",
        "lxc",
        1,
        f"{HOST}/24",
        auto_create_interface=False,
    )
    write.assert_not_awaited()
    assert result["action"] == "skipped"


@pytest.mark.parametrize(
    ("second_lookup", "action"),
    [([VIP], "skipped"), (TimeoutError("NetBox unavailable"), "error")],
    ids=["became-shared", "lookup-failed"],
)
async def test_individual_sync_rechecks_ownership_before_write(monkeypatch, second_lookup, action):
    monkeypatch.setattr(
        ip_sync, "BaseIndividualSyncService", Mock(return_value=SimpleNamespace(tag_refs=[]))
    )
    monkeypatch.setattr(ip_sync, "_resolve_dns_name", AsyncMock(return_value=None))
    monkeypatch.setattr(ip_sync, "ensure_vm_record", AsyncMock(return_value=({"id": 33}, None)))
    monkeypatch.setattr(ip_sync, "_resolve_interface_id", AsyncMock(return_value=11))
    lookup = AsyncMock(side_effect=[[{"id": 21, "address": f"{HOST}/32"}], second_lookup])
    write = AsyncMock()
    for module in (ip_sync, ip_ownership):
        monkeypatch.setattr(module, "rest_list_async", lookup)
        monkeypatch.setattr(module, "rest_reconcile_async", write)
    fetch = AsyncMock()
    monkeypatch.setattr(ip_sync, "rest_first_async", fetch)

    result = await ip_sync.sync_ip_individual(
        None, SimpleNamespace(name="cluster"), None, "node1", "lxc", 1, f"{HOST}/24"
    )

    assert lookup.await_count == 2
    write.assert_not_awaited()
    fetch.assert_not_awaited()
    assert result["action"] == action
    assert (result["error"] is None) == (action == "skipped")
    assert result["netbox_object"] is None


async def test_cleanup_only_deletes_stale_ordinary_global_ips(monkeypatch):
    records = [
        VIP,
        {"id": 22, "address": "192.0.2.2/24", "role": {"value": "anycast"}},
        {"id": 23, "address": "192.0.2.3/24", "vrf": {"id": 9}},
        {"id": 24, "address": "192.0.2.4/24"},
    ]
    monkeypatch.setattr(network, "rest_list_async", AsyncMock(return_value=records))
    delete = AsyncMock(return_value=1)
    monkeypatch.setattr(network, "rest_bulk_delete_async", delete)
    await network.cleanup_stale_ips_for_interface(None, 11, {"192.0.2.5/24"})
    delete.assert_awaited_once_with(None, "/api/ipam/ip-addresses/", [24])


@pytest.mark.parametrize("with_other_vm", [False, True], ids=["alone", "mixed"])
async def test_bulk_vip_only_cleanup_is_independent_of_other_vms(monkeypatch, with_other_vm):
    reported = [(f"{HOST}/24", 11)]
    if with_other_vm:
        reported.append(("192.0.2.99/24", 12))
    context = SimpleNamespace(
        nb=None,
        all_ip_info=dict.fromkeys(reported),
        all_ip_payloads=[
            {"address": address, "assigned_object_id": iface} for address, iface in reported
        ],
        vms_with_first_ips=[],
        overwrite_flags=None,
        use_websocket=False,
    )
    monkeypatch.setattr(netbox_rest, "rest_list_async", AsyncMock(return_value=[VIP]))
    ordinary = {"address": "192.0.2.99/24", "assigned_object_id": 12}
    write = AsyncMock(return_value=[{"id": 23, **ordinary}])
    monkeypatch.setattr(network, "bulk_reconcile_vm_interface_ips", write)
    cleanup = AsyncMock()
    monkeypatch.setattr(network, "cleanup_stale_ips_for_interface", cleanup)

    await sync_vm._exclude_shared_vm_ips(context)
    results, error = await sync_vm._bulk_reconcile_vm_ips(context)

    assert error is None
    cleanup.assert_any_await(None, 11, {f"{HOST}/24"})
    if with_other_vm:
        write.assert_awaited_once_with(None, [ordinary], overwrite_flags=None)
        assert results == [{"ip_id": 23, "address": ordinary["address"]}]
    else:
        write.assert_not_awaited()
        assert results == []


async def test_vip_only_interface_cleans_up_stale_ordinary_ip(monkeypatch):
    monkeypatch.setattr(ip_ownership, "rest_list_async", AsyncMock(return_value=[VIP]))
    stale = {"id": 22, "address": "192.0.2.2/24"}
    monkeypatch.setattr(network, "rest_list_async", AsyncMock(return_value=[VIP, stale]))
    delete = AsyncMock(return_value=1)
    monkeypatch.setattr(network, "rest_bulk_delete_async", delete)
    guest = {"ip_addresses": [{"ip_address": HOST, "prefix": 24, "ip_address_type": "ipv4"}]}

    result = await network._resolve_vm_interface_ips(
        None,
        {},
        guest,
        [],
        interface_id=11,
        interface_name="ens18",
        now=datetime.now(timezone.utc),
        create_ip=True,
    )

    assert result == []
    delete.assert_awaited_once_with(None, "/api/ipam/ip-addresses/", [22])


async def test_incomplete_ownership_lookup_cannot_trigger_cleanup(monkeypatch):
    monkeypatch.setattr(
        ip_ownership, "rest_list_async", AsyncMock(side_effect=[[], TimeoutError()])
    )
    write = AsyncMock(return_value={"id": 21})
    monkeypatch.setattr(ip_ownership, "rest_reconcile_async", write)
    cleanup = AsyncMock()
    monkeypatch.setattr(network, "cleanup_stale_ips_for_interface", cleanup)
    guest = {
        "ip_addresses": [
            {"ip_address": host, "prefix": 24, "ip_address_type": "ipv4"}
            for host in (HOST, "192.0.2.2")
        ]
    }
    result = await network._resolve_vm_interface_ips(
        None,
        {},
        guest,
        [],
        interface_id=11,
        interface_name="ens18",
        now=datetime.now(timezone.utc),
        create_ip=True,
    )
    assert result == [(21, f"{HOST}/24")]
    write.assert_awaited_once()
    cleanup.assert_not_awaited()


async def test_primary_cannot_adopt_unassigned_vip(monkeypatch):
    monkeypatch.setattr(
        vm_network, "rest_first_async", AsyncMock(return_value={"id": 21, "role": "vip"})
    )
    interfaces = AsyncMock(return_value=[])
    monkeypatch.setattr(vm_network, "rest_list_async", interfaces)
    assert await vm_network.ensure_ip_assigned_to_vm(None, 21, 33) == (False, "shared_ip")
    interfaces.assert_not_awaited()


async def test_bulk_filters_before_picking_primary_per_vm_and_family(monkeypatch):
    records = [
        VIP,
        {"address": "2001:db8::1/128", "role": "anycast"},
        {"address": "192.0.2.2/32", "role": "vip", "vrf": {"id": 9}},
    ]
    lookup = AsyncMock(return_value=records)
    monkeypatch.setattr(netbox_rest, "rest_list_async", lookup)
    addresses = [f"{HOST}/24", "192.0.2.2/24", "192.0.2.3/24", "2001:0db8::1/64", "2001:db8::2/64"]
    context = SimpleNamespace(
        nb=None,
        tag_refs=[],
        now=datetime.now(timezone.utc),
        ignore_ipv6_link_local_addresses=True,
        all_ip_payloads=[],
        all_ip_info={},
        vms_with_first_ips=[],
        primary_ip_preference="ipv4",
        set_primary_ip=AsyncMock(),
    )
    for vm_id in (1, 2):
        source = SimpleNamespace(
            netbox_vm={"id": vm_id},
            vm_name=f"vm{vm_id}",
            vm_dns_name=None,
            guest_agent_interfaces=[],
        )
        sync_vm._append_vm_ip_payloads(
            context,
            source,
            resolved_name="ens18",
            interface_id=vm_id + 10,
            interface_mac=None,
            all_ips_for_iface=addresses,
            ip_payloads=context.all_ip_payloads,
            first_ips=context.vms_with_first_ips,
            ip_info=context.all_ip_info,
        )
    await sync_vm._exclude_shared_vm_ips(context)
    assert [p["address"] for p in context.all_ip_payloads] == [addresses[i] for i in (1, 2, 4)] * 2
    first = AsyncMock(side_effect=[{"id": i} for i in range(4, 8)])
    monkeypatch.setattr(netbox_rest, "rest_first_async", first)
    await sync_vm._assign_vm_primary_ips(context)
    assert [call.kwargs["query"] for call in first.await_args_list] == [
        {"address": address, "vminterface_id": iface, "vrf_id": "null", "limit": 1}
        for iface in (11, 12)
        for address in (addresses[1], addresses[4])
    ]
    assert [
        call.kwargs["virtual_machine"]["id"] for call in context.set_primary_ip.await_args_list
    ] == [1, 1, 2, 2]
    assert lookup.await_args.kwargs["query"] == {
        "address": ["192.0.2.1", "192.0.2.2", "192.0.2.3", "2001:db8::1", "2001:db8::2"],
        "vrf_id": "null",
    }


async def test_node_skips_fhrp_without_a_write_failure(monkeypatch):
    monkeypatch.setattr(ip_ownership, "rest_list_async", AsyncMock(return_value=[VIP]))
    failures = []
    addresses = await network._sync_node_interface_addresses(
        None,
        {"name": "node1"},
        failures,
        {"cidr": f"{HOST}/24"},
        "vmbr0",
        11,
        [],
        datetime.now(timezone.utc),
        None,
    )
    assert addresses == []
    assert failures == []


async def test_failed_second_batch_does_not_write_or_set_primary(monkeypatch):
    hosts = [{"address": f"192.0.2.{i}/24"} for i in range(1, 66)]
    lookup = AsyncMock(side_effect=[[], TimeoutError("NetBox unavailable")])
    monkeypatch.setattr(netbox_rest, "rest_list_async", lookup)

    async def collect(context):
        context.all_ip_payloads = hosts
        context.vms_with_first_ips = [
            {"netbox_vm": {"id": 1}, "interface_id": 11, "address": hosts[0]["address"]}
        ]

    monkeypatch.setattr(
        sync_vm, "_load_netbox_virtual_machine_snapshot", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(sync_vm, "hydrate_vm_identities_from_sidecars", AsyncMock(return_value=[]))
    monkeypatch.setattr(sync_vm, "_collect_vm_ip_payloads", collect)
    bulk = AsyncMock()
    primary = AsyncMock()
    monkeypatch.setattr(sync_vm, "_bulk_reconcile_vm_ips", bulk)
    monkeypatch.setattr(sync_vm, "_assign_vm_primary_ips", primary)
    monkeypatch.setattr(sync_vm, "resolve_vm_sync_concurrency", lambda: 1)
    websocket = AsyncMock()
    with pytest.raises(TimeoutError, match="NetBox unavailable"):
        await sync_vm.create_only_vm_ip_addresses(
            None, [], [], [], None, websocket=websocket, use_websocket=True
        )
    bulk.assert_not_awaited()
    primary.assert_not_awaited()
    websocket.send_json.assert_awaited_once_with({"object": "vm_ip", "end": True})
    assert [len(call.kwargs["query"]["address"]) for call in lookup.await_args_list] == [64, 1]


async def test_bulk_create_fallback_keeps_interface_and_vrf_scope(monkeypatch):
    monkeypatch.setattr(netbox_rest, "rest_list_paginated_async", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        netbox_rest, "rest_bulk_create_async", AsyncMock(side_effect=RuntimeError("retry singly"))
    )
    single = AsyncMock(return_value=SimpleNamespace(record={"id": 21}, status="created"))
    monkeypatch.setattr(netbox_rest, "rest_reconcile_async_with_status", single)
    payload = network.build_vm_interface_ip_payload(
        f"{HOST}/24", 11, [], datetime.now(timezone.utc)
    )
    await network.bulk_reconcile_vm_interface_ips(None, [payload])
    kwargs = single.await_args.kwargs
    assert kwargs["strict_lookup"] is True
    assert kwargs["lookup_query_field_map"] == {"assigned_object_id": "vminterface_id"}
    assert kwargs["lookup"] == {
        "assigned_object_type": "virtualization.vminterface",
        "assigned_object_id": 11,
        "address": f"{HOST}/24",
        "vrf_id": "null",
    }
