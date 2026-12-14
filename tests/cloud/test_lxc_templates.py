"""Regression tests for LXC CT-template listing gate behavior.

The template-listing route is read-only and must NOT be blocked by the
``ProxmoxEndpoint.allow_writes`` write gate — that flag only guards mutating
verbs. This mirrors the sibling QEMU ``GET /cloud/vm/templates`` route, which
resolves the endpoint read-only via ``_endpoint_for_read`` and works fine on a
``allow_writes=False`` endpoint. Provisioning (``POST /cloud/lxc/provision``)
is a real write and must keep the write gate.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from proxbox_api.database import ProxmoxEndpoint
from proxbox_api.routes.cloud import lxc
from proxbox_api.services.cloud_network import AllocatedIPAddress, CloudNetworkConfig


class _FakeSession:
    """Minimal stand-in for the DB session used by the gate resolvers."""

    def __init__(self, endpoint: ProxmoxEndpoint | None) -> None:
        self._endpoint = endpoint

    def get(self, _model: object, _pk: object) -> ProxmoxEndpoint | None:
        return self._endpoint


class _FakeNodes:
    @staticmethod
    def get(*_args: object, **_kwargs: object) -> list[object]:
        return []


class _FakeProxmoxInner:
    nodes = _FakeNodes()


class _FakeProxmox:
    session = _FakeProxmoxInner()

    async def aclose(self) -> None:
        return None


async def test_list_lxc_templates_read_only_ignores_allow_writes(monkeypatch) -> None:
    """A write-disabled but enabled endpoint returns templates, never a 403.

    This is the exact production bug: endpoint had ``allow_writes=False`` and
    the read-only listing 403'd because it used the write gate. On pre-fix code
    this returns a ``JSONResponse`` with status 403 instead of a list.
    """
    endpoint = ProxmoxEndpoint(
        id=16,
        name="pve-10-0-30-71",
        ip_address="10.0.30.71",
        username="root@pam",
        enabled=True,
        allow_writes=False,
    )

    async def _fake_open(passed_endpoint: ProxmoxEndpoint) -> _FakeProxmox:
        assert passed_endpoint is endpoint
        return _FakeProxmox()

    async def _fake_resolve(value: object) -> object:
        return value

    monkeypatch.setattr(lxc, "_open_proxmox_session", _fake_open)
    monkeypatch.setattr(lxc, "resolve_async", _fake_resolve)

    result = await lxc.list_lxc_templates(session=_FakeSession(endpoint), endpoint_id=16)

    assert result == []
    assert not isinstance(result, JSONResponse)


async def test_provision_lxc_still_enforces_write_gate() -> None:
    """The provisioning verb (a real write) must keep the ``allow_writes`` gate."""
    endpoint = ProxmoxEndpoint(
        id=16,
        name="pve-10-0-30-71",
        ip_address="10.0.30.71",
        username="root@pam",
        enabled=True,
        allow_writes=False,
    )
    req = lxc.CloudLXCProvisionRequest(
        endpoint_id=16,
        hostname="ct-test",
        ostemplate="local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst",
        target_node="pve01",
    )

    result = await lxc.provision_lxc(req=req, session=_FakeSession(endpoint), actor=None)

    assert isinstance(result, JSONResponse)
    assert result.status_code == 403


def test_build_lxc_create_params_adds_cloud_network_net0() -> None:
    req = lxc.CloudLXCProvisionRequest(
        endpoint_id=16,
        hostname="ct-test",
        ostemplate="local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst",
        target_node="pve01",
        enforce_cloud_network=True,
    )

    params = lxc._build_lxc_create_params(
        req,
        1001,
        cloud_network=CloudNetworkConfig(
            lock_enabled=True,
            prefix_id=123,
            bridge="vmbr1",
            vlan_tag=2050,
            gateway="168.0.98.1",
        ),
        allocated_ip=AllocatedIPAddress(id=77, address="168.0.98.10", cidr="168.0.98.10/24"),
    )

    assert params["net0"] == "name=eth0,bridge=vmbr1,tag=2050,ip=168.0.98.10/24,gw=168.0.98.1"


def _provision_request(**overrides: object) -> lxc.CloudLXCProvisionRequest:
    values: dict[str, object] = {
        "endpoint_id": 16,
        "hostname": "ct-test",
        "ostemplate": "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst",
        "target_node": "pve01",
    }
    values.update(overrides)
    return lxc.CloudLXCProvisionRequest.model_validate(values)


def test_build_lxc_create_params_adds_explicit_static_network_and_options() -> None:
    ssh_keys = [
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest first@example",
        "sk-ssh-ed25519@openssh.com AAAAGnNrLXNzaC1lZDI1NTE5 second@example",
    ]
    req = _provision_request(
        network={
            "bridge": "vmbr0.25",
            "vlan_tag": 25,
            "ip": "192.0.2.10/24",
            "gw": "192.0.2.1",
            "firewall": True,
        },
        nameserver=["1.1.1.1", "2001:4860:4860::8888"],
        searchdomain="example.test",
        ssh_public_keys=ssh_keys,
        unprivileged=True,
        onboot=False,
        env={"OCI_IMAGE": "docker.io/example/app:latest", "APP_MODE": "production"},
    )

    params = lxc._build_lxc_create_params(req, 1001)

    assert params["net0"] == (
        "name=eth0,bridge=vmbr0.25,tag=25,ip=192.0.2.10/24,gw=192.0.2.1,firewall=1"
    )
    assert params["nameserver"] == "1.1.1.1 2001:4860:4860::8888"
    assert params["searchdomain"] == "example.test"
    assert params["ssh-public-keys"] == "\n".join(ssh_keys)
    assert params["unprivileged"] == 1
    assert params["features"] == "nesting=1"
    assert params["onboot"] == 0
    assert params["env"] == ("OCI_IMAGE=docker.io/example/app:latest\0APP_MODE=production")


def test_build_lxc_create_params_adds_dhcp_network_without_optional_segments() -> None:
    req = _provision_request(network={"bridge": "vmbr0", "ip": "dhcp"})

    params = lxc._build_lxc_create_params(req, 1001)

    assert params["net0"] == "name=eth0,bridge=vmbr0,ip=dhcp"


def test_build_lxc_create_params_preserves_existing_default_payload() -> None:
    req = _provision_request()

    assert lxc._build_lxc_create_params(req, 1001) == {
        "vmid": 1001,
        "hostname": "ct-test",
        "ostemplate": "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst",
        "rootfs": "local-lvm:8",
    }


@pytest.mark.parametrize(
    ("nesting", "unprivileged", "expected_features"),
    [
        (True, True, "nesting=1"),
        (None, True, "nesting=1"),
        (False, True, None),
        (None, None, None),
        (None, False, None),
    ],
)
def test_build_lxc_create_params_applies_nesting_policy(
    nesting: bool | None,
    unprivileged: bool | None,
    expected_features: str | None,
) -> None:
    req = _provision_request(nesting=nesting, unprivileged=unprivileged)

    params = lxc._build_lxc_create_params(req, 1001)

    assert params.get("features") == expected_features


@pytest.mark.parametrize("operation", ["create", "start"])
async def test_wait_for_upid_accepts_warning_status(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    async def _task_status(*_args: object) -> SimpleNamespace:
        return SimpleNamespace(status="stopped", exitstatus="WARNINGS: 1")

    warning = Mock()
    monkeypatch.setattr(lxc, "get_node_task_status", _task_status)
    monkeypatch.setattr(lxc.logger, "warning", warning)

    await lxc._wait_for_upid(
        _FakeProxmox(),
        "pve01",
        "UPID:pve01:warning",
        operation=operation,
    )

    warning.assert_called_once_with(
        "lxc %s task completed with %s on node=%s",
        operation,
        "WARNINGS: 1",
        "pve01",
    )


@pytest.mark.parametrize("operation", ["create", "start"])
async def test_wait_for_upid_rejects_failure_status(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    async def _task_status(*_args: object) -> SimpleNamespace:
        return SimpleNamespace(status="stopped", exitstatus="storage full")

    monkeypatch.setattr(lxc, "get_node_task_status", _task_status)

    with pytest.raises(
        lxc.ProxmoxAPIError,
        match=rf"Proxmox LXC {operation} task failed: exitstatus=storage full",
    ):
        await lxc._wait_for_upid(
            _FakeProxmox(),
            "pve01",
            "UPID:pve01:failure",
            operation=operation,
        )


async def test_start_lxc_container_waits_for_start_upid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = SimpleNamespace(post=Mock(return_value="UPID:pve01:start"))
    lxc_resource = SimpleNamespace(status=SimpleNamespace(start=start))
    node_resource = SimpleNamespace(lxc=Mock(return_value=lxc_resource))
    proxmox = SimpleNamespace(session=SimpleNamespace(nodes=Mock(return_value=node_resource)))
    waited: dict[str, object] = {}

    async def _resolve(value: object) -> object:
        return value

    async def _wait(
        passed_proxmox: object,
        node: str,
        upid: str,
        *,
        operation: str,
    ) -> None:
        waited.update(
            proxmox=passed_proxmox,
            node=node,
            upid=upid,
            operation=operation,
        )

    monkeypatch.setattr(lxc, "resolve_async", _resolve)
    monkeypatch.setattr(lxc, "_wait_for_upid", _wait)
    monkeypatch.setattr(lxc, "_is_mock_mode", lambda: False)

    result = await lxc._start_lxc_container(proxmox, _provision_request(), 1001)

    assert result == "UPID:pve01:start"
    assert waited == {
        "proxmox": proxmox,
        "node": "pve01",
        "upid": "UPID:pve01:start",
        "operation": "start",
    }


async def test_start_lxc_container_keeps_created_container_on_start_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = SimpleNamespace(post=Mock(return_value="UPID:pve01:start"))
    lxc_resource = SimpleNamespace(status=SimpleNamespace(start=start))
    node_resource = SimpleNamespace(lxc=Mock(return_value=lxc_resource))
    proxmox = SimpleNamespace(session=SimpleNamespace(nodes=Mock(return_value=node_resource)))

    async def _resolve(value: object) -> object:
        return value

    async def _wait(*_args: object, **_kwargs: object) -> None:
        raise lxc.ProxmoxAPIError(message="Proxmox LXC start task failed: exitstatus=boom")

    monkeypatch.setattr(lxc, "resolve_async", _resolve)
    monkeypatch.setattr(lxc, "_wait_for_upid", _wait)
    monkeypatch.setattr(lxc, "_is_mock_mode", lambda: False)

    result = await lxc._start_lxc_container(proxmox, _provision_request(), 1001)

    assert result == "UPID:pve01:start"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("network", {"bridge": "vmbr0", "ip": "192.0.2.10"}),
        ("network", {"bridge": "vmbr0", "ip": "192.0.2.0/24"}),
        ("network", {"bridge": "vmbr0", "ip": "192.0.2.255/24"}),
        (
            "network",
            {"bridge": "vmbr0", "ip": "192.0.2.10/24", "gw": "198.51.100.1"},
        ),
        ("network", {"bridge": "vmbr0", "ip": "dhcp", "gw": "192.0.2.1"}),
        ("network", {"bridge": "0vmbr", "ip": "dhcp"}),
        ("env", {"BAD-KEY": "value"}),
        ("env", {"GOOD_KEY": "line\nbreak"}),
        ("env", {f"KEY_{index}": "value" for index in range(33)}),
        ("ssh_public_keys", ["ssh-ed25519 key\nsecond-line"]),
        ("ssh_public_keys", ["dsa-ssh unsupported"]),
        ("nameserver", ["1.1.1.1", "8.8.8.8", "9.9.9.9", "2001:4860:4860::8888"]),
        ("nesting", True),
    ],
)
def test_lxc_provision_request_rejects_invalid_optional_configuration(
    field: str,
    value: object,
) -> None:
    with pytest.raises(ValidationError):
        _provision_request(**{field: value})


async def test_enforced_cloud_network_rejects_explicit_network_before_allocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint = ProxmoxEndpoint(
        id=16,
        name="pve-10-0-30-71",
        ip_address="10.0.30.71",
        username="root@pam",
        enabled=True,
        allow_writes=True,
    )
    req = _provision_request(
        enforce_cloud_network=True,
        network={"bridge": "vmbr0", "ip": "dhcp"},
    )

    async def _unexpected_prepare(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("IP allocation path must not run")

    monkeypatch.setattr(lxc, "_prepare_lxc_cloud_network", _unexpected_prepare)

    with pytest.raises(HTTPException) as raised:
        await lxc.provision_lxc(req=req, session=_FakeSession(endpoint), actor=None)

    assert raised.value.status_code == 409
    assert raised.value.detail == "managed cloud network conflicts with caller fields: network"


def test_lxc_provision_error_scrubber_removes_ssh_keys_and_environment() -> None:
    req = _provision_request(
        password="sensitive-password-value",
        ssh_public_keys=["ssh-ed25519 sensitive-key-material example@test"],
        env={"PRIVATE_SETTING": "sensitive-env-value"},
    )
    error = RuntimeError(
        "sensitive-password-value "
        "ssh-public-keys=ssh-ed25519 sensitive-key-material example@test "
        "env=PRIVATE_SETTING=sensitive-env-value"
    )

    safe_error = lxc._scrub_lxc_provision_error(error, req)

    assert "sensitive-password-value" not in safe_error
    assert "sensitive-key-material" not in safe_error
    assert "PRIVATE_SETTING" not in safe_error
    assert "sensitive-env-value" not in safe_error


def test_lxc_provision_error_scrubber_keeps_unrelated_text_for_short_env() -> None:
    req = _provision_request(env={"A": "1"})
    error = RuntimeError("API failure on node A with code 1; env A=1")

    safe_error = lxc._scrub_lxc_provision_error(error, req)

    assert "API failure on node A with code 1" in safe_error
    assert "A=1" not in safe_error


def test_lxc_provision_error_handler_scrubs_secrets() -> None:
    """#222: the LXC provision failure path must scrub the cloud-init password
    out of the log + 502 body (parity with the QEMU path). The LXC create
    carries a `password` field, so a raw `str(error)` passthrough could leak it.
    Assert the module imports the scrubber and the handler routes the error
    through it instead of embedding raw `str(error)` in the client detail."""
    import inspect

    from proxbox_api.utils.log_scrubbing import scrub_cloud_init

    assert lxc.scrub_cloud_init is scrub_cloud_init
    # The lxc_provision_failed 502 handler (which carries the create password)
    # must build its detail from the scrubbed value, not raw str(error).
    handler_source = inspect.getsource(lxc.provision_lxc)
    # The error is scrubbed and the client detail is built from the scrubbed value.
    assert "_scrub_lxc_provision_error(error, req)" in handler_source
    assert '"error": safe_error' in handler_source
    # Both the log line and the 502 detail use safe_error (scrubbed), not raw.
    assert handler_source.count("safe_error") >= 2
