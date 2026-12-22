"""Validate each NetBox session before sending application requests."""

import re
from typing import Any

from netbox_sdk.client import ApiResponse, NetBoxApiClient

from proxbox_api.constants import NETBOX_SCHEMA_FLOOR
from proxbox_api.netbox_base_path import base_path_from_url, strip_base_path
from proxbox_api.netbox_version import parse_netbox_version


def require_supported_netbox(version: object) -> None:
    """Fail closed when the endpoint cannot establish the minimum version."""
    if not isinstance(version, str) or not re.fullmatch(
        r"v?[0-9]+[.][0-9]+(?:[.][0-9]+)?(?:-Docker-[a-zA-Z0-9.-]+)?", version
    ):
        raise ValueError("Missing or invalid NetBox version")
    if parse_netbox_version(version) < parse_netbox_version(NETBOX_SCHEMA_FLOOR):
        raise ValueError(f"NetBox {NETBOX_SCHEMA_FLOOR} or later is required")


class SupportedNetBoxClient(NetBoxApiClient):
    """Apply the same admission check to standard and bounded SDK requests."""

    _version_verified = False

    async def _request_impl(self, method: str, path: str, **kwargs: Any) -> ApiResponse:
        if not self._version_verified:
            status = await super()._request_impl(
                "GET",
                "/api/status/",
                use_cache=False,
                allow_redirects=False,
                max_response_bytes=1_048_576,
            )
            payload = status.json() if 200 <= status.status < 300 else None
            require_supported_netbox(
                payload.get("netbox-version") if isinstance(payload, dict) else None
            )
            self._version_verified = True
        # NetBox returns URLs that already contain its base path. The SDK adds the
        # base URL again, so a path taken from such a URL must lose the prefix here.
        path = strip_base_path(path, base_path_from_url(self.config.base_url))
        return await super()._request_impl(method, path, **kwargs)
