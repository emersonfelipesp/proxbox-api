"""NetBox served under a URL sub-path, next to an unrelated application at the root."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from netbox_sdk.config import Config
from netbox_sdk.facade import Api
from netbox_sdk.schema import build_schema_index
from pydantic import ValidationError
from sqlalchemy import create_engine, text

from proxbox_api import database, netbox_rest
from proxbox_api.constants import NETBOX_SCHEMA_VERSION
from proxbox_api.database import NetBoxEndpoint
from proxbox_api.exception import ProxboxException
from proxbox_api.netbox_base_path import (
    base_path_for_api,
    normalize_base_path,
    strip_base_path,
)
from proxbox_api.netbox_client import SupportedNetBoxClient
from proxbox_api.netbox_rest import rest_list_async
from proxbox_api.netbox_sdk_helpers import ensure_tag
from proxbox_api.services.sync.cluster_links import (
    ClusterClaimResponse,
    NativeClusterResponse,
    claim_validation_context,
)

SITES = "/api/dcim/sites/"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ""),
        ("", ""),
        ("  ", ""),
        ("/", ""),
        ("netbox", "/netbox"),
        ("netbox/", "/netbox"),
        ("/netbox/", "/netbox"),
        ("tools/netbox", "/tools/netbox"),
        ("/a.b/c_d~e-f", "/a.b/c_d~e-f"),
    ],
)
def test_normalize_base_path_accepts_netbox_spellings(raw, expected):
    assert normalize_base_path(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "https://evil.example",
        "//evil.example",
        "a//b",
        "netbox//",
        "../x",
        "a/./b",
        "net box",
        "a?b=1",
        "a#b",
        "a%2Fb",
        "a\\b",
        "@evil.example",
        "a\nb",
        "é",
        "a" * 256,
    ],
)
def test_normalize_base_path_rejects_values_that_change_the_target(raw):
    with pytest.raises(ValueError):
        normalize_base_path(raw)


@pytest.mark.parametrize(
    ("path", "base", "expected"),
    [
        ("/netbox/api/dcim/sites/", "/netbox", SITES),
        (SITES, "/netbox", SITES),
        (SITES, "", SITES),
        ("/other/api/dcim/sites/", "/netbox", "/other/api/dcim/sites/"),
        ("/netbox2/api/dcim/sites/", "/netbox", "/netbox2/api/dcim/sites/"),
        # A base path that is itself "/api" must not damage root-relative paths.
        (SITES, "/api", SITES),
        ("/api/api/dcim/sites/", "/api", SITES),
    ],
)
def test_strip_base_path_removes_only_the_exact_prefix(path, base, expected):
    assert strip_base_path(path, base) == expected


def test_sessions_without_a_configured_url_have_no_base_path():
    assert base_path_for_api(object()) == ""


@pytest.mark.parametrize("base", ["", "/netbox"])
def test_endpoint_url_includes_the_base_path(base):
    endpoint = NetBoxEndpoint(
        name="n", ip_address="192.0.2.1", domain="nb.example", token="t", base_path=base
    )
    assert endpoint.url == f"https://nb.example:443{base}"


class FakeNetBox:
    """Serve a small NetBox API under ``base`` and record every request path."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.requests: list[tuple[str, str]] = []
        self.next_path = f"{base}{SITES}"
        self.server: TestServer | None = None

    def _absolute(self, path: str) -> str:
        assert self.server is not None
        return str(self.server.make_url(path))

    def _site(self, pk: int, name: str = "site") -> dict[str, object]:
        return {
            "id": pk,
            "name": name,
            "slug": f"site-{pk}",
            "url": self._absolute(f"{self.base}{SITES}{pk}/"),
        }

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.requests.append((request.method, request.path))
        if not request.path.startswith(f"{self.base}/api/"):
            return web.Response(text="<html>another application</html>", content_type="text/html")
        path = request.path.removeprefix(self.base)
        if path == "/api/status/":
            return web.json_response({"netbox-version": "4.7.0"})
        if path == "/api/extras/tags/":
            tag = {
                "id": 9,
                "name": "Proxbox",
                "slug": "proxbox",
                "url": self._absolute(f"{self.base}/api/extras/tags/9/"),
            }
            return web.json_response({"count": 1, "next": None, "previous": None, "results": [tag]})
        if path == SITES:
            offset = int(request.query.get("offset", "0"))
            link = f"{self._absolute(self.next_path)}?limit=1&offset=1" if offset == 0 else None
            return web.json_response(
                {"count": 2, "next": link, "previous": None, "results": [self._site(offset + 1)]}
            )
        if path.startswith(SITES) and request.method == "PATCH":
            return web.json_response(self._site(1, "renamed"))
        if path.startswith(SITES) and request.method == "DELETE":
            return web.Response(status=204)
        return web.json_response({"detail": "Not found."}, status=404)


