"""Tests for the typed Proxmox ISO download-from-URL route."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from proxbox_api import settings_client
from proxbox_api.database import ProxmoxEndpoint
from proxbox_api.routes.cloud import storage_downloads
from proxbox_api.routes.cloud.storage_downloads import StorageDownloadURLRequest

_CHECKSUM = "a" * 64


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "endpoint_id": 7,
        "node": "pve01",
        "storage": "local-iso",
        "url": "https://downloads.example.test/images/pve.iso?token=secret",
        "filename": "pve.iso",
        "content": "iso",
        "checksum": _CHECKSUM,
        "checksum_algorithm": "sha256",
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("url", "http://downloads.example.test/pve.iso"),
        ("filename", "../pve.iso"),
        ("filename", "nested/pve.iso"),
        ("filename", "pve.img"),
    ),
)
def test_request_rejects_invalid_url_and_filename(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        StorageDownloadURLRequest.model_validate(_payload(**{field: value}))


def test_request_rejects_checksum_length_mismatch() -> None:
    with pytest.raises(ValidationError, match="128 lowercase hexadecimal"):
        StorageDownloadURLRequest.model_validate(
            _payload(checksum_algorithm="sha512", checksum=_CHECKSUM)
        )


def test_request_rejects_non_https_default_port() -> None:
    with pytest.raises(ValidationError, match="port other than 443"):
        StorageDownloadURLRequest.model_validate(
            _payload(url="https://downloads.example.test:8443/pve.iso")
        )


def test_request_rejects_extra_field() -> None:
    with pytest.raises(ValidationError):
        StorageDownloadURLRequest.model_validate(_payload(verify_certificates=False))


class _RouteSession:
    pass


def _endpoint(*, allow_writes: bool = True) -> ProxmoxEndpoint:
    return ProxmoxEndpoint(
        id=7,
        name="pve-test",
        ip_address="192.0.2.10",
        username="root@pam",
        allow_writes=allow_writes,
    )


async def _authorize(monkeypatch: pytest.MonkeyPatch, *, allow_writes: bool = True) -> None:
    async def refresh(_session: object, endpoint_id: int) -> ProxmoxEndpoint:
        assert endpoint_id == 7
        return _endpoint(allow_writes=allow_writes)

    monkeypatch.setattr(storage_downloads, "refresh_endpoint_snapshot", refresh)

    async def netbox_session(*, database_session: object) -> object:
        assert isinstance(database_session, _RouteSession)
        return object()

    monkeypatch.setattr(storage_downloads, "get_netbox_async_session", netbox_session)
    monkeypatch.setattr(
        storage_downloads,
        "get_settings",
        lambda _netbox: {
            **settings_client.get_default_settings(),
            "storage_download_allowed_hosts": ["downloads.example.test"],
        },
    )


@pytest.mark.asyncio
async def test_write_gate_denial_prevents_session_open(monkeypatch: pytest.MonkeyPatch) -> None:
    await _authorize(monkeypatch, allow_writes=False)

    async def fail_open(_endpoint: ProxmoxEndpoint) -> object:
        raise AssertionError("the write gate must run before session creation")

    monkeypatch.setattr(storage_downloads, "_open_proxmox_session", fail_open)

    response = await storage_downloads.download_storage_iso(
        StorageDownloadURLRequest.model_validate(_payload()), _RouteSession()
    )

    assert response.status_code == 403
    assert json.loads(response.body) == {
        "reason": "endpoint_writes_disabled",
        "detail": (
            "Operational verbs are disabled on this endpoint. Enable "
            "ProxmoxEndpoint.allow_writes on the NetBox side after "
            "granting core.run_proxmox_action to the operator group."
        ),
        "endpoint_id": 7,
    }


@pytest.mark.asyncio
async def test_url_rejection_prevents_session_open(monkeypatch: pytest.MonkeyPatch) -> None:
    await _authorize(monkeypatch)
    monkeypatch.setattr(
        storage_downloads,
        "validate_endpoint_url",
        lambda _url, _settings: (False, "ssrf"),
    )

    async def fail_open(_endpoint: ProxmoxEndpoint) -> object:
        raise AssertionError("a rejected URL must not open a Proxmox session")

    monkeypatch.setattr(storage_downloads, "_open_proxmox_session", fail_open)

    response = await storage_downloads.download_storage_iso(
        StorageDownloadURLRequest.model_validate(_payload()), _RouteSession()
    )

    assert response.status_code == 422
    assert json.loads(response.body)["reason"] == "download_url_rejected"


@pytest.mark.asyncio
async def test_host_not_on_allowlist_prevents_session_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _authorize(monkeypatch)
    monkeypatch.setattr(
        storage_downloads,
        "get_settings",
        lambda _netbox: {
            **settings_client.get_default_settings(),
            "storage_download_allowed_hosts": ["other.example.test"],
        },
    )

    async def fail_open(_endpoint: ProxmoxEndpoint) -> object:
        raise AssertionError("a disallowed host must not open a Proxmox session")

    monkeypatch.setattr(storage_downloads, "_open_proxmox_session", fail_open)

    response = await storage_downloads.download_storage_iso(
        StorageDownloadURLRequest.model_validate(_payload()), _RouteSession()
    )

    assert response.status_code == 403
    assert json.loads(response.body) == {
        "reason": "download_host_not_allowed",
        "detail": "The download host is not on the storage download allowlist.",
    }


@pytest.mark.asyncio
async def test_empty_allowlist_prevents_session_open(monkeypatch: pytest.MonkeyPatch) -> None:
    await _authorize(monkeypatch)
    monkeypatch.setattr(
        storage_downloads,
        "get_settings",
        lambda _netbox: settings_client.get_default_settings(),
    )

    async def fail_open(_endpoint: ProxmoxEndpoint) -> object:
        raise AssertionError("an empty allowlist must not open a Proxmox session")

    monkeypatch.setattr(storage_downloads, "_open_proxmox_session", fail_open)

    response = await storage_downloads.download_storage_iso(
        StorageDownloadURLRequest.model_validate(_payload()), _RouteSession()
    )

    assert response.status_code == 403
    assert json.loads(response.body)["reason"] == "download_host_not_allowed"


@pytest.mark.asyncio
async def test_settings_load_failure_prevents_session_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _authorize(monkeypatch)

    def fail_settings(_netbox: object) -> object:
        raise RuntimeError("settings unavailable")

    monkeypatch.setattr(storage_downloads, "get_settings", fail_settings)

    async def fail_open(_endpoint: ProxmoxEndpoint) -> object:
        raise AssertionError("a settings failure must not open a Proxmox session")

    monkeypatch.setattr(storage_downloads, "_open_proxmox_session", fail_open)

    response = await storage_downloads.download_storage_iso(
        StorageDownloadURLRequest.model_validate(_payload()), _RouteSession()
    )

    assert response.status_code == 503
    assert json.loads(response.body) == {
        "reason": "download_allowlist_unavailable",
        "detail": "The storage download allowlist is unavailable.",
    }


class _DownloadResource:
    def __init__(self, result: object = "UPID:pve01:download") -> None:
        self.result = result
        self.calls: list[dict[str, object]] = []

    async def post(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class _NodeResource:
    def __init__(self, download: _DownloadResource) -> None:
        self.download = download
        self.storage_paths: list[str] = []

    def storage(self, path: str) -> _DownloadResource:
        self.storage_paths.append(path)
        return self.download


class _SDKSession:
    def __init__(self, node: _NodeResource) -> None:
        self.node = node
        self.nodes_called: list[str] = []

    def nodes(self, node: str) -> _NodeResource:
        self.nodes_called.append(node)
        return self.node


class _ProxmoxSession:
    def __init__(self, sdk_session: object) -> None:
        self.session = sdk_session
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


async def _install_session(
    monkeypatch: pytest.MonkeyPatch,
    result: object = "UPID:pve01:download",
) -> tuple[_DownloadResource, _NodeResource, _SDKSession, _ProxmoxSession]:
    await _authorize(monkeypatch)
    monkeypatch.setattr(
        storage_downloads,
        "validate_endpoint_url",
        lambda _url, _settings: (True, ""),
    )
    download = _DownloadResource(result)
    node = _NodeResource(download)
    sdk = _SDKSession(node)
    proxmox = _ProxmoxSession(sdk)

    async def open_session(_endpoint: ProxmoxEndpoint) -> _ProxmoxSession:
        return proxmox

    monkeypatch.setattr(storage_downloads, "_open_proxmox_session", open_session)
    return download, node, sdk, proxmox


@pytest.mark.asyncio
async def test_download_uses_exact_sdk_call_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    download, node, sdk, proxmox = await _install_session(monkeypatch)
    request = StorageDownloadURLRequest.model_validate(_payload())

    response = await storage_downloads.download_storage_iso(request, _RouteSession())

    assert response.model_dump() == {
        "upid": "UPID:pve01:download",
        "node": "pve01",
        "storage": "local-iso",
        "filename": "pve.iso",
        "volid": "local-iso:iso/pve.iso",
    }
    assert sdk.nodes_called == ["pve01"]
    assert node.storage_paths == ["local-iso/download-url"]
    assert download.calls == [
        {
            "content": "iso",
            "filename": "pve.iso",
            "url": "https://downloads.example.test/images/pve.iso?token=secret",
            "checksum": _CHECKSUM,
            "checksum-algorithm": "sha256",
            "verify-certificates": 1,
        }
    ]
    assert proxmox.closed is True


@pytest.mark.asyncio
async def test_session_creation_error_maps_to_stable_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _authorize(monkeypatch)
    monkeypatch.setattr(
        storage_downloads,
        "validate_endpoint_url",
        lambda _url, _settings: (True, ""),
    )

    async def fail_open(_endpoint: ProxmoxEndpoint) -> object:
        raise RuntimeError("credential=secret")

    monkeypatch.setattr(storage_downloads, "_open_proxmox_session", fail_open)

    response = await storage_downloads.download_storage_iso(
        StorageDownloadURLRequest.model_validate(_payload()), _RouteSession()
    )

    assert response.status_code == 502
    assert json.loads(response.body) == {
        "reason": "proxmox_session_unavailable",
        "detail": "The Proxmox API session is unavailable.",
    }


@pytest.mark.asyncio
async def test_download_error_is_bounded_and_redacts_url_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = RuntimeError(
        "failed https://downloads.example.test/images/pve.iso?token=secret " + "x" * 400
    )
    _download, _node, _sdk, proxmox = await _install_session(monkeypatch, error)

    response = await storage_downloads.download_storage_iso(
        StorageDownloadURLRequest.model_validate(_payload()), _RouteSession()
    )
    payload = json.loads(response.body)

    assert response.status_code == 502
    assert payload["reason"] == "proxmox_download_failed"
    assert "token=secret" not in payload["detail"]
    assert "?[REDACTED]" in payload["detail"]
    assert len(payload["detail"]) <= 256
    assert proxmox.closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize("result", (None, {}, "task-123"))
async def test_invalid_upid_maps_to_stable_reason(
    monkeypatch: pytest.MonkeyPatch,
    result: object,
) -> None:
    await _install_session(monkeypatch, result)

    response = await storage_downloads.download_storage_iso(
        StorageDownloadURLRequest.model_validate(_payload()), _RouteSession()
    )

    assert response.status_code == 502
    assert json.loads(response.body)["reason"] == "proxmox_invalid_response"


def test_settings_normalization_drops_invalid_storage_download_hosts() -> None:
    settings = settings_client._normalize_settings_payload(
        {
            "storage_download_allowed_hosts": [
                "downloads.example.test",
                "UPPER.example.test",
                "192.0.2.10",
                "downloads.example.test:443",
                "single-label",
                123,
            ]
        }
    )

    assert settings["storage_download_allowed_hosts"] == ["downloads.example.test"]


def test_settings_normalization_rejects_non_list_storage_download_hosts() -> None:
    settings = settings_client._normalize_settings_payload(
        {"storage_download_allowed_hosts": "downloads.example.test"}
    )

    assert settings["storage_download_allowed_hosts"] == []


def test_settings_normalization_caps_storage_download_hosts_at_64() -> None:
    hosts = [f"download-{index}.example.test" for index in range(70)]
    settings = settings_client._normalize_settings_payload(
        {"storage_download_allowed_hosts": hosts}
    )

    assert settings["storage_download_allowed_hosts"] == hosts[:64]


def test_storage_download_hosts_are_absent_by_default() -> None:
    assert settings_client.get_default_settings()["storage_download_allowed_hosts"] == []
    assert settings_client._normalize_settings_payload({})["storage_download_allowed_hosts"] == []
