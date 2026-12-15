"""Public cluster status errors must be actionable without exposing upstream data."""

from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from proxmox_sdk.sdk.exceptions import (
    AuthenticationError,
    ProxmoxConnectionError,
    ProxmoxRedirectError,
    ProxmoxTimeoutError,
    ResourceException,
)

from proxbox_api.app.exceptions import register_exception_handlers
from proxbox_api.exception import ProxmoxAPIError
from proxbox_api.services.proxmox_helpers import get_cluster_status


@pytest.mark.parametrize(
    ("failure", "expected", "status"),
    [
        (AuthenticationError("SECRET"), "authentication failed", None),
        (ProxmoxConnectionError("SECRET"), "connection failed", None),
        (ProxmoxTimeoutError("SECRET"), "timed out", None),
        (ProxmoxRedirectError(301, "https://SECRET.invalid"), "redirect refused", None),
        (ResourceException(401, "SECRET"), "Authentication failed", 401),
        (ResourceException(403, "SECRET"), "cluster read permissions", 403),
        (ResourceException(404, "SECRET"), "Route not found", 404),
        (ResourceException(429, "SECRET"), "Rate limit reached", 429),
        (ResourceException(500, "SECRET"), "upstream HTTP 500", 500),
        (ResourceException(999, "SECRET"), "upstream request rejected", None),
        (RuntimeError("SECRET"), "before validation", None),
    ],
)
def test_cluster_request_diagnostics(failure, expected, status):
    session = Mock()
    session.session.return_value.get.side_effect = failure
    with pytest.raises(ProxmoxAPIError) as caught:
        get_cluster_status(session)

    error = caught.value
    assert error.http_status_code == 502
    assert expected in error.message
    assert error.detail.get("status_code") == status
    if status:
        assert f"upstream HTTP {status}" in error.message
    assert "SECRET" not in str(error)
    assert error.python_exception is None


async def test_invalid_response_is_distinct_from_request_failure():
    session = Mock()
    session.session.return_value.get.return_value = {"unexpected": "SECRET"}
    with pytest.raises(ProxmoxAPIError, match="response validation failed") as caught:
        await get_cluster_status(session)
    assert caught.value.http_status_code == 502
    assert "SECRET" not in str(caught.value)
    assert caught.value.python_exception is None


def test_cluster_http_error_preserves_public_diagnosis():
    app = FastAPI()
    register_exception_handlers(app)
    session = Mock()
    session.session.return_value.get.side_effect = ResourceException(403, "SECRET", "SECRET")

    @app.get("/cluster/status")
    async def cluster_status():
        return await get_cluster_status(session)

    with TestClient(app) as client:
        response = client.get("/cluster/status")

    assert response.status_code == 502
    assert "upstream HTTP 403" in response.json()["message"]
    assert "cluster read permissions" in response.json()["message"]
    assert "SECRET" not in response.text
