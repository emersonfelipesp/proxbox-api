"""FastAPI application factory: middleware, routers, OpenAPI, and lifespan."""

from __future__ import annotations

import asyncio
import os
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.telemetry import TelemetryConfig
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response
from starlette.types import ASGIApp

from proxbox_api import __version__, database
from proxbox_api.app import bootstrap
from proxbox_api.app.cache_routes import register_cache_routes
from proxbox_api.app.cors import DatabaseAwareCORSMiddleware, build_cors_origins
from proxbox_api.app.exceptions import register_exception_handlers
from proxbox_api.app.full_update import register_full_update_routes
from proxbox_api.app.root_meta import root_meta_router
from proxbox_api.app.websockets import register_websocket_routes
from proxbox_api.auth import check_auth_header_with_session, get_session_factory
from proxbox_api.exception import ProxboxException
from proxbox_api.log_buffer import configure_buffer_logger
from proxbox_api.logger import logger
from proxbox_api.openapi_custom import custom_openapi_builder
from proxbox_api.proxmox_codegen.security import SchemaValidationError
from proxbox_api.proxmox_to_netbox.proxmox_schema import quarantine_legacy_codegen_artifacts
from proxbox_api.routes.admin import router as admin_router
from proxbox_api.routes.auth import router as auth_router
from proxbox_api.routes.cloud import azure_vhd_imports_router as cloud_azure_vhd_imports_router
from proxbox_api.routes.cloud import cluster_lifecycle_router as cloud_cluster_lifecycle_router
from proxbox_api.routes.cloud import firecracker_router as cloud_firecracker_router
from proxbox_api.routes.cloud import guest_identity_router as cloud_guest_identity_router
from proxbox_api.routes.cloud import guest_packages_router as cloud_guest_packages_router
from proxbox_api.routes.cloud import image_factory_router as cloud_image_factory_router
from proxbox_api.routes.cloud import lxc_router as cloud_lxc_router
from proxbox_api.routes.cloud import network_router as cloud_network_router
from proxbox_api.routes.cloud import node_network_router as cloud_node_network_router
from proxbox_api.routes.cloud import provision_router as cloud_provision_router
from proxbox_api.routes.cloud import provision_stream_router as cloud_provision_stream_router
from proxbox_api.routes.cloud import pve_template_router as cloud_pve_template_router
from proxbox_api.routes.cloud import qemu_disks_router as cloud_qemu_disks_router
from proxbox_api.routes.cloud import qemu_templates_router as cloud_qemu_templates_router
from proxbox_api.routes.cloud import storage_downloads_router as cloud_storage_downloads_router
from proxbox_api.routes.cloud import template_images_router as cloud_template_images_router
from proxbox_api.routes.cloud import templates_router as cloud_templates_router
from proxbox_api.routes.cloud import versions_router as cloud_versions_router
from proxbox_api.routes.cloud import vm_clone_router as cloud_vm_clone_router
from proxbox_api.routes.cloud import vm_hardware_router as cloud_vm_hardware_router
from proxbox_api.routes.dcim import router as dcim_router
from proxbox_api.routes.extras import router as extras_router
from proxbox_api.routes.intent import router as intent_router
from proxbox_api.routes.intent.deletion_requests import router as deletion_requests_router
from proxbox_api.routes.intent.vm_tags import router as vm_tags_router
from proxbox_api.routes.netbox import router as netbox_router
from proxbox_api.routes.proxmox import router as proxmox_router
from proxbox_api.routes.proxmox.access import router as px_access_router
from proxbox_api.routes.proxmox.cluster import router as px_cluster_router
from proxbox_api.routes.proxmox.datacenter import router as px_datacenter_router
from proxbox_api.routes.proxmox.firewall import router as px_firewall_router
from proxbox_api.routes.proxmox.ha import router as px_ha_router
from proxbox_api.routes.proxmox.metrics import router as px_metrics_router
from proxbox_api.routes.proxmox.nodes import router as px_nodes_router
from proxbox_api.routes.proxmox.replication import router as px_replication_router
from proxbox_api.routes.proxmox.runtime_generated import register_generated_proxmox_routes
from proxbox_api.routes.proxmox.sdn import router as px_sdn_router
from proxbox_api.routes.proxmox.services import router as px_services_router
from proxbox_api.routes.proxmox.viewer_codegen import (
    bundled_only_router as px_viewer_bundled_only_router,
)
from proxbox_api.routes.proxmox.zfs import router as px_zfs_router
from proxbox_api.routes.proxmox_actions import router as proxmox_actions_router
from proxbox_api.routes.proxmox_tags import router as proxmox_tags_router
from proxbox_api.routes.ssh_terminal import router as ssh_terminal_router
from proxbox_api.routes.sync.active import router as sync_active_router
from proxbox_api.routes.sync.individual import router as sync_individual_router
from proxbox_api.routes.virtualization import router as virtualization_router
from proxbox_api.routes.virtualization.virtual_machines import router as virtual_machines_router
from proxbox_api.runtime_settings import runtime_codegen_enabled
from proxbox_api.services.auth_lockout import (
    AuthLockoutPolicy,
    AuthSourceContext,
    IPNetwork,
    load_trusted_proxy_cidrs,
    resolve_auth_source_context,
    validate_auth_lockout_identity_key,
)
from proxbox_api.services.interactive_policy import (
    ExecutionPolicy,
    InteractiveBoundaryMiddleware,
    InteractiveRuntime,
)
from proxbox_api.session.netbox import (
    acquire_netbox_api_cache_owner,
    release_netbox_api_cache_owner,
)
from proxbox_api.telemetry import configure_telemetry_privacy, prepare_telemetry_config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


