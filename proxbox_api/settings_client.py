"""Client for fetching ProxboxPluginSettings from NetBox plugin API."""

from __future__ import annotations

import ipaddress
import json
import math
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, cast

from netbox_sdk.config import authorization_header_value

from proxbox_api.constants import DEFAULT_LOG_PATH
from proxbox_api.logger import logger
from proxbox_api.types import ProxboxSettingsDict

if TYPE_CHECKING:
    from netbox_sdk.facade import Api

_SETTINGS_CACHE: ProxboxSettingsDict | None = None
_SETTINGS_CACHE_TIME: float = 0.0
_SETTINGS_CACHE_TTL: float = 300.0  # 5 minutes
_SETTINGS_FAILURE_TTL: float = 10.0  # retry soon after a failed fetch
_SETTINGS_CONDITION = threading.Condition()
_SETTINGS_FETCH_IN_PROGRESS = False
_SETTINGS_FETCH_GENERATION = 0
_SETTINGS_LAST_RESULT: ProxboxSettingsDict | None = None
_SETTINGS_AUTHORIZATION_DENIED_WITHOUT_POLICY = False
_SETTINGS_THREAD_LOCAL = threading.local()
_VALID_RECONCILIATION_ENGINES = {"python", "compare", "rust"}
_STORAGE_DOWNLOAD_HOST_PATTERN = re.compile(
    r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_STORAGE_DOWNLOAD_HOST_LIMIT = 64
_DEFAULT_SETTINGS_REQUEST_TIMEOUT_SECONDS = 10.0
_SETTINGS_RESPONSE_MAX_BYTES = 4 * 1024 * 1024
_SETTINGS_AUTHORIZATION_READINESS_REASON = (
    "NetBox denied plugin settings access; grant view_proxboxpluginsettings to the "
    "proxbox-api service account."
)


class SettingsAuthorizationError(RuntimeError):
    """NetBox refused access to the plugin settings policy."""


class SettingsResponseTooLargeError(RuntimeError):
    """The plugin settings response exceeded the fixed body limit."""


class _NoSettingsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the Authorization header never reaches another URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ARG002
        return None


def _metadata_settings(settings: ProxboxSettingsDict) -> ProxboxSettingsDict:
    """A cache, override, or metadata caller must never retain plugin root material."""
    if "encryption_key" not in settings:
        return cast(ProxboxSettingsDict, dict(settings))
    redacted = cast(ProxboxSettingsDict, dict(settings))
    redacted["encryption_key"] = ""
    return redacted


@contextmanager
def override_settings_for_current_thread(
    settings: ProxboxSettingsDict,
) -> Iterator[None]:
    """Provide recursion-safe settings while parsing credentials in one thread."""

    sentinel = object()
    previous = getattr(_SETTINGS_THREAD_LOCAL, "override", sentinel)
    _SETTINGS_THREAD_LOCAL.override = _metadata_settings(settings)
    try:
        yield
    finally:
        if previous is sentinel:
            delattr(_SETTINGS_THREAD_LOCAL, "override")
        else:
            _SETTINGS_THREAD_LOCAL.override = previous


def _coerce_role_id(value: object) -> int | None:
    """Coerce a NetBox FK field response into an int id, or None.

    The plugin REST serializer renders ForeignKey fields as nested objects (e.g.
    ``{"id": 5, ...}``), and the runtime endpoint may collapse them to raw ints
    or omit them entirely. None / empty values resolve to None.
    """
    if value is None:
        return None
    if isinstance(value, dict):
        raw = cast(dict[str, object], value).get("id")
        if raw is None:
            return None
        return _coerce_int(raw, default=None)
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_cidr_list(text: object) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Parse newline-separated CIDR ranges into a list of IPNetwork objects."""
    if not isinstance(text, str) or not text:
        return []
    networks = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            networks.append(ipaddress.ip_network(line, strict=False))
        except ValueError:
            logger.warning("Invalid CIDR range in settings: %s", line)
    return networks


def get_default_settings() -> ProxboxSettingsDict:
    """Return default settings when NetBox is unavailable."""
    return {
        "backend_log_file_path": DEFAULT_LOG_PATH,
        "ssrf_protection_enabled": True,
        "allow_private_ips": True,  # Permissive for on-premises
        "allowed_ip_ranges": [],
        "blocked_ip_ranges": [],
        "storage_download_allowed_hosts": [],
        "encryption_key": "",  # Empty string means no key in settings, use env var
        "use_guest_agent_interface_name": True,
        "node_device_name_template": "{node}",
        "proxbox_fetch_max_concurrency": 8,
        "ignore_ipv6_link_local_addresses": True,
        "primary_ip_preference": "ipv4",
        "netbox_timeout": 120,
        "netbox_max_concurrent": 1,
        "netbox_max_retries": 5,
        "netbox_retry_delay": 2.0,
        "netbox_get_cache_ttl": 60.0,
        "netbox_get_cache_max_entries": 4096,
        "netbox_get_cache_max_bytes": 52_428_800,
        "netbox_write_concurrency": 8,
        "proxmox_fetch_concurrency": 8,
        "session_acquire_concurrency": 8,
        "backup_batch_size": 5,
        "backup_batch_delay_ms": 200,
        "bulk_batch_size": 50,
        "bulk_batch_delay_ms": 500,
        "interface_batch_size": 5,
        "interface_batch_delay_ms": 100,
        "vm_sync_max_concurrency": 4,
        "reconciliation_engine": "python",
        "reconciliation_compare_strict": False,
        "ensure_netbox_objects": True,
        "delete_orphans": False,
        "debug_cache": False,
        "expose_internal_errors": False,
        "netbox_openapi_persist": True,
        "proxmox_timeout": 5,
        "proxmox_max_retries": 0,
        "proxmox_retry_backoff": 0.5,
        "default_role_qemu_id": None,
        "default_role_lxc_id": None,
        "hardware_discovery_enabled": False,
        "hardware_discovery_sync_nic_macs": False,
        "cloud_network_lock_enabled": False,
        "cloud_customer_prefix_id": None,
        "cloud_customer_bridge": "",
        "cloud_customer_vlan_tag": None,
        "cloud_customer_gateway": "",
        "ceph_task_timeout": 300.0,
        "ceph_task_poll_interval": 1.0,
        "ceph_run_lease_seconds": 360.0,
    }


def normalize_backend_log_file_path(value: object) -> str:
    """Return a safe absolute backend log file path."""
    if not isinstance(value, str):
        return DEFAULT_LOG_PATH
    cleaned = value.strip()
    if not cleaned:
        return DEFAULT_LOG_PATH
    if not PurePosixPath(cleaned).is_absolute():
        return DEFAULT_LOG_PATH
    if cleaned.endswith("/"):
        return DEFAULT_LOG_PATH
    return cleaned


def _normalize_reconciliation_engine(value: object) -> str:
    if not isinstance(value, str):
        return "python"
    engine = value.strip().lower()
    return engine if engine in _VALID_RECONCILIATION_ENGINES else "python"


def _normalize_storage_download_allowed_hosts(value: object) -> list[str]:
    """Return at most 64 valid, lowercase DNS hostnames from plugin settings."""
    if not isinstance(value, list):
        return []
    return [
        host
        for host in value
        if isinstance(host, str)
        and _STORAGE_DOWNLOAD_HOST_PATTERN.fullmatch(host)
        and not _is_ip_address(host)
    ][:_STORAGE_DOWNLOAD_HOST_LIMIT]


def _is_ip_address(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _coerce_bool(value: object, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _coerce_int(value: object, *, default: int | None) -> int | None:
    """Parse one JSON integer setting without accepting booleans."""

    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _coerce_finite_float(value: object, *, default: float) -> float:
    """Parse one JSON numeric setting without accepting booleans or NaN/Inf."""

    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return default
    try:
        parsed = float(value)
    except ValueError:
        return default
    return parsed if math.isfinite(parsed) else default


def _extract_settings_payload(data: object) -> dict[str, object] | None:
    """Normalize supported NetBox settings API response shapes."""
    if isinstance(data, list):
        first = data[0] if data else None
        return cast(dict[str, object], first) if isinstance(first, dict) else None

    if not isinstance(data, dict):
        return None

    payload = cast(dict[str, object], data)
    if "results" in payload:
        results = payload.get("results")
        if not isinstance(results, list) or not results:
            return None
        first = results[0]
        return cast(dict[str, object], first) if isinstance(first, dict) else None

    return payload


def _open_settings_request(
    request: urllib.request.Request,
    *,
    context: ssl.SSLContext | None,
    timeout: float,
):
    handlers: list[urllib.request.BaseHandler] = [_NoSettingsRedirectHandler()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def _read_settings_response(response: object) -> object:
    read = getattr(response, "read")
    body = read(_SETTINGS_RESPONSE_MAX_BYTES + 1)
    if len(body) > _SETTINGS_RESPONSE_MAX_BYTES:
        raise SettingsResponseTooLargeError(
            f"ProxboxPluginSettings response exceeds {_SETTINGS_RESPONSE_MAX_BYTES} bytes"
        )
    return json.loads(body.decode())


def _request_settings_json(
    *,
    base_url: str,
    path: str,
    auth: str,
    ssl_verify: bool | None,
    request_timeout_seconds: float,
) -> tuple[object | None, int | None]:
    url = f"{base_url}{path}"
    req = urllib.request.Request(
        url,
        headers={"Authorization": auth, "Accept": "application/json"},
    )
    context: ssl.SSLContext | None = None
    if ssl_verify is False and urllib.parse.urlsplit(base_url).scheme.lower() == "https":
        context = ssl._create_unverified_context()

    try:
        response = _open_settings_request(
            req,
            context=context,
            timeout=request_timeout_seconds,
        )
        with response as resp:
            if resp.status != 200:
                return None, resp.status
            return _read_settings_response(resp), resp.status
    except urllib.error.HTTPError as exc:
        return None, exc.code
    except urllib.error.URLError as exc:
        logger.warning("Error fetching ProxboxPluginSettings from %s: %s", url, exc)
        return None, None
    except TimeoutError as exc:
        logger.warning("Timed out fetching ProxboxPluginSettings from %s: %s", url, exc)
        return None, None
    except json.JSONDecodeError as exc:
        logger.warning("Invalid JSON fetching ProxboxPluginSettings from %s: %s", url, exc)
        return None, None
    except SettingsResponseTooLargeError:
        logger.warning(
            "ProxboxPluginSettings response exceeded the %d-byte limit",
            _SETTINGS_RESPONSE_MAX_BYTES,
        )
        return None, None


def _int_or(value: object, default: int) -> int:
    """Coerce an integer setting, treating unparseable, missing, and zero as ``default``."""
    return _coerce_int(value, default=default) or default


def _int_allow_zero(value: object, default: int) -> int:
    """Coerce an integer setting, treating only unparseable or missing input as ``default``."""
    coerced = _coerce_int(value, default=default)
    return default if coerced is None else coerced


def _int_at_least(value: object, default: int, minimum: int) -> int:
    """Coerce an integer setting, falling back when it is below its model minimum."""
    coerced = _coerce_int(value, default=default)
    return coerced if coerced is not None and coerced >= minimum else default


def _normalize_settings_payload(settings: dict[str, Any]) -> ProxboxSettingsDict:
    """Type every persisted plugin setting; unparseable values take their defaults."""
    return {
        "backend_log_file_path": normalize_backend_log_file_path(
            settings.get("backend_log_file_path")
        ),
        "ssrf_protection_enabled": _coerce_bool(
            settings.get("ssrf_protection_enabled"), default=True
        ),
        "allow_private_ips": _coerce_bool(settings.get("allow_private_ips"), default=True),
        "allowed_ip_ranges": parse_cidr_list(settings.get("additional_allowed_ip_ranges", "")),
        "blocked_ip_ranges": parse_cidr_list(settings.get("explicitly_blocked_ip_ranges", "")),
        "storage_download_allowed_hosts": _normalize_storage_download_allowed_hosts(
            settings.get("storage_download_allowed_hosts")
        ),
        "encryption_key": "",  # Private root acquisition has a separate fresh authority boundary.
        "use_guest_agent_interface_name": _coerce_bool(
            settings.get("use_guest_agent_interface_name"), default=True
        ),
        "node_device_name_template": str(
            settings.get("node_device_name_template", "{node}") or "{node}"
        ).strip(),
        "proxbox_fetch_max_concurrency": _int_or(settings.get("proxbox_fetch_max_concurrency"), 8),
        "ignore_ipv6_link_local_addresses": _coerce_bool(
            settings.get("ignore_ipv6_link_local_addresses"), default=True
        ),
        "primary_ip_preference": (
            "ipv6"
            if str(settings.get("primary_ip_preference", "ipv4")).strip().lower() == "ipv6"
            else "ipv4"
        ),
        "netbox_timeout": _int_or(settings.get("netbox_timeout"), 120),
        "netbox_max_concurrent": _int_or(settings.get("netbox_max_concurrent"), 1),
        "netbox_max_retries": _int_allow_zero(settings.get("netbox_max_retries"), 5),
        "netbox_retry_delay": _coerce_finite_float(settings.get("netbox_retry_delay"), default=2.0),
        "netbox_get_cache_ttl": _coerce_finite_float(
            settings.get("netbox_get_cache_ttl"), default=60.0
        ),
        "netbox_get_cache_max_entries": _int_or(settings.get("netbox_get_cache_max_entries"), 4096),
        "netbox_get_cache_max_bytes": _int_or(
            settings.get("netbox_get_cache_max_bytes"), 52_428_800
        ),
        "netbox_write_concurrency": _int_or(settings.get("netbox_write_concurrency"), 8),
        "proxmox_fetch_concurrency": _int_or(settings.get("proxmox_fetch_concurrency"), 8),
        "session_acquire_concurrency": _int_or(settings.get("session_acquire_concurrency"), 8),
        "backup_batch_size": _int_or(settings.get("backup_batch_size"), 5),
        "backup_batch_delay_ms": _int_allow_zero(settings.get("backup_batch_delay_ms"), 200),
        "bulk_batch_size": _int_or(settings.get("bulk_batch_size"), 50),
        "bulk_batch_delay_ms": _int_allow_zero(settings.get("bulk_batch_delay_ms"), 500),
        "interface_batch_size": _int_at_least(settings.get("interface_batch_size"), 5, 1),
        "interface_batch_delay_ms": _int_at_least(settings.get("interface_batch_delay_ms"), 100, 0),
        "vm_sync_max_concurrency": _int_or(settings.get("vm_sync_max_concurrency"), 4),
        "reconciliation_engine": _normalize_reconciliation_engine(
            settings.get("reconciliation_engine")
        ),
        "reconciliation_compare_strict": _coerce_bool(
            settings.get("reconciliation_compare_strict"),
            default=False,
        ),
        "ensure_netbox_objects": _coerce_bool(settings.get("ensure_netbox_objects"), default=True),
        "delete_orphans": _coerce_bool(settings.get("delete_orphans"), default=False),
        "debug_cache": _coerce_bool(settings.get("debug_cache"), default=False),
        "expose_internal_errors": _coerce_bool(
            settings.get("expose_internal_errors"), default=False
        ),
        "netbox_openapi_persist": _coerce_bool(
            settings.get("netbox_openapi_persist"), default=True
        ),
        "proxmox_timeout": _int_or(settings.get("proxmox_timeout"), 5),
        "proxmox_max_retries": _int_or(settings.get("proxmox_max_retries"), 0),
        "proxmox_retry_backoff": _coerce_finite_float(
            settings.get("proxmox_retry_backoff"), default=0.5
        ),
        "default_role_qemu_id": _coerce_role_id(settings.get("default_role_qemu")),
        "default_role_lxc_id": _coerce_role_id(settings.get("default_role_lxc")),
        "hardware_discovery_enabled": _coerce_bool(
            settings.get("hardware_discovery_enabled"), default=False
        ),
        "hardware_discovery_sync_nic_macs": _coerce_bool(
            settings.get("hardware_discovery_sync_nic_macs"),
            default=False,
        ),
        "cloud_network_lock_enabled": _coerce_bool(
            settings.get("cloud_network_lock_enabled"),
            default=False,
        ),
        "cloud_customer_prefix_id": _coerce_role_id(settings.get("cloud_customer_prefix_id")),
        "cloud_customer_bridge": str(settings.get("cloud_customer_bridge", "")).strip(),
        "cloud_customer_vlan_tag": _coerce_role_id(settings.get("cloud_customer_vlan_tag")),
        "cloud_customer_gateway": str(settings.get("cloud_customer_gateway", "")).strip(),
        "ceph_task_timeout": _coerce_finite_float(settings.get("ceph_task_timeout"), default=300.0),
        "ceph_task_poll_interval": _coerce_finite_float(
            settings.get("ceph_task_poll_interval"), default=1.0
        ),
        "ceph_run_lease_seconds": _coerce_finite_float(
            settings.get("ceph_run_lease_seconds"), default=360.0
        ),
    }


def _fetch_settings_payload(
    *,
    base_url: str,
    auth: str,
    ssl_verify: bool | None,
    request_timeout_seconds: float,
) -> dict[str, object] | None:
    """Only an absent runtime route permits a secret-free metadata fallback."""
    deadline = time.monotonic() + max(request_timeout_seconds, 0.0)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    data, status = _request_settings_json(
        base_url=base_url,
        path="/api/plugins/proxbox/settings/runtime/",
        auth=auth,
        ssl_verify=ssl_verify,
        request_timeout_seconds=remaining,
    )
    if status == 200:
        return _extract_settings_payload(data)
    if status in (401, 403):
        raise SettingsAuthorizationError("NetBox denied plugin settings access")
    if status != 404:
        logger.warning("ProxboxPluginSettings runtime request failed; metadata fallback refused")
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    data, status = _request_settings_json(
        base_url=base_url,
        path="/api/plugins/proxbox/settings/",
        auth=auth,
        ssl_verify=ssl_verify,
        request_timeout_seconds=remaining,
    )
    if status in (401, 403):
        raise SettingsAuthorizationError("NetBox denied plugin settings access")
    if status != 200:
        return None
    payload = _extract_settings_payload(data)
    if payload is None:
        return None
    # Older metadata serializers must never act as an alternate root-key reveal.
    return {**payload, "encryption_key": ""}


def fetch_settings_from_netbox(
    netbox_session: "Api",
    *,
    request_timeout_seconds: float = _DEFAULT_SETTINGS_REQUEST_TIMEOUT_SECONDS,
) -> ProxboxSettingsDict | None:
    """Fetch ProxboxPluginSettings from NetBox plugin API.

    Returns None if fetch fails.
    """
    try:
        config = netbox_session.client.config
        base_url = (config.base_url or "").rstrip("/")

        if not base_url:
            logger.warning("NetBox base_url not configured")
            return None

        auth = authorization_header_value(config)
        if not auth:
            logger.warning("NetBox auth header could not be built — token not configured")
            return None

        settings = _fetch_settings_payload(
            base_url=base_url,
            auth=auth,
            ssl_verify=getattr(config, "ssl_verify", None),
            request_timeout_seconds=request_timeout_seconds,
        )

        if settings is None:
            logger.warning("Unexpected ProxboxPluginSettings response format")
            return None

        return _normalize_settings_payload(settings)

    except SettingsAuthorizationError:
        raise
    except urllib.error.URLError as exc:
        logger.warning("Error fetching ProxboxPluginSettings: %s", exc)
        return None
    except Exception as exc:
        logger.warning("Error fetching ProxboxPluginSettings: %s", exc)
        return None


def _strict_ssrf_fallback_settings() -> ProxboxSettingsDict:
    """Return defaults with private-address access denied for an unknown policy."""
    settings = get_default_settings()
    settings["ssrf_protection_enabled"] = True
    settings["allow_private_ips"] = False
    settings["allowed_ip_ranges"] = []
    return settings


def settings_readiness_failure() -> str | None:
    """Return the secret-free cold-start policy authorization failure, if any."""
    with _SETTINGS_CONDITION:
        if _SETTINGS_AUTHORIZATION_DENIED_WITHOUT_POLICY:
            return _SETTINGS_AUTHORIZATION_READINESS_REASON
    return None


def refresh_failed_settings_readiness(*, request_timeout_seconds: float = 1.0) -> str | None:
    """Rate-limit a readiness recovery fetch through the settings single-flight."""
    if settings_readiness_failure() is None:
        return None
    get_settings(request_timeout_seconds=request_timeout_seconds)
    return settings_readiness_failure()


def _claim_settings_fetch(
    *, use_cache: bool, deadline: float | None
) -> tuple[bool, ProxboxSettingsDict | None]:
    """Return a cached result or claim one fetch without extending caller deadlines."""
    global _SETTINGS_FETCH_IN_PROGRESS, _SETTINGS_CACHE
    with _SETTINGS_CONDITION:
        while True:
            now = time.monotonic()
            if use_cache and _SETTINGS_CACHE is not None:
                if now - _SETTINGS_CACHE_TIME < _SETTINGS_CACHE_TTL:
                    _SETTINGS_CACHE = _metadata_settings(_SETTINGS_CACHE)
                    return False, _SETTINGS_CACHE

            if not _SETTINGS_FETCH_IN_PROGRESS:
                _SETTINGS_FETCH_IN_PROGRESS = True
                return True, None

            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                # A bounded availability-preserving caller must never inherit an
                # unrelated, longer settings lookup already in progress.
                return False, _SETTINGS_LAST_RESULT or _strict_ssrf_fallback_settings()
            _SETTINGS_CONDITION.wait(timeout=remaining)


def _settings_session(netbox_session: "Api | None") -> "Api | None":
    """Keep default facade construction outside the metadata coordination lock."""
    if netbox_session is not None:
        return netbox_session
    from proxbox_api.app.netbox_session import get_raw_netbox_session

    try:
        return cast("Api | None", get_raw_netbox_session())
    except Exception:
        logger.debug("Could not get NetBox session for settings")
        return None


def _fetch_settings_with_deadline(
    netbox_session: "Api | None", *, deadline: float | None
) -> ProxboxSettingsDict | None:
    """Use the remaining absolute budget, including default-session construction."""
    if deadline is not None and deadline <= time.monotonic():
        return None
    netbox_session = _settings_session(netbox_session)
    if netbox_session is None:
        return None
    if deadline is None:
        return fetch_settings_from_netbox(netbox_session)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    return fetch_settings_from_netbox(netbox_session, request_timeout_seconds=remaining)


def _publish_settings_result(
    settings: ProxboxSettingsDict | None,
    *,
    fetched: bool,
    cache_fallback: bool,
    authorization_denied: bool = False,
    had_last_good: bool = False,
) -> None:
    """Release every single-flight waiter, including failed acquisition paths."""
    global _SETTINGS_CACHE, _SETTINGS_CACHE_TIME
    global _SETTINGS_FETCH_IN_PROGRESS, _SETTINGS_FETCH_GENERATION, _SETTINGS_LAST_RESULT
    global _SETTINGS_AUTHORIZATION_DENIED_WITHOUT_POLICY
    with _SETTINGS_CONDITION:
        if settings is not None:
            settings = _metadata_settings(settings)
            _SETTINGS_FETCH_GENERATION += 1
            if fetched:
                _SETTINGS_LAST_RESULT = settings
                _SETTINGS_CACHE = settings
                _SETTINGS_CACHE_TIME = time.monotonic()
            elif cache_fallback:
                # Failed fetch: keep the last good result authoritative and let
                # waiters see this fallback only for a short retry window.
                _SETTINGS_CACHE = settings
                _SETTINGS_CACHE_TIME = time.monotonic() - (
                    _SETTINGS_CACHE_TTL - _SETTINGS_FAILURE_TTL
                )
        if fetched:
            _SETTINGS_AUTHORIZATION_DENIED_WITHOUT_POLICY = False
        elif authorization_denied:
            _SETTINGS_AUTHORIZATION_DENIED_WITHOUT_POLICY = not had_last_good
        _SETTINGS_FETCH_IN_PROGRESS = False
        _SETTINGS_CONDITION.notify_all()


def get_settings(
    netbox_session: "Api | None" = None,
    use_cache: bool = True,
    *,
    request_timeout_seconds: float | None = None,
    cache_fallback: bool = True,
) -> ProxboxSettingsDict:
    """Get plugin settings with a five-minute cache and one absolute caller budget."""
    override = getattr(_SETTINGS_THREAD_LOCAL, "override", None)
    if override is not None:
        return _metadata_settings(override)
    recursion_depth = getattr(_SETTINGS_THREAD_LOCAL, "fetch_depth", 0)
    if recursion_depth:
        # Facade construction can re-enter credential parsing on the same thread.
        with _SETTINGS_CONDITION:
            return _SETTINGS_LAST_RESULT or _strict_ssrf_fallback_settings()
    deadline = (
        None
        if request_timeout_seconds is None
        else time.monotonic() + max(request_timeout_seconds, 0.0)
    )
    owns_fetch, cached = _claim_settings_fetch(use_cache=use_cache, deadline=deadline)
    if not owns_fetch:
        assert cached is not None
        return cached
    _SETTINGS_THREAD_LOCAL.fetch_depth = recursion_depth + 1
    settings: ProxboxSettingsDict | None = None
    fetched: ProxboxSettingsDict | None = None
    authorization_denied = False
    had_last_good = False
    try:
        try:
            fetched = _fetch_settings_with_deadline(netbox_session, deadline=deadline)
        except SettingsAuthorizationError:
            authorization_denied = True
        if fetched is not None:
            settings = _metadata_settings(fetched)
        else:
            with _SETTINGS_CONDITION:
                last_good = _SETTINGS_LAST_RESULT
                prior_denial = _SETTINGS_AUTHORIZATION_DENIED_WITHOUT_POLICY
            had_last_good = last_good is not None
            settings = _metadata_settings(
                last_good
                if last_good is not None
                else (
                    _strict_ssrf_fallback_settings()
                    if authorization_denied or prior_denial
                    else get_default_settings()
                )
            )
    finally:
        delattr(_SETTINGS_THREAD_LOCAL, "fetch_depth")
        _publish_settings_result(
            settings,
            fetched=fetched is not None,
            cache_fallback=cache_fallback,
            authorization_denied=authorization_denied,
            had_last_good=had_last_good,
        )

    if settings is None:  # pragma: no cover - the fetch path either returns or raises
        return get_default_settings()
    return settings


def invalidate_settings_cache(*, clear_readiness: bool = False) -> None:
    """Invalidate cached settings while retaining observed authorization failure."""
    global _SETTINGS_CACHE, _SETTINGS_CACHE_TIME, _SETTINGS_LAST_RESULT
    global _SETTINGS_AUTHORIZATION_DENIED_WITHOUT_POLICY
    with _SETTINGS_CONDITION:
        _SETTINGS_CACHE = None
        _SETTINGS_CACHE_TIME = 0.0
        _SETTINGS_LAST_RESULT = None
        if clear_readiness:
            _SETTINGS_AUTHORIZATION_DENIED_WITHOUT_POLICY = False