@pytest_asyncio.fixture(loop_scope="function", params=["", "/netbox", "/tools/netbox"])
async def fake(request) -> AsyncIterator[tuple[FakeNetBox, Api]]:
    netbox = FakeNetBox(request.param)
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", netbox.handle)
    netbox.server = TestServer(app)
    await netbox.server.start_server()
    client = SupportedNetBoxClient(
        Config(
            base_url=str(netbox.server.make_url(netbox.base)).rstrip("/"),
            token_version="v1",
            token_secret="0" * 40,
        )
    )
    api = Api(client=client, schema=build_schema_index(version=NETBOX_SCHEMA_VERSION))
    netbox_rest.clear_rest_get_cache()
    try:
        yield netbox, api
    finally:
        netbox_rest.clear_rest_get_cache()
        await client.close()
        await netbox.server.close()


def _assert_only_netbox_was_called(netbox: FakeNetBox) -> None:
    """Every request must carry the base path exactly once and stay out of the root app."""
    assert any("/api/" in path for _method, path in netbox.requests)
    for _method, path in netbox.requests:
        assert path.startswith(f"{netbox.base}/"), path
        remainder = path.removeprefix(netbox.base)
        # The SDK also reads the NetBox root page itself.
        assert remainder == "/" or remainder.startswith("/api/"), path


async def test_list_update_and_delete_stay_inside_the_base_path(fake):
    netbox, api = fake
    records = await rest_list_async(api, SITES, query={"limit": 1})
    assert [record.id for record in records] == [1, 2]

    record = records[0]
    record.name = "renamed"
    await record.save()
    # The update must drop the cached list, although NetBox returned a prefixed URL.
    before = len(netbox.requests)
    await rest_list_async(api, SITES, query={"limit": 1})
    assert len(netbox.requests) > before

    assert await record.delete() is True
    detail = f"{netbox.base}{SITES}1/"
    assert ("PATCH", detail) in netbox.requests
    assert ("DELETE", detail) in netbox.requests
    _assert_only_netbox_was_called(netbox)


async def test_sdk_facade_and_prefixed_paths_stay_inside_the_base_path(fake):
    netbox, api = fake
    tag = await ensure_tag(api, name="Proxbox", slug="proxbox", color="ff5722", description="")
    assert tag.id == 9
    # The SDK facade follows ``next`` and record URLs with the prefix still present.
    response = await api.client.request("PATCH", f"{netbox.base}{SITES}1/", payload={"name": "x"})
    assert response.status == 200
    _assert_only_netbox_was_called(netbox)


@pytest.mark.parametrize("wrong", ["/other/api/dcim/sites/", "/api/dcim/devices/"])
async def test_pagination_still_rejects_another_prefix_or_resource(fake, wrong):
    netbox, api = fake
    netbox.next_path = wrong
    with pytest.raises(ProxboxException) as caught:
        await rest_list_async(api, SITES, query={"limit": 1})
    assert "changed resource path" in str(caught.value.detail)


async def test_cluster_identity_requires_the_exact_base_path(fake):
    netbox, api = fake
    context = claim_validation_context(api)
    good = f"https://nb.example{netbox.base}/api/virtualization/clusters/7/"
    claim = ClusterClaimResponse.model_validate(
        {"cluster": {"id": 7, "url": good}, "proxmox_cluster": 1, "created": False},
        context=context,
    )
    assert claim.cluster.id == 7
    for bad in (
        f"https://nb.example{netbox.base}/api/virtualization/clusters/8/",
        "https://nb.example/other/api/virtualization/clusters/7/",
        f"{good}?x=1",
    ):
        with pytest.raises(ValidationError):
            NativeClusterResponse.model_validate({"id": 7, "url": bad}, context=context)
    if netbox.base:
        with pytest.raises(ValidationError):
            NativeClusterResponse.model_validate(
                {"id": 7, "url": "https://nb.example/api/virtualization/clusters/7/"},
                context=context,
            )


def test_migration_adds_an_empty_base_path_to_existing_rows(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    table = NetBoxEndpoint.__tablename__
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, name VARCHAR, ip_address VARCHAR, "
                "domain VARCHAR, port INTEGER, token VARCHAR)"
            )
        )
        conn.execute(text(f"INSERT INTO {table} VALUES (1, 'n', '192.0.2.1', '', 443, 't')"))
    monkeypatch.setattr(database, "get_engine", lambda: engine)
    database._migrate_netbox_endpoint_columns()
    database._migrate_netbox_endpoint_columns()
    with engine.connect() as conn:
        assert conn.execute(text(f"SELECT base_path FROM {table}")).scalar_one() == ""