AUTH_EXEMPT_PATHS = frozenset(
    {
        "/",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/health",
        "/meta",
        "/auth/register-key",
        "/auth/bootstrap-status",
    }
)
_ENDPOINT_RATE_LIMITS = {"/proxmox/viewer/pydantic": 6}


def _load_trusted_proxies() -> tuple[IPNetwork, ...]:
    return load_trusted_proxy_cidrs()


_TRUSTED_PROXIES = _load_trusted_proxies()


def _peer_is_trusted(peer_ip: str) -> bool:
    context = resolve_auth_source_context(peer_ip, None, _TRUSTED_PROXIES)
    return context.trust_context == "trusted-peer"


def resolve_client_source(request: Request) -> AuthSourceContext:
    """Return a normalized source and explicit trust decision for auth bucketing."""

    peer_ip = request.client.host if request.client else None
    return resolve_auth_source_context(
        peer_ip,
        request.headers.get("X-Forwarded-For"),
        _TRUSTED_PROXIES,
    )


def resolve_client_ip(request: Request) -> str:
    """Return the originating client IP, trusting X-Forwarded-For only from configured proxies.

    Set PROXBOX_TRUSTED_PROXIES to a comma-separated list of CIDRs / IPs to enable header trust.
    Without this env var, the peer IP is always returned, which prevents per-IP rate-limit
    and brute-force-lockout bypass via spoofed X-Forwarded-For headers.
    """
    return resolve_client_source(request).source_ip


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Simple in-memory rate limiting per IP address.

    Limits requests to a configurable rate per minute.
    """

    def __init__(self, app: FastAPI, requests_per_minute: int = 60) -> None:
        super().__init__(app)
        self.requests_per_minute = requests_per_minute
        self.window_size = 60.0
        self._requests: dict[str, list[float]] = defaultdict(list)
        self._endpoint_requests: dict[tuple[str, str], list[float]] = defaultdict(list)

    def _clean_old_requests(self, ip: str, now: float) -> None:
        cutoff = now - self.window_size
        self._requests[ip] = [t for t in self._requests[ip] if t > cutoff]
        # Remove IP entry if no requests remain (prevent unbounded dict growth)
        if not self._requests[ip]:
            del self._requests[ip]

    def _get_client_ip(self, request: Request) -> str:
        return resolve_client_source(request).canonical

    def _endpoint_limit_exceeded(self, path: str, ip: str, now: float) -> bool:
        limit = _ENDPOINT_RATE_LIMITS.get(path)
        if limit is None:
            return False
        key = (path, ip)
        cutoff = now - self.window_size
        requests = [timestamp for timestamp in self._endpoint_requests[key] if timestamp > cutoff]
        self._endpoint_requests[key] = requests
        if len(requests) >= limit:
            return True
        requests.append(now)
        return False

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        if path.startswith("/static/") or path in AUTH_EXEMPT_PATHS:
            return await call_next(request)

        now = time.time()
        ip = self._get_client_ip(request)
        self._clean_old_requests(ip, now)

        if len(self._requests[ip]) >= self.requests_per_minute:
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Please try again later."},
                headers={"Retry-After": "60"},
            )

        if self._endpoint_limit_exceeded(path, ip, now):
            return JSONResponse(
                status_code=429,
                content={"detail": "Endpoint rate limit exceeded. Please try again later."},
                headers={"Retry-After": "60"},
            )

        self._requests[ip].append(now)
        return await call_next(request)


_DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "frame-ancestors 'none'"
)
_DEFAULT_CSP = "default-src 'self'; frame-ancestors 'none'"
_DOCS_PATHS = frozenset({"/docs", "/redoc"})


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add security headers to all responses."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        csp = _DOCS_CSP if request.url.path in _DOCS_PATHS else _DEFAULT_CSP
        response.headers["Content-Security-Policy"] = csp
        return response


class APIKeyAuthMiddleware(BaseHTTPMiddleware):
    """Middleware to enforce API key authentication on protected routes."""

    def __init__(self, app: ASGIApp, policy: AuthLockoutPolicy | None = None) -> None:
        super().__init__(app)
        self.policy = policy or AuthLockoutPolicy.from_env()

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path

        if path in AUTH_EXEMPT_PATHS or path.startswith("/static/"):
            return await call_next(request)

        api_key = request.headers.get("X-Proxbox-API-Key")
        client_source = resolve_client_source(request)

        session_factory = get_session_factory(request.app)
        with session_factory() as session:
            authorized, error_message = await asyncio.to_thread(
                check_auth_header_with_session,
                session,
                api_key,
                client_source,
                self.policy,
            )

        if not authorized:
            if "Too many failed" in (error_message or ""):
                status_code = 429
                retry_after = str(self.policy.window_seconds)
            elif "verification capacity" in (error_message or ""):
                status_code = 503
                retry_after = "1"
            else:
                status_code = 401
                retry_after = None
            return JSONResponse(
                status_code=status_code,
                content={"detail": error_message},
                headers={"Retry-After": retry_after} if retry_after is not None else {},
            )

        return await call_next(request)

    def _get_client_ip(self, request: Request) -> str:
        return resolve_client_source(request).canonical


# Legacy module-level placeholders (some tooling may read these names).
configuration = None
default_config: dict = {}
plugin_configuration: dict = {}
proxbox_cfg: dict = {}
PROXBOX_PLUGIN_NAME: str = "netbox_proxbox"


async def _acquire_database_runtime_owner() -> database.DatabaseRuntimeOwner:
    """Acquire one runtime owner and publish fatal Ceph migration diagnostics."""
    try:
        return await database.acquire_database_runtime()
    except database.CephProviderTaskClaimMigrationError as error:
        bootstrap.refuse_ceph_task_claim_collision(error)


def _record_cleanup_error(
    primary_error: BaseException | None,
    cleanup_error: BaseException,
    resource: str,
) -> BaseException:
    """Preserve the first failure and attach later cleanup failures."""
    if primary_error is None:
        return cleanup_error
    primary_error.add_note(
        f"{resource} cleanup also failed: {type(cleanup_error).__name__}: {cleanup_error}"
    )
    logger.error(
        "%s cleanup failed while preserving an earlier lifespan error",
        resource,
        exc_info=(type(cleanup_error), cleanup_error, cleanup_error.__traceback__),
    )
    return primary_error


async def _release_lifespan_resources(
    app: FastAPI,
    cache_owner: bool,
    runtime_owner: database.DatabaseRuntimeOwner | None,
    primary_error: BaseException | None,
) -> None:
    """Quiesce interactive work, release resources, and preserve the first failure."""
    cleanup_error = primary_error
    interactive_runtime = getattr(app.state, "interactive_runtime", None)
    if interactive_runtime is not None:
        try:
            await interactive_runtime.quiesce()
        except BaseException as error:
            cleanup_error = _record_cleanup_error(cleanup_error, error, "Interactive runtime")
    if cache_owner:
        try:
            await release_netbox_api_cache_owner()
        except BaseException as error:
            cleanup_error = _record_cleanup_error(cleanup_error, error, "NetBox client cache")
    if runtime_owner is not None:
        try:
            await database.release_database_runtime(runtime_owner)
        except BaseException as error:
            cleanup_error = _record_cleanup_error(cleanup_error, error, "Database runtime")
    if primary_error is None and cleanup_error is not None:
        raise cleanup_error


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    runtime_owner: database.DatabaseRuntimeOwner | None = None
    cache_owner = False
    primary_error: BaseException | None = None
    try:
        runtime_owner = await _acquire_database_runtime_owner()
        acquire_netbox_api_cache_owner()
        cache_owner = True
        bootstrap.init_database_and_netbox(runtime_owner)
        validate_auth_lockout_identity_key()
        quarantine_legacy_codegen_artifacts()
        try:
            register_generated_proxmox_routes(app)
        except ProxboxException as error:
            logger.warning(
                "Generated Proxmox proxy routes were not mounted: %s",
                error.message,
                extra={"detail": error.detail},
            )
            strict = os.environ.get("PROXBOX_STRICT_STARTUP", "").lower() in (
                "1",
                "true",
                "yes",
            )
            if strict:
                raise
        except SchemaValidationError as error:
            logger.warning("Generated Proxmox proxy routes were not mounted: %s", error)
            strict = os.environ.get("PROXBOX_STRICT_STARTUP", "").lower() in (
                "1",
                "true",
                "yes",
            )
            if strict:
                raise

        from proxbox_api.proxmox_to_netbox.proxmox_schema import (
            available_proxmox_sdk_versions,
        )

        bundled = available_proxmox_sdk_versions()
        logger.info(
            "Bundled Proxmox OpenAPI schema versions available: %s",
            ", ".join(bundled) if bundled else "(none)",
        )

        await _run_bootstrap_pass(app)

        yield
    except BaseException as error:
        primary_error = error
        raise
    finally:
        await _release_lifespan_resources(app, cache_owner, runtime_owner, primary_error)


async def _run_bootstrap_pass(app: FastAPI) -> None:
    """Resolve the ``ensure_netbox_objects`` flag and run NetBox bootstrap.

    Stores a :class:`BootstrapStatus` on ``app.state.bootstrap_status`` so the
    full-update SSE stream can emit the ``bootstrap_done`` frame on every
    subsequent run. NetBox-connectivity failures are logged but do not abort
    startup — the existing inline ``_ensure_*`` helpers in the sync path stay
    as a defensive fallback.
    """
    from proxbox_api.app.netbox_session import get_raw_netbox_session
    from proxbox_api.runtime_settings import get_bool
    from proxbox_api.services.netbox_bootstrap import BootstrapStatus, run_netbox_bootstrap

    enabled = get_bool(
        settings_key="ensure_netbox_objects",
        env="PROXBOX_ENSURE_NETBOX_OBJECTS",
        default=True,
    )

    if not enabled:
        app.state.bootstrap_status = BootstrapStatus(
            ok=True,
            skipped=True,
            reason="ensure_netbox_objects=false",
        )
        logger.info("NetBox bootstrap skipped via ensure_netbox_objects flag")
        return

    try:
        nb = get_raw_netbox_session()
    except Exception as exc:  # noqa: BLE001
        logger.warning("NetBox bootstrap skipped: no NetBox session available (%s)", exc)
        app.state.bootstrap_status = BootstrapStatus(
            ok=False,
            skipped=True,
            reason=f"no_netbox_session: {exc}",
        )
        return

    if nb is None:
        app.state.bootstrap_status = BootstrapStatus(
            ok=False,
            skipped=True,
            reason="no_netbox_session",
        )
        logger.warning(
            "NetBox bootstrap skipped: no NetBox endpoint is configured. "
            "To fix this, add a NetBox endpoint via the Proxbox API admin UI "
            "(POST /netbox/endpoints/) or the Next.js admin panel. "
            "See the installation docs: "
            "https://emersonfelipesp.github.io/proxbox-api/installation/"
        )
        return

    try:
        status = await run_netbox_bootstrap(nb, enabled=True)
    except Exception as exc:  # noqa: BLE001
        logger.error("NetBox bootstrap pass failed: %s", exc)
        app.state.bootstrap_status = BootstrapStatus(
            ok=False,
            skipped=False,
            reason=f"bootstrap_error: {exc}",
        )
        return

    app.state.bootstrap_status = status


def _include_core_routes(app: FastAPI) -> None:
    register_cache_routes(app)
    register_full_update_routes(app)
    register_websocket_routes(app)
    app.include_router(admin_router, prefix="/admin", tags=["admin"])
    app.include_router(netbox_router, prefix="/netbox", tags=["netbox"])
    app.include_router(px_nodes_router, prefix="/proxmox/nodes", tags=["proxmox / nodes"])
    app.include_router(px_cluster_router, prefix="/proxmox/cluster", tags=["proxmox / cluster"])
    app.include_router(px_ha_router, prefix="/proxmox/cluster", tags=["proxmox / ha"])
    app.include_router(px_replication_router, prefix="/proxmox", tags=["proxmox / replication"])
    app.include_router(px_firewall_router, prefix="/proxmox", tags=["proxmox / firewall"])
    app.include_router(px_sdn_router, prefix="/proxmox", tags=["proxmox / sdn"])
    app.include_router(px_datacenter_router, prefix="/proxmox", tags=["proxmox / datacenter"])
    app.include_router(px_access_router, prefix="/proxmox", tags=["proxmox / access"])
    app.include_router(px_services_router, prefix="/proxmox", tags=["proxmox / services"])
    app.include_router(px_zfs_router, prefix="/proxmox", tags=["proxmox / zfs"])
    app.include_router(
        px_metrics_router,
        prefix="/proxmox/metrics",
        tags=["proxmox / metrics"],
    )
    app.include_router(
        proxmox_actions_router, prefix="/proxmox", tags=["proxmox / operational verbs"]
    )
    app.include_router(proxmox_tags_router, prefix="/proxmox", tags=["proxmox / operational verbs"])
    app.include_router(proxmox_router, prefix="/proxmox", tags=["proxmox"])
    if runtime_codegen_enabled():
        from proxbox_api.routes.proxmox.viewer_codegen import runtime_codegen_router

        viewer_router = runtime_codegen_router
    else:
        viewer_router = px_viewer_bundled_only_router
    app.include_router(
        viewer_router,
        prefix="/proxmox/viewer",
        tags=["proxmox / viewer"],
    )
    app.include_router(dcim_router, prefix="/dcim", tags=["dcim"])
    app.include_router(virtualization_router, prefix="/virtualization", tags=["virtualization"])
    app.include_router(
        virtual_machines_router,
        prefix="/virtualization/virtual-machines",
        tags=["virtualization / virtual-machines"],
    )
    app.include_router(extras_router, prefix="/extras", tags=["extras"])
    app.include_router(intent_router, prefix="/intent", tags=["intent"])
    app.include_router(deletion_requests_router, prefix="/intent", tags=["intent"])
    app.include_router(vm_tags_router, prefix="/intent", tags=["intent"])
    app.include_router(cloud_lxc_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_provision_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_provision_stream_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_firecracker_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_azure_vhd_imports_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_network_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_node_network_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_vm_clone_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_vm_hardware_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_guest_identity_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_guest_packages_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_cluster_lifecycle_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_image_factory_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_storage_downloads_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_template_images_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_pve_template_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_qemu_templates_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_qemu_disks_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_templates_router, prefix="/cloud", tags=["cloud"])
    app.include_router(cloud_versions_router, prefix="/cloud", tags=["cloud"])
    app.include_router(ssh_terminal_router, prefix="/ssh", tags=["ssh terminal"])
    app.include_router(
        sync_individual_router, prefix="/sync/individual", tags=["sync / individual"]
    )
    app.include_router(sync_active_router)


def _include_pbs_routes(app: FastAPI, enabled: bool) -> None:
    if not enabled:
        return
    try:
        from proxbox_api.pbs import admin_router as pbs_admin_router  # noqa: PLC0415
        from proxbox_api.pbs import router as pbs_router  # noqa: PLC0415
    except ImportError as exc:
        logger.info("PBS subpackage unavailable; /pbs/* routes disabled (%s)", exc)
    else:
        app.include_router(pbs_admin_router, prefix="/pbs", tags=["pbs"])
        app.include_router(pbs_router, prefix="/pbs", tags=["pbs"])


def _include_ceph_routes(app: FastAPI, enabled: bool) -> None:
    if not enabled:
        return
    try:
        from proxbox_api.ceph import router as ceph_router  # noqa: PLC0415
    except ImportError as exc:
        logger.info("Ceph subpackage unavailable; /ceph/* routes disabled (%s)", exc)
    else:
        app.include_router(ceph_router, prefix="/ceph", tags=["ceph"])
    try:
        from proxbox_api.ceph.v2_routes import router as ceph_v2_router  # noqa: PLC0415
    except ImportError as exc:
        logger.info("Ceph v2 subpackage unavailable; /ceph/v2/* routes disabled (%s)", exc)
    else:
        app.include_router(ceph_v2_router, prefix="/ceph/v2", tags=["ceph-v2"])


def _include_pdm_routes(app: FastAPI, enabled: bool) -> None:
    if not enabled:
        return
    try:
        from proxbox_api.pdm import admin_router as pdm_admin_router  # noqa: PLC0415
        from proxbox_api.pdm import router as pdm_router  # noqa: PLC0415
    except ImportError as exc:
        logger.info("PDM subpackage unavailable; /pdm/* routes disabled (%s)", exc)
    else:
        app.include_router(pdm_admin_router, prefix="/pdm", tags=["pdm"])
        app.include_router(pdm_router, prefix="/pdm", tags=["pdm"])


def _include_selected_routes(app: FastAPI) -> None:
    features = {
        token.strip().lower()
        for token in os.environ.get("PROXBOX_FEATURES", "").split(",")
        if token.strip()
    }
    sidecar_only = bool(features) and features.issubset({"pbs", "ceph", "pdm"})
    if not sidecar_only:
        _include_core_routes(app)
    _include_pbs_routes(app, not features or "pbs" in features)
    _include_ceph_routes(app, not features or "ceph" in features)
    _include_pdm_routes(app, not features or "pdm" in features)


def create_app(*, telemetry: TelemetryConfig | None = None) -> FastAPI:
    """Build and configure the Proxbox FastAPI application."""
    auth_lockout_policy = AuthLockoutPolicy.from_env()
    telemetry = prepare_telemetry_config(telemetry)
    configure_telemetry_privacy(telemetry)
    app = FastAPI(
        telemetry=telemetry,
        title="Proxbox Backend",
        description="## Proxbox Backend made in FastAPI framework",
        version=__version__,
        lifespan=_lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.state.interactive_runtime = InteractiveRuntime(ExecutionPolicy.from_environment())

    def custom_openapi():
        return custom_openapi_builder(app)

    app.openapi = custom_openapi

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    static_dir = os.path.join(base_dir, "static")
    if os.path.isdir(static_dir):
        app.mount("/static", StaticFiles(directory=static_dir), name="static")
    else:
        logger.debug(
            "Static asset directory not found; skipping /static mount", extra={"path": static_dir}
        )

    @app.get("/docs", include_in_schema=False)
    async def custom_swagger_ui() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url="/openapi.json",
            title=f"{app.title} - Swagger UI",
            swagger_js_url="/static/swagger-ui/swagger-ui-bundle.js",
            swagger_css_url="/static/swagger-ui/swagger-ui.css",
            swagger_favicon_url="/static/swagger-ui/favicon.png",
        )

    @app.get("/redoc", include_in_schema=False)
    async def custom_redoc() -> HTMLResponse:
        return get_redoc_html(
            openapi_url="/openapi.json",
            title=f"{app.title} - ReDoc",
            redoc_js_url="/static/swagger-ui/redoc.standalone.js",
            redoc_favicon_url="/static/swagger-ui/favicon.png",
            with_google_fonts=False,
        )

    origins = build_cors_origins(bootstrap.netbox_endpoints)
    logger.debug("CORS allow_origins configured (%d entries)", len(origins))

    app.add_middleware(
        DatabaseAwareCORSMiddleware,
        endpoint_provider=lambda: list(bootstrap.netbox_endpoints),
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=[
            "Accept",
            "Accept-Language",
            "Content-Type",
            "X-Proxbox-API-Key",
            "X-Proxbox-Actor",
            "X-Requested-With",
        ],
    )

    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(APIKeyAuthMiddleware, policy=auth_lockout_policy)

    rate_limit_str = os.environ.get("PROXBOX_RATE_LIMIT", "300")
    try:
        rate_limit = max(1, int(rate_limit_str))
    except ValueError:
        rate_limit = 300
    app.add_middleware(RateLimitMiddleware, requests_per_minute=rate_limit)
    app.add_middleware(InteractiveBoundaryMiddleware, runtime=app.state.interactive_runtime)

    register_exception_handlers(app)

    configure_buffer_logger("proxbox")

    app.include_router(root_meta_router)
    app.include_router(auth_router)

    _include_selected_routes(app)
    return app


def _register_ceph_routers(app: FastAPI) -> None:
    """Keep the two independent Ceph capabilities optional."""
    try:
        from proxbox_api.ceph import router as ceph_router
    except ImportError as exc:
        logger.info("Ceph subpackage unavailable; /ceph/* routes disabled (%s)", exc)
    else:
        app.include_router(ceph_router, prefix="/ceph", tags=["ceph"])
    try:
        from proxbox_api.ceph.v2_routes import router as ceph_v2_router
    except ImportError as exc:
        logger.info("Ceph v2 subpackage unavailable; /ceph/v2/* routes disabled (%s)", exc)
    else:
        app.include_router(ceph_v2_router, prefix="/ceph/v2", tags=["ceph-v2"])
