"""Direct REST helpers for NetBox resources that bypass schema-bound facade traversal."""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
import os
import random
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from netbox_sdk.client import ApiResponse
from pydantic import BaseModel

from proxbox_api.exception import ProxboxException
from proxbox_api.logger import logger
from proxbox_api.netbox_base_path import base_path_for_api, strip_base_path
from proxbox_api.netbox_sdk_helpers import to_dict
from proxbox_api.schemas.netbox.extras import TagSchema
from proxbox_api.utils.retry import (
    _is_connection_refused_error,
    _is_transient_netbox_error,
    _resolve_configured_netbox_timeout,
    describe_exception,
    is_netbox_connection_error,
    is_netbox_timeout_error,
)
from proxbox_api.utils.retry import (
    is_netbox_overwhelmed_error as _is_netbox_overwhelmed_error,
)

ReconcileStatus = Literal["created", "updated", "unchanged"]

# Exhaustive list traversal is the default contract for ``rest_list_async``.
# These deliberately generous ceilings guard against a broken or adversarial
# ``next`` chain consuming unbounded network requests or process memory.
NETBOX_REST_LIST_HARD_MAX_PAGES = 10_000
NETBOX_REST_LIST_HARD_MAX_RECORDS = 1_000_000


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    """Outcome of a drift-detecting reconcile call.

    ``status`` reports whether the call resulted in a POST (``"created"``),
    a PATCH (``"updated"``), or a no-op (``"unchanged"``) against NetBox.
    """

    record: "RestRecord"
    status: ReconcileStatus


class _UnsetExistingRecord:
    pass


_EXISTING_RECORD_UNSET = _UnsetExistingRecord()


@dataclass(frozen=True)
class NetBoxRestConfig:
    """Resolved configuration values used by netbox_rest helpers.

    Built lazily from `settings_client.get_settings()` with environment
    variable fallback. Refresh by calling `invalidate_netbox_rest_config()`
    after a settings change.
    """

    max_concurrent: int
    max_retries: int
    retry_delay: float

    @classmethod
    def from_runtime(cls) -> NetBoxRestConfig:
        from proxbox_api.settings_client import get_settings

        settings: dict[str, object] | None
        try:
            settings = get_settings()
        except Exception:
            settings = None

        max_concurrent = _resolve_int(
            settings,
            key="netbox_max_concurrent",
            env="PROXBOX_NETBOX_MAX_CONCURRENT",
            default=1,
            minimum=1,
        )
        max_retries = _resolve_int(
            settings,
            key="netbox_max_retries",
            env="PROXBOX_NETBOX_MAX_RETRIES",
            default=5,
            minimum=0,
        )
        retry_delay = _resolve_float(
            settings,
            key="netbox_retry_delay",
            env="PROXBOX_NETBOX_RETRY_DELAY",
            default=2.0,
            minimum=0.0,
        )
        return cls(
            max_concurrent=max_concurrent,
            max_retries=max_retries,
            retry_delay=retry_delay,
        )


def _resolve_int(
    settings: dict[str, object] | None,
    *,
    key: str,
    env: str,
    default: int,
    minimum: int,
) -> int:
    raw = os.environ.get(env, "").strip()
    if raw:
        try:
            return max(minimum, int(raw))
        except ValueError:
            pass
    if settings is not None:
        try:
            return max(minimum, int(settings.get(key, default)))
        except TypeError, ValueError:
            pass
    return default


def _resolve_float(
    settings: dict[str, object] | None,
    *,
    key: str,
    env: str,
    default: float,
    minimum: float,
) -> float:
    raw = os.environ.get(env, "").strip()
    if raw:
        try:
            return max(minimum, float(raw))
        except ValueError:
            pass
    if settings is not None:
        try:
            return max(minimum, float(settings.get(key, default)))
        except TypeError, ValueError:
            pass
    return default


_netbox_rest_config: NetBoxRestConfig | None = None


def get_netbox_rest_config() -> NetBoxRestConfig:
    """Return the cached NetBox REST config, building it lazily on first access."""
    global _netbox_rest_config
    if _netbox_rest_config is None:
        _netbox_rest_config = NetBoxRestConfig.from_runtime()
    return _netbox_rest_config


def invalidate_netbox_rest_config() -> None:
    """Drop the cached NetBox REST config so the next access rebuilds it from settings/env."""
    global _netbox_rest_config
    _netbox_rest_config = None


def _resolve_netbox_max_concurrent() -> int:
    return get_netbox_rest_config().max_concurrent


def _resolve_netbox_max_retries() -> int:
    return get_netbox_rest_config().max_retries


def _resolve_netbox_retry_delay() -> float:
    return get_netbox_rest_config().retry_delay


_netbox_request_semaphore: asyncio.Semaphore | None = None
_netbox_request_semaphore_loop_id: int | None = None
_netbox_get_cache: dict[tuple[int, str, str], tuple[float, int, list[dict[str, object]]]] = {}

_cache_metrics_hits: int = 0
_cache_metrics_misses: int = 0
_cache_metrics_invalidations: int = 0
_cache_metrics_evictions_ttl: int = 0
_cache_metrics_evictions_size: int = 0
_cache_metrics_evictions_bytes: int = 0


def _reset_netbox_globals() -> None:
    """Reset all module-level state. Call between tests to prevent cache and semaphore leaks."""
    global _netbox_request_semaphore, _netbox_request_semaphore_loop_id
    global _cache_metrics_hits, _cache_metrics_misses, _cache_metrics_invalidations
    global \
        _cache_metrics_evictions_ttl, \
        _cache_metrics_evictions_size, \
        _cache_metrics_evictions_bytes
    _netbox_request_semaphore = None
    _netbox_request_semaphore_loop_id = None
    _netbox_get_cache.clear()
    _cache_metrics_hits = 0
    _cache_metrics_misses = 0
    _cache_metrics_invalidations = 0
    _cache_metrics_evictions_ttl = 0
    _cache_metrics_evictions_size = 0
    _cache_metrics_evictions_bytes = 0
    invalidate_netbox_rest_config()


def get_cache_metrics() -> dict[str, object]:
    """Return current cache metrics for observability."""
    global _cache_metrics_hits, _cache_metrics_misses, _cache_metrics_invalidations
    global \
        _cache_metrics_evictions_ttl, \
        _cache_metrics_evictions_size, \
        _cache_metrics_evictions_bytes

    ttl = _resolve_get_cache_ttl_seconds()
    max_entries = _resolve_get_cache_max_entries()
    max_bytes = _resolve_get_cache_max_bytes()
    now = time.monotonic()

    oldest = 0.0
    current_bytes = 0
    if _netbox_get_cache:
        oldest = min(now - cached_at for cached_at, _, _ in _netbox_get_cache.values())
        current_bytes = sum(size_bytes for _, size_bytes, _ in _netbox_get_cache.values())

    return {
        "hits": _cache_metrics_hits,
        "misses": _cache_metrics_misses,
        "hit_rate": (
            round(_cache_metrics_hits / (_cache_metrics_hits + _cache_metrics_misses) * 100, 2)
            if (_cache_metrics_hits + _cache_metrics_misses) > 0
            else 0.0
        ),
        "invalidations": _cache_metrics_invalidations,
        "evictions_ttl": _cache_metrics_evictions_ttl,
        "evictions_size": _cache_metrics_evictions_size,
        "evictions_bytes": _cache_metrics_evictions_bytes,
        "current_entries": len(_netbox_get_cache),
        "current_bytes": current_bytes,
        "max_entries": max_entries,
        "max_bytes": max_bytes,
        "ttl_seconds": ttl,
        "oldest_entry_age_seconds": round(oldest, 2),
    }


def get_cache_prometheus_metrics() -> str:
    """Return cache metrics in Prometheus exposition format."""
    metrics = get_cache_metrics()
    lines = [
        "# HELP proxbox_cache_hits Total number of cache hits",
        "# TYPE proxbox_cache_hits counter",
        f"proxbox_cache_hits {metrics['hits']}",
        "# HELP proxbox_cache_misses Total number of cache misses",
        "# TYPE proxbox_cache_misses counter",
        f"proxbox_cache_misses {metrics['misses']}",
        "# HELP proxbox_cache_hit_rate Cache hit rate percentage",
        "# TYPE proxbox_cache_hit_rate gauge",
        f"proxbox_cache_hit_rate {metrics['hit_rate']}",
        "# HELP proxbox_cache_invalidations Total number of cache invalidations",
        "# TYPE proxbox_cache_invalidations counter",
        f"proxbox_cache_invalidations {metrics['invalidations']}",
        "# HELP proxbox_cache_evictions_ttl Total entries evicted due to TTL expiry",
        "# TYPE proxbox_cache_evictions_ttl counter",
        f"proxbox_cache_evictions_ttl {metrics['evictions_ttl']}",
        "# HELP proxbox_cache_evictions_size Total entries evicted due to entry count limit",
        "# TYPE proxbox_cache_evictions_size counter",
        f"proxbox_cache_evictions_size {metrics['evictions_size']}",
        "# HELP proxbox_cache_evictions_bytes Total bytes evicted due to size limit",
        "# TYPE proxbox_cache_evictions_bytes counter",
        f"proxbox_cache_evictions_bytes {metrics['evictions_bytes']}",
        "# HELP proxbox_cache_entries Current number of cached entries",
        "# TYPE proxbox_cache_entries gauge",
        f"proxbox_cache_entries {metrics['current_entries']}",
        "# HELP proxbox_cache_bytes Current cache size in bytes",
        "# TYPE proxbox_cache_bytes gauge",
        f"proxbox_cache_bytes {metrics['current_bytes']}",
        "# HELP proxbox_cache_max_entries Maximum cache entry count",
        "# TYPE proxbox_cache_max_entries gauge",
        f"proxbox_cache_max_entries {metrics['max_entries']}",
        "# HELP proxbox_cache_max_bytes Maximum cache size in bytes",
        "# TYPE proxbox_cache_max_bytes gauge",
        f"proxbox_cache_max_bytes {metrics['max_bytes']}",
        "# HELP proxbox_cache_ttl_seconds Cache TTL setting",
        "# TYPE proxbox_cache_ttl_seconds gauge",
        f"proxbox_cache_ttl_seconds {metrics['ttl_seconds']}",
        "# HELP proxbox_cache_oldest_age_seconds Age of oldest entry in cache",
        "# TYPE proxbox_cache_oldest_age_seconds gauge",
        f"proxbox_cache_oldest_age_seconds {metrics['oldest_entry_age_seconds']}",
    ]
    return "\n".join(lines) + "\n"


def _debug_cache_enabled() -> bool:
    """Check if debug cache logging is enabled."""
    from proxbox_api.runtime_settings import get_bool

    return get_bool(settings_key="debug_cache", env="PROXBOX_DEBUG_CACHE", default=False)


def _resolve_get_cache_ttl_seconds() -> float:
    """Resolve NetBox GET cache TTL — env var > plugin settings > default."""
    from proxbox_api.runtime_settings import get_float

    return get_float(
        settings_key="netbox_get_cache_ttl",
        env="PROXBOX_NETBOX_GET_CACHE_TTL",
        default=60.0,
        minimum=0.0,
    )


def _resolve_get_cache_max_entries() -> int:
    """Resolve NetBox GET cache max entries — env > settings > default."""
    from proxbox_api.runtime_settings import get_int

    return get_int(
        settings_key="netbox_get_cache_max_entries",
        env="PROXBOX_NETBOX_GET_CACHE_MAX_ENTRIES",
        default=4096,
        minimum=1,
    )


def _resolve_get_cache_max_bytes() -> int:
    """Resolve NetBox GET cache max bytes — env > settings > default."""
    from proxbox_api.runtime_settings import get_int

    return get_int(
        settings_key="netbox_get_cache_max_bytes",
        env="PROXBOX_NETBOX_GET_CACHE_MAX_BYTES",
        default=50 * 1024 * 1024,
        minimum=1024,
    )


def _calculate_cache_entry_size(records: list[dict[str, object]]) -> int:
    """Calculate approximate memory size of cache entry in bytes."""
    try:
        return len(json.dumps(records, default=str))
    except TypeError:
        return len(str(records))


def _serialize_query(query: dict[str, object] | None) -> str:
    if not query:
        return ""
    try:
        return json.dumps(query, sort_keys=True, default=str, separators=(",", ":"))
    except TypeError:
        # Fallback for non-JSON values while still keeping deterministic ordering.
        normalized = {key: str(value) for key, value in sorted(query.items())}
        return json.dumps(normalized, sort_keys=True, separators=(",", ":"))


_api_cache_tokens: weakref.WeakKeyDictionary[object, int] = weakref.WeakKeyDictionary()
_api_cache_token_counter = itertools.count(1)
_api_invalidation_generations: dict[int, int] = {}


def _api_token(api: object, *, create: bool = True) -> int | None:
    """Return a monotonic per-Api token that is never reused, unlike ``id()``.

    Returns ``None`` when the object cannot be tracked, in which case callers
    must neither read nor write the GET cache for it.
    """
    try:
        token = _api_cache_tokens.get(api)
        if token is None and create:
            token = next(_api_cache_token_counter)
            _api_cache_tokens[api] = token
    except TypeError:
        return None
    return token


def _get_cache_generation(api: object) -> int:
    token = _api_token(api, create=False)
    if token is None:
        return 0
    return _api_invalidation_generations.get(token, 0)


def _bump_get_cache_generation(api: object) -> None:
    token = _api_token(api)
    if token is not None:
        _api_invalidation_generations[token] = _api_invalidation_generations.get(token, 0) + 1


def purge_get_cache_for_api(api: object) -> int:
    """Drop every cached GET entry for one Api object (client closed or retired)."""
    token = _api_token(api, create=False)
    if token is None:
        return 0
    _bump_get_cache_generation(api)
    keys = [key for key in _netbox_get_cache if key[0] == token]
    for key in keys:
        _netbox_get_cache.pop(key, None)
    return len(keys)


def _cache_key(api: object, path: str, query: dict[str, object] | None) -> tuple[int, str, str]:
    token = _api_token(api)
    return (-1 if token is None else token, _normalize_path(path), _serialize_query(query))


def clear_rest_get_cache_for_path(nb: object, path: str) -> None:
    """Invalidate all in-memory GET cache entries for *path* (and its direct children)."""
    _invalidate_get_cache_for_path(_unwrap_api(nb), path)


def clear_rest_get_cache() -> None:
    """Clear the in-memory NetBox GET response cache."""
    global _cache_metrics_hits, _cache_metrics_misses, _cache_metrics_invalidations
    global \
        _cache_metrics_evictions_ttl, \
        _cache_metrics_evictions_size, \
        _cache_metrics_evictions_bytes
    _netbox_get_cache.clear()
    _cache_metrics_hits = 0
    _cache_metrics_misses = 0
    _cache_metrics_invalidations = 0
    _cache_metrics_evictions_ttl = 0
    _cache_metrics_evictions_size = 0
    _cache_metrics_evictions_bytes = 0


def _prune_get_cache(now: float, counting: bool = True) -> None:
    global \
        _cache_metrics_evictions_ttl, \
        _cache_metrics_evictions_size, \
        _cache_metrics_evictions_bytes
    ttl = _resolve_get_cache_ttl_seconds()
    if ttl <= 0:
        _netbox_get_cache.clear()
        return

    expired_keys = [
        key for key, (cached_at, _, _) in _netbox_get_cache.items() if (now - cached_at) >= ttl
    ]
    for key in expired_keys:
        _netbox_get_cache.pop(key, None)

    max_entries = _resolve_get_cache_max_entries()
    max_bytes = _resolve_get_cache_max_bytes()

    current_bytes = sum(size_bytes for _, size_bytes, _ in _netbox_get_cache.values())
    entries_to_evict = max(0, len(_netbox_get_cache) - max_entries)
    bytes_to_evict = max(0, current_bytes - max_bytes)

    if entries_to_evict > 0 or bytes_to_evict > 0:
        sorted_entries = sorted(_netbox_get_cache.items(), key=lambda item: item[1][0])
        evicted_entries = 0
        evicted_bytes = 0

        for key, (_, size_bytes, _) in sorted_entries:
            if entries_to_evict > 0 and evicted_entries < entries_to_evict:
                _netbox_get_cache.pop(key, None)
                evicted_entries += 1
                if counting:
                    _cache_metrics_evictions_size += 1
            elif bytes_to_evict > 0 and evicted_bytes < bytes_to_evict:
                _netbox_get_cache.pop(key, None)
                evicted_bytes += size_bytes
                if counting:
                    _cache_metrics_evictions_size += 1
                    _cache_metrics_evictions_bytes += size_bytes
            else:
                break

        if counting and bytes_to_evict > evicted_bytes:
            _cache_metrics_evictions_bytes += evicted_bytes


def _read_get_cache(
    api: object,
    path: str,
    query: dict[str, object] | None,
) -> list[dict[str, object]] | None:
    global _cache_metrics_hits, _cache_metrics_misses
    now = time.monotonic()
    _prune_get_cache(now, counting=False)

    ttl = _resolve_get_cache_ttl_seconds()
    if ttl <= 0:
        if _debug_cache_enabled():
            logger.debug("Cache DISABLED: TTL=%s path=%s query=%s", ttl, path, query)
        return None

    if _api_token(api) is None:
        return None
    cache_key = _cache_key(api, path, query)
    entry = _netbox_get_cache.get(cache_key)
    if entry is None:
        _cache_metrics_misses += 1
        if _debug_cache_enabled():
            logger.debug("Cache MISS: path=%s query=%s", path, query)
        return None
    cached_at, size_bytes, records = entry
    if (now - cached_at) >= ttl:
        _netbox_get_cache.pop(cache_key, None)
        _cache_metrics_misses += 1
        if _debug_cache_enabled():
            logger.debug("Cache EXPIRED: path=%s query=%s age=%s", path, query, now - cached_at)
        return None
    _cache_metrics_hits += 1
    if _debug_cache_enabled():
        logger.debug("Cache HIT: path=%s query=%s", path, query)
    return copy.deepcopy(records)


def _write_get_cache(
    api: object,
    path: str,
    query: dict[str, object] | None,
    records: list[dict[str, object]],
) -> None:
    global \
        _cache_metrics_evictions_ttl, \
        _cache_metrics_evictions_size, \
        _cache_metrics_evictions_bytes
    now = time.monotonic()
    ttl = _resolve_get_cache_ttl_seconds()
    if ttl <= 0 or _api_token(api) is None:
        return

    entry_size = _calculate_cache_entry_size(records)
    max_bytes = _resolve_get_cache_max_bytes()

    expired_keys = [
        key for key, (cached_at, _, _) in _netbox_get_cache.items() if (now - cached_at) >= ttl
    ]
    for key in expired_keys:
        _netbox_get_cache.pop(key, None)
    if expired_keys:
        _cache_metrics_evictions_ttl += len(expired_keys)

    max_entries = _resolve_get_cache_max_entries()
    current_bytes = sum(size_bytes for _, size_bytes, _ in _netbox_get_cache.values())

    while len(_netbox_get_cache) >= max_entries or (current_bytes + entry_size) > max_bytes:
        if not _netbox_get_cache:
            break
        oldest_key = min(_netbox_get_cache.items(), key=lambda item: item[1][0])[0]
        evicted_size = _netbox_get_cache.pop(oldest_key, (0, 0, []))[1]
        current_bytes -= evicted_size
        _cache_metrics_evictions_size += 1
        _cache_metrics_evictions_bytes += evicted_size

    _netbox_get_cache[_cache_key(api, path, query)] = (
        now,
        entry_size,
        copy.deepcopy(records),
    )


def _is_detail_path(path: str) -> bool:
    """Check if a path is a detail endpoint (ends with numeric ID)."""
    segments = path.strip("/").split("/")
    return len(segments) > 0 and segments[-1].isdigit()


def _extract_list_path(detail_path: str) -> str:
    """Extract list path from a detail path."""
    normalized = _normalize_path(detail_path)
    segments = normalized.strip("/").split("/")
    if segments and segments[-1].isdigit():
        return "/" + "/".join(segments[:-1]) + "/"
    return normalized


def _invalidate_get_cache_for_path(api: object, path: str) -> None:
    """Invalidate cache entries for an exact path, its parent list, and direct children."""
    global _cache_metrics_invalidations
    normalized = _normalize_path(path)
    _bump_get_cache_generation(api)
    api_id = _api_token(api)
    if api_id is None:
        return
    is_detail = _is_detail_path(normalized)
    list_path = _extract_list_path(normalized) if is_detail else normalized

    to_remove = []
    for key in _netbox_get_cache:
        if key[0] != api_id:
            continue
        cached_path = key[1]

        if cached_path == normalized:
            to_remove.append(key)
            continue

        if is_detail and cached_path == list_path:
            to_remove.append(key)
            continue

        if not is_detail and cached_path.startswith(normalized):
            remainder = cached_path[len(normalized) :].strip("/")
            if remainder and "/" not in remainder and remainder.isdigit():
                to_remove.append(key)

    for key in to_remove:
        _netbox_get_cache.pop(key, None)
    _cache_metrics_invalidations += len(to_remove)

    if _debug_cache_enabled():
        logger.debug("Cache INVALIDATE: %d entries for path=%s", len(to_remove), path)


def _invalidate_get_cache_for_record(
    api: object, list_path: str, record: dict[str, object]
) -> None:
    """Invalidate cache for list endpoint, detail endpoint from URL, and detail endpoint from ID."""
    _invalidate_get_cache_for_path(api, list_path)
    record_url = record.get("url")
    if isinstance(record_url, str):
        parsed = urlsplit(record_url)
        if parsed.path:
            _invalidate_get_cache_for_path(
                api, strip_base_path(parsed.path, base_path_for_api(api))
            )
    record_id = record.get("id")
    if record_id is not None:
        _invalidate_get_cache_for_path(api, _detail_path(list_path, record_id))


# A single NetBox request slower than this is logged, so an operator can tell a
# slow NetBox apart from slow Proxbox processing without enabling DEBUG tracing.
SLOW_NETBOX_REQUEST_SECONDS = 5.0

_request_timing_count = 0
_request_timing_seconds = 0.0
_request_timing_slow = 0


def get_request_timing_totals() -> tuple[int, float, int]:
    """Return process-wide ``(requests, total seconds, slow requests)`` sent to NetBox."""
    return _request_timing_count, _request_timing_seconds, _request_timing_slow


def _record_request_timing(method: object, path: object, elapsed: float) -> None:
    global _request_timing_count, _request_timing_seconds, _request_timing_slow

    _request_timing_count += 1
    _request_timing_seconds += elapsed
    if elapsed < SLOW_NETBOX_REQUEST_SECONDS:
        return
    _request_timing_slow += 1
    # Log the path only: query values can carry names and are not needed here.
    logger.warning(
        "Slow NetBox request: %s %s took %.1fs",
        method,
        urlsplit(str(path)).path,
        elapsed,
    )


async def _timed_client_request(api: object, method: str, path: str, **kwargs: object) -> object:
    """Send one NetBox request and record how long NetBox took to answer."""
    started = time.perf_counter()
    try:
        return await api.client.request(method, path, **kwargs)
    finally:
        _record_request_timing(method, path, time.perf_counter() - started)


def _get_netbox_semaphore() -> asyncio.Semaphore:
    """Get or create the global NetBox request semaphore."""
    global _netbox_request_semaphore, _netbox_request_semaphore_loop_id

    current_loop = asyncio.get_running_loop()
    current_loop_id = id(current_loop)
    if _netbox_request_semaphore is None or _netbox_request_semaphore_loop_id != current_loop_id:
        _netbox_request_semaphore = asyncio.Semaphore(_resolve_netbox_max_concurrent())
        _netbox_request_semaphore_loop_id = current_loop_id
    return _netbox_request_semaphore


def configure_netbox_concurrency(value: int) -> None:
    """Override the global NetBox semaphore concurrency limit.

    Call this before serving requests (e.g. from bootstrap) to apply a
    value read from ProxboxPluginSettings instead of relying solely on
    the PROXBOX_NETBOX_MAX_CONCURRENT environment variable.
    """
    global _netbox_request_semaphore
    _netbox_request_semaphore = asyncio.Semaphore(max(1, value))


def _unwrap_api(nb: object) -> object:
    return nb


def _normalize_path(path: str) -> str:
    normalized = path.strip()
    if not normalized.startswith("/"):
        normalized = f"/{normalized}"
    if not normalized.endswith("/"):
        normalized = f"{normalized}/"
    return normalized


def _detail_path(list_path: str, record_id: object) -> str:
    list_path = _normalize_path(list_path)
    return f"{list_path}{record_id}/"


def _preserved_upstream_status(status: int) -> int | None:
    if status >= 500 or status in {404, 409, 501}:
        return status
    return None


def _error_response_detail(response: ApiResponse) -> str:
    detail = response.text
    try:
        payload = response.json()
    except json.JSONDecodeError:
        logger.debug(
            "NetBox error response body was not JSON (status=%s)",
            response.status,
            exc_info=True,
        )
        return detail
    if isinstance(payload, dict):
        message = str(payload.get("detail") or payload.get("message") or detail)
        code = payload.get("code")
        if code is not None and str(code) not in message:
            return f"{message} ({code})"
        return message
    if not isinstance(payload, list):
        return detail
    parts = []
    for i, item in enumerate(payload):
        if isinstance(item, dict) and item:
            parts.append(f"item[{i}]: {item}")
        elif item:
            parts.append(str(item))
    return "; ".join(parts) if parts else detail


def _extract_payload(response: ApiResponse) -> object:
    if response.status < 200 or response.status >= 300:
        detail = _error_response_detail(response)
        # Preserve real upstream server failures, explicit conflicts, and the
        # optional sidecar route-absent statuses. Other client-side 4xx keep
        # the default so existing validation/duplicate flows are unchanged.
        upstream_status = _preserved_upstream_status(response.status)
        raise ProxboxException(
            message="NetBox REST request failed",
            detail=detail,
            http_status_code=upstream_status,
        )
    if not response.text:
        return None
    try:
        return response.json()
    except (json.JSONDecodeError, ValueError) as exc:
        raise ProxboxException(
            message="NetBox returned non-JSON success response",
            detail=response.text[:500] if response.text else "(empty body)",
            python_exception=str(exc),
        ) from exc


_NETBOX_REACHABILITY_HINT = (
    "Verify that the NetBox URL stored on the proxbox-api NetBox endpoint is reachable "
    "from the proxbox-api host or container (network, DNS, firewall, TLS)."
)


def _transport_failure_exception(
    error: Exception, operation: str, error_str: str
) -> ProxboxException | None:
    """Map a NetBox transport failure to a ProxboxException with a real 5xx status.

    Returns ``None`` when ``error`` is not a transport failure. Timeouts become
    504 and connection failures 502 so the plugin classifies them as transient
    and retryable instead of a deterministic client-side 400.
    """
    if is_netbox_timeout_error(error):
        timeout_seconds = _resolve_configured_netbox_timeout()
        return ProxboxException(
            message=f"NetBox {operation} timed out",
            detail=(
                f"NetBox did not answer '{operation}' within the configured NetBox timeout "
                f"of {timeout_seconds:g}s ({error_str}). {_NETBOX_REACHABILITY_HINT} "
                "If NetBox is reachable but slow, raise PROXBOX_NETBOX_TIMEOUT "
                "(settings key 'netbox_timeout')."
            ),
            python_exception=error_str,
            http_status_code=504,
        )
    if is_netbox_connection_error(error):
        return ProxboxException(
            message=f"NetBox {operation} failed: NetBox is unreachable",
            detail=(
                f"Could not connect to NetBox for '{operation}' ({error_str}). "
                f"{_NETBOX_REACHABILITY_HINT}"
            ),
            python_exception=error_str,
            http_status_code=502,
        )
    return None


def _handle_netbox_error(error: Exception, operation: str) -> None:
    """Log and re-raise NetBox errors with better context."""
    error_str = describe_exception(error)
    is_transient = _is_transient_netbox_error(error)

    if is_transient:
        logger.warning(
            "Transient NetBox error during %s: %s",
            operation,
            error_str,
        )
    else:
        logger.error(
            "NetBox error during %s: %s",
            operation,
            error_str,
        )

    if isinstance(error, ProxboxException):
        raise

    if _is_netbox_overwhelmed_error(error):
        raise ProxboxException(
            message="NetBox is overwhelmed. Please retry in a few moments.",
            detail=f"{operation} failed: {error_str}",
            python_exception=error_str,
        ) from error

    transport_failure = _transport_failure_exception(error, operation, error_str)
    if transport_failure is not None:
        raise transport_failure from error

    raise ProxboxException(
        message=f"NetBox {operation} failed",
        detail=error_str,
        python_exception=error_str,
    ) from error


def _compute_retry_delay(base_delay: float, attempt: int, error: Exception) -> float:
    """Compute backoff delay with stronger throttling when NetBox is overloaded."""
    exponential_delay = base_delay * (2**attempt)
    if _is_connection_refused_error(error):
        exponential_delay = max(exponential_delay, 10.0)
    if _is_netbox_overwhelmed_error(error):
        # Aggressive backoff when DB pool is saturated - wait up to 30s
        exponential_delay = max(exponential_delay, 30.0)
    return exponential_delay + random.uniform(0, exponential_delay * 0.5)


def _is_duplicate_error(detail: object) -> bool:
    if isinstance(detail, dict):
        return any(_is_duplicate_error(value) for value in detail.values())
    if isinstance(detail, list):
        return any(_is_duplicate_error(value) for value in detail)
    text = str(detail).lower()
    # Keep these strictly to uniqueness/duplicate signatures. This helper is
    # shared by the generic rest_reconcile_async path, so an over-broad phrase
    # (e.g. "already in use") could swallow a genuine non-duplicate conflict as
    # a duplicate-success. DRF UniqueValidator -> "already exists"/"must be
    # unique"/"make a unique set"; Postgres IntegrityError -> "duplicate key
    # value"/"unique constraint".
    return (
        "already exists" in text
        or "must be unique" in text
        or "make a unique set" in text
        or "duplicate key value" in text
        or "unique constraint" in text
    )


def _candidate_reuse_lookups(
    lookup: dict[str, object],
    payload: dict[str, object],
) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    seen: set[tuple[tuple[str, object], ...]] = set()

    def _add(candidate: dict[str, object]) -> None:
        normalized = {key: value for key, value in candidate.items() if value not in (None, "")}
        if not normalized:
            return
        key = tuple(sorted(normalized.items()))
        if key in seen:
            return
        seen.add(key)
        candidates.append(normalized)

    _add(lookup)

    for field in ("slug", "name", "model"):
        value = payload.get(field)
        if value not in (None, ""):
            _add({field: value})

    if payload.get("name") not in (None, "") and payload.get("site") not in (None, ""):
        _add({"name": payload["name"], "site_id": payload["site"]})

    if payload.get("manufacturer") not in (None, "") and payload.get("model") not in (None, ""):
        _add({"manufacturer_id": payload["manufacturer"], "model": payload["model"]})

    return candidates


class RestRecord:
    """Minimal mutable record wrapper for direct NetBox REST resources."""

    def __init__(self, api: object, list_path: str, values: dict[str, object]) -> None:
        object.__setattr__(self, "_api", api)
        object.__setattr__(self, "_list_path", _normalize_path(list_path))
        object.__setattr__(self, "_data", dict(values))
        object.__setattr__(self, "_dirty_fields", set())

    @property
    def id(self) -> object:
        return self._data.get("id")

    @property
    def url(self) -> str | None:
        value = self._data.get("url")
        return value if isinstance(value, str) else None

    @property
    def _detail_path(self) -> str:
        if self.url:
            parsed = urlsplit(self.url)
            if parsed.path:
                return _normalize_path(strip_base_path(parsed.path, base_path_for_api(self._api)))
        if self.id is None:
            raise ProxboxException(message="Cannot resolve detail path for unsaved NetBox record")
        return _detail_path(self._list_path, self.id)

    def serialize(self) -> dict[str, object]:
        return dict(self._data)

    def dict(self) -> dict[str, object]:
        return self.serialize()

    @property
    def json(self) -> dict[str, object]:
        return self.serialize()

    def get(self, key: str, default: object = None) -> object:
        return self._data.get(key, default)

    def __getattr__(self, name: str) -> object:
        if name in self._data:
            return self._data[name]
        raise AttributeError(name)

    def __setattr__(self, name: str, value: object) -> None:
        if name in {"_api", "_list_path", "_data", "_dirty_fields"}:
            object.__setattr__(self, name, value)
        else:
            self._data[name] = value
            self._dirty_fields.add(name)

    async def save(self) -> RestRecord:
        payload = {
            field: self._data[field]
            for field in object.__getattribute__(self, "_dirty_fields")
            if field in self._data
        }
        if not payload:
            return self
        try:
            response = await _timed_client_request(
                self._api,
                "PATCH",
                self._detail_path,
                payload=payload,
            )
        except Exception as e:
            _handle_netbox_error(e, f"save record {self._detail_path}")
            raise  # Early return via exception

        try:
            response_payload = _extract_payload(response)
        except ProxboxException:
            raise
        except Exception as e:
            _handle_netbox_error(e, f"parse save record {self._detail_path}")
            raise  # Early return via exception

        if not isinstance(response_payload, dict):
            raise ProxboxException(message="NetBox returned invalid JSON for record update")
        _invalidate_get_cache_for_record(
            self._api,
            self._list_path,
            response_payload,
        )
        object.__setattr__(self, "_data", response_payload)
        object.__setattr__(self, "_dirty_fields", set())
        return self

    async def delete(self) -> bool:
        try:
            response = await _timed_client_request(
                self._api, "DELETE", self._detail_path, expect_json=False
            )
        except Exception as e:
            _handle_netbox_error(e, f"delete record {self._detail_path}")
            raise  # Early return via exception

        if response.status not in {200, 204}:
            raise ProxboxException(
                message="NetBox REST request failed",
                detail=response.text,
            )
        _invalidate_get_cache_for_path(self._api, self._list_path)
        _invalidate_get_cache_for_path(self._api, self._detail_path)
        return True


def _parse_next_link(next_url: object) -> tuple[str, dict[str, object]] | None:
    """Extract (path, query) from a NetBox pagination ``next`` URL.

    NetBox returns absolute URLs in ``next``; we only need the path+query so that
    we can re-issue the request through ``api.client`` with the existing base URL.
    """
    if not isinstance(next_url, str) or not next_url:
        return None
    from urllib.parse import parse_qsl, urlsplit

    parts = urlsplit(next_url)
    if not parts.path:
        return None
    query: dict[str, object] = {}
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        existing = query.get(key)
        if existing is None:
            query[key] = value
        elif isinstance(existing, list):
            existing.append(value)
        else:
            query[key] = [existing, value]
    return parts.path, query


def _pagination_record_signature(record: dict[str, object]) -> tuple[str, str]:
    """Return a stable identity used to prove that pagination is advancing."""

    record_id = record.get("id")
    if record_id not in (None, ""):
        return "id", str(record_id)
    try:
        serialized = json.dumps(record, sort_keys=True, separators=(",", ":"), default=str)
    except TypeError, ValueError:
        serialized = repr(sorted((str(key), repr(value)) for key, value in record.items()))
    return "record", serialized


def _pagination_protocol_error(path: str, detail: str) -> ProxboxException:
    return ProxboxException(
        message="NetBox returned invalid pagination data",
        detail=f"{detail} while listing {path}; refusing to return a partial collection.",
        http_status_code=502,
    )


def _pagination_offset(query: dict[str, object]) -> int | None:
    """Parse exactly one non-negative integer offset, if one is present."""

    if "offset" not in query:
        return None
    raw_offset = query["offset"]
    if isinstance(raw_offset, (list, tuple)):
        if len(raw_offset) != 1:
            return None
        raw_offset = raw_offset[0]
    if isinstance(raw_offset, bool):
        return None
    if isinstance(raw_offset, int):
        return raw_offset if raw_offset >= 0 else None
    if not isinstance(raw_offset, str) or not raw_offset.isascii() or not raw_offset.isdigit():
        return None
    return int(raw_offset)


def _validated_pagination_offset(
    path: str,
    query: dict[str, object],
    *,
    required: bool,
    label: str,
) -> int:
    """Return a trusted offset or reject an ambiguous pagination cursor."""

    if "offset" not in query:
        if required:
            raise _pagination_protocol_error(
                path,
                f"{label} did not contain exactly one non-negative integer offset",
            )
        return 0
    parsed = _pagination_offset(query)
    if parsed is None:
        raise _pagination_protocol_error(
            path,
            f"{label} did not contain exactly one non-negative integer offset",
        )
    return parsed


def _pagination_query_multimap(
    query: dict[str, object] | None,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Canonicalize filters while retaining repeated-value multiplicity."""

    normalized: list[tuple[str, tuple[str, ...]]] = []
    for raw_key, raw_value in (query or {}).items():
        key = str(raw_key)
        if key in {"limit", "offset"}:
            continue
        values = raw_value if isinstance(raw_value, (list, tuple)) else (raw_value,)
        normalized.append((key, tuple(sorted(str(value) for value in values))))
    return tuple(sorted(normalized))


def _pagination_count(path: str, payload: dict[str, object]) -> int:
    """Validate NetBox's total collection count without coercion."""

    count = payload.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise _pagination_protocol_error(
            path,
            "NetBox returned a paginated object without a non-negative integer count",
        )
    return count


def _reject_overlapping_page_records(
    path: str,
    page_results: list[dict[str, object]],
    seen_records: set[tuple[str, str]],
) -> None:
    """Fail when a page repeats a record; otherwise remember the page's records."""
    page_record_signatures = tuple(_pagination_record_signature(record) for record in page_results)
    if not page_record_signatures:
        return
    unique_page_signatures = set(page_record_signatures)
    if len(unique_page_signatures) != len(page_record_signatures) or (
        unique_page_signatures & seen_records
    ):
        raise ProxboxException(
            message="NetBox pagination did not advance",
            detail=(
                f"Overlapping record content while listing {path}; "
                "refusing to return a partial collection."
            ),
            http_status_code=502,
        )
    seen_records.update(unique_page_signatures)


def _reject_page_over_record_limits(
    path: str,
    record_count: int,
    max_records: int | None,
) -> None:
    """Fail when adding the page would pass the hard or the caller record limit."""
    if record_count > NETBOX_REST_LIST_HARD_MAX_RECORDS:
        raise _pagination_protocol_error(
            path,
            f"Pagination exceeded the hard record limit of {NETBOX_REST_LIST_HARD_MAX_RECORDS}",
        )

    if max_records is not None and record_count > max_records:
        raise _pagination_protocol_error(
            path,
            f"Pagination exceeded the explicit record limit of {max_records}",
        )


def _validated_next_page(
    path: str,
    nxt: tuple[str, dict[str, object]],
    *,
    expected_path: str,
    invariant_query: object,
    expected_next_offset: int,
    max_offset: int | None,
    max_records: int | None,
    aggregated_count: int,
    page_count: int,
) -> tuple[dict[str, object], int]:
    """Validate the ``next`` link of a non-final page; return its query and offset."""
    next_path, next_query = nxt
    if _normalize_path(next_path) != expected_path:
        raise _pagination_protocol_error(
            path,
            f"Pagination next link changed resource path to {next_path}",
        )
    if _pagination_query_multimap(next_query) != invariant_query:
        raise _pagination_protocol_error(
            path,
            "Pagination next link changed non-pagination query parameters",
        )
    next_offset = _validated_pagination_offset(
        path,
        next_query,
        required=True,
        label="Pagination next link",
    )
    if next_offset != expected_next_offset:
        raise _pagination_protocol_error(
            path,
            "NetBox pagination did not advance continuously: "
            f"next offset {next_offset}, expected {expected_next_offset}",
        )
    if max_offset is not None and next_offset > max_offset:
        raise _pagination_protocol_error(
            path,
            f"Pagination next offset {next_offset} exceeded the explicit maximum {max_offset}",
        )
    if max_records is not None and aggregated_count >= max_records:
        raise _pagination_protocol_error(
            path,
            f"Pagination reached the explicit record limit of {max_records} before the final page",
        )
    if aggregated_count >= NETBOX_REST_LIST_HARD_MAX_RECORDS:
        raise _pagination_protocol_error(
            path,
            "Pagination reached the hard record limit of "
            f"{NETBOX_REST_LIST_HARD_MAX_RECORDS} before the final page",
        )
    if page_count >= NETBOX_REST_LIST_HARD_MAX_PAGES:
        raise _pagination_protocol_error(
            path,
            f"Pagination reached the hard limit of {NETBOX_REST_LIST_HARD_MAX_PAGES} pages before the final page",
        )
    return next_query, next_offset


async def _request_list_page(
    api: object,
    path: str,
    page_path: str,
    page_query: dict[str, object] | None,
) -> tuple[
    list[dict[str, object]],
    tuple[str, dict[str, object]] | None,
    int | None,
]:
    """Request one list page and validate its pagination shape.

    Returns the page records, the parsed ``next`` link, and the reported count.
    """
    try:
        response = await _timed_client_request(api, "GET", page_path, query=page_query)
    except Exception as e:
        _handle_netbox_error(e, f"list {path}")
        raise

    try:
        payload = _extract_payload(response)
    except ProxboxException:
        raise
    except Exception as e:
        _handle_netbox_error(e, f"parse list {path}")
        raise

    if isinstance(payload, dict):
        if "results" not in payload:
            raise _pagination_protocol_error(
                path,
                "NetBox returned an object without a results field",
            )
        results = payload.get("results")
        next_link = payload.get("next")
        count: int | None = _pagination_count(path, payload)
    elif isinstance(payload, list):
        results = payload
        next_link = None
        count = None
    else:
        raise _pagination_protocol_error(
            path,
            "NetBox REST list response was not a JSON array/object",
        )
    if not isinstance(results, list):
        raise _pagination_protocol_error(
            path,
            "NetBox REST list response did not contain a results list",
        )

    parsed_next = _parse_next_link(next_link)
    if next_link is not None and parsed_next is None:
        raise _pagination_protocol_error(
            path,
            "NetBox returned a non-null invalid next link",
        )

    normalized_results: list[dict[str, object]] = []
    for item in results:
        normalized_item = item if isinstance(item, dict) else to_dict(item)
        if not isinstance(normalized_item, dict):
            raise _pagination_protocol_error(
                path,
                "NetBox returned a non-object item in results",
            )
        normalized_results.append(normalized_item)
    return normalized_results, parsed_next, count


async def _rest_list_traverse_async(
    nb: object,
    path: str,
    *,
    query: dict[str, object] | None = None,
    max_records: int | None = None,
    max_offset: int | None = None,
) -> list[RestRecord]:
    """Traverse one NetBox list safely, optionally stopping at a caller bound."""

    api = _unwrap_api(nb)
    semaphore = _get_netbox_semaphore()
    normalized_path = _normalize_path(path)
    initial_query = query or {}
    initial_offset = _validated_pagination_offset(
        path,
        initial_query,
        required=False,
        label="Initial query",
    )
    invariant_query = _pagination_query_multimap(query)
    if max_offset is not None and initial_offset > max_offset:
        raise _pagination_protocol_error(
            path,
            f"Initial offset {initial_offset} exceeded the explicit maximum {max_offset}",
        )

    cache_generation = _get_cache_generation(api)
    cached = _read_get_cache(api, normalized_path, query)
    if cached is not None:
        if max_records is not None and len(cached) > max_records:
            raise _pagination_protocol_error(
                path,
                f"Cached collection exceeded the explicit record limit of {max_records}",
            )
        return [RestRecord(api, normalized_path, item) for item in cached]

    max_retries = _resolve_netbox_max_retries()
    base_delay = _resolve_netbox_retry_delay()

    async def _fetch_page(
        page_path: str, page_query: dict[str, object] | None
    ) -> tuple[
        list[dict[str, object]],
        tuple[str, dict[str, object]] | None,
        int | None,
    ]:

        for attempt in range(max_retries + 1):
            async with semaphore:
                try:
                    return await _request_list_page(api, path, page_path, page_query)
                except Exception as e:
                    if attempt == max_retries or not _is_transient_netbox_error(e):
                        raise
                    delay = _compute_retry_delay(base_delay, attempt, e)
                    pressure_note = (
                        " (NetBox overwhelmed)" if _is_netbox_overwhelmed_error(e) else ""
                    )
                    logger.warning(
                        "NetBox request failed%s (attempt %s/%s), retrying in %ss: %s",
                        pressure_note,
                        attempt + 1,
                        max_retries + 1,
                        delay,
                        str(e)[:200],
                    )
            await asyncio.sleep(delay)
        return await _request_list_page(api, path, page_path, page_query)

    aggregated: list[dict[str, object]] = []
    current_path: str = normalized_path
    current_query: dict[str, object] | None = query
    seen_pages: set[tuple[str, str]] = set()
    seen_records: set[tuple[str, str]] = set()
    page_count = 0
    expected_count: int | None = None
    response_is_paginated: bool | None = None
    current_offset = initial_offset
    exhausted = False
    while True:
        if page_count >= NETBOX_REST_LIST_HARD_MAX_PAGES:
            raise _pagination_protocol_error(
                path,
                f"Pagination exceeded the hard limit of {NETBOX_REST_LIST_HARD_MAX_PAGES} pages",
            )

        page_results, nxt, returned_count = await _fetch_page(current_path, current_query)
        page_count += 1
        page_is_paginated = returned_count is not None
        if response_is_paginated is None:
            response_is_paginated = page_is_paginated
            expected_count = returned_count
        elif page_is_paginated != response_is_paginated:
            raise _pagination_protocol_error(
                path,
                "NetBox changed pagination response shape between pages",
            )
        elif returned_count != expected_count:
            raise _pagination_protocol_error(
                path,
                f"NetBox changed pagination count from {expected_count} to {returned_count}",
            )
        if (
            expected_count is not None
            and page_results
            and current_offset + len(page_results) > expected_count
        ):
            raise _pagination_protocol_error(
                path,
                "Page results extended beyond the declared pagination count",
            )
        _reject_overlapping_page_records(path, page_results, seen_records)
        _reject_page_over_record_limits(
            path,
            len(aggregated) + len(page_results),
            max_records,
        )
        aggregated.extend(page_results)

        if nxt is None:
            if expected_count is not None:
                expected_result_count = max(expected_count - initial_offset, 0)
                if len(aggregated) != expected_result_count:
                    raise _pagination_protocol_error(
                        path,
                        "Final aggregate length "
                        f"{len(aggregated)} did not match the declared count "
                        f"{expected_count} from initial offset {initial_offset}",
                    )
            exhausted = True
            break
        if not page_results:
            raise ProxboxException(
                message="NetBox pagination did not advance",
                detail=(
                    f"NetBox returned an empty page with a next link while listing {path}; "
                    "refusing to return a partial collection."
                ),
                http_status_code=502,
            )
        next_query, next_offset = _validated_next_page(
            path,
            nxt,
            expected_path=f"{base_path_for_api(api)}{normalized_path}",
            invariant_query=invariant_query,
            expected_next_offset=current_offset + len(page_results),
            max_offset=max_offset,
            max_records=max_records,
            aggregated_count=len(aggregated),
            page_count=page_count,
        )

        page_signature = (normalized_path, _serialize_query(next_query))
        if page_signature in seen_pages:
            raise ProxboxException(
                message="NetBox pagination did not advance",
                detail=(
                    f"NetBox produced a repeated next link while listing {path}; "
                    "refusing to return a partial collection."
                ),
                http_status_code=502,
            )
        seen_pages.add(page_signature)
        current_path, current_query = normalized_path, next_query
        current_offset = next_offset

    if exhausted and _get_cache_generation(api) == cache_generation:
        # A concurrent write invalidated this path while pages were in flight;
        # caching the pre-write snapshot would serve stale rows.
        _write_get_cache(api, normalized_path, query, aggregated)
    return [RestRecord(api, normalized_path, item) for item in aggregated]


async def rest_list_async(
    nb: object,
    path: str,
    *,
    query: dict[str, object] | None = None,
) -> list[RestRecord]:
    """Return an exhaustively traversed NetBox list within hard safety bounds."""

    return await _rest_list_traverse_async(nb, path, query=query)


async def rest_first_async(
    nb: object,
    path: str,
    *,
    query: dict[str, object] | None = None,
) -> RestRecord | None:
    records = await rest_list_async(nb, path, query=query)
    if not records:
        return None
    return records[0]


_PROBE_MAX_RESPONSE_BYTES = 1_048_576


@dataclass(frozen=True)
class RestProbe:
    """HTTP status and content type of one uncached, non-redirecting GET."""

    status: int
    content_type: str


async def rest_probe_async(nb: object, path: str) -> RestProbe:
    """GET ``path`` once and report its status and content type.

    Unlike the other helpers, an HTTP error status is a result rather than an
    exception, so a caller can detect a route that does not exist. The request
    bypasses the client cache, never follows a redirect, and bounds the body it
    reads, so a capability decision always uses a current answer from the exact
    URL. Transport failures and an oversized body still raise. Nothing is retried.
    """
    api = _unwrap_api(nb)
    async with _get_netbox_semaphore():
        response = await api.client.request_bounded(
            "GET", _normalize_path(path), max_response_bytes=_PROBE_MAX_RESPONSE_BYTES
        )
    content_type = next(
        (str(value) for key, value in response.headers.items() if key.lower() == "content-type"),
        "",
    )
    return RestProbe(status=response.status, content_type=content_type)


async def rest_get_fresh_json(
    nb: object, path: str, *, query: dict[str, object] | None = None
) -> object:
    """GET ``path`` once without any cache or redirect and return the parsed JSON body.

    Use it when a decision must rest on current NetBox state: the backend GET
    cache and the SDK client cache are both bypassed, and the body is bounded.
    A non-2xx status, a non-JSON body, an oversized body, or a transport failure
    raises.
    """
    api = _unwrap_api(nb)
    async with _get_netbox_semaphore():
        response = await api.client.request_bounded(
            "GET",
            _normalize_path(path),
            query=query,
            max_response_bytes=_PROBE_MAX_RESPONSE_BYTES,
        )
    return _extract_payload(response)


async def rest_options_async(nb: object, path: str) -> object:
    """Return bounded DRF metadata for one exact NetBox route."""
    api = _unwrap_api(nb)
    async with _get_netbox_semaphore():
        response = await api.client.request_bounded(
            "OPTIONS",
            _normalize_path(path),
            max_response_bytes=_PROBE_MAX_RESPONSE_BYTES,
        )
    return _extract_payload(response)


async def rest_create_async(
    nb: object,
    path: str,
    payload: dict[str, object],
    *,
    lookup: dict[str, object] | None = None,
) -> RestRecord:
    """POST a record to NetBox with idempotency-aware retries.

    NetBox does not honor a generic idempotency-key header. To avoid creating
    duplicate records when the response of a successful POST is lost (server
    disconnect after write, response timeout), the caller can pass ``lookup`` —
    a dict of fields that uniquely identify the record. Before each retry
    attempt, we GET-by-lookup; if the prior attempt landed, we return that
    record instead of POSTing again.

    When no lookup is provided we retry only on errors that clearly indicate
    the request never reached NetBox (e.g. connection refused). Generic
    transient errors (server disconnect, timeout) are NOT retried for
    POST without a lookup, since we cannot tell whether the record was
    created.
    """
    api = _unwrap_api(nb)
    semaphore = _get_netbox_semaphore()
    normalized_path = _normalize_path(path)

    async def _do_request() -> RestRecord:
        try:
            response = await _timed_client_request(api, "POST", normalized_path, payload=payload)
        except Exception as e:
            _handle_netbox_error(e, f"create {path}")
            raise  # Early return via exception

        try:
            body = _extract_payload(response)
        except ProxboxException:
            raise
        except Exception as e:
            _handle_netbox_error(e, f"parse create {path}")
            raise  # Early return via exception

        if not isinstance(body, dict):
            raise ProxboxException(message="NetBox REST create response was not a JSON object")
        _invalidate_get_cache_for_record(api, normalized_path, body)
        return RestRecord(api, normalized_path, body)

    async def _is_already_created() -> RestRecord | None:
        if not lookup:
            return None
        # The lost-response POST may have landed after a cached empty lookup.
        _invalidate_get_cache_for_path(api, normalized_path)
        try:
            return await rest_first_async(nb, path, query={**lookup, "limit": 2})
        except Exception:  # noqa: BLE001
            return None

    max_retries = _resolve_netbox_max_retries()
    base_delay = _resolve_netbox_retry_delay()

    for attempt in range(max_retries + 1):
        if attempt > 0:
            existing = await _is_already_created()
            if existing is not None:
                logger.info(
                    "NetBox create %s succeeded on a prior attempt; resolving via lookup", path
                )
                return existing

        async with semaphore:
            try:
                return await _do_request()
            except Exception as e:
                is_safe_retry = lookup is not None and _is_transient_netbox_error(e)
                if not is_safe_retry:
                    is_safe_retry = _is_connection_refused_error(e)
                if attempt == max_retries or not is_safe_retry:
                    raise
                delay = _compute_retry_delay(base_delay, attempt, e)
                pressure_note = " (NetBox overwhelmed)" if _is_netbox_overwhelmed_error(e) else ""
                logger.warning(
                    "NetBox create failed%s (attempt %s/%s), retrying in %ss: %s",
                    pressure_note,
                    attempt + 1,
                    max_retries + 1,
                    delay,
                    str(e)[:200],
                )
        await asyncio.sleep(delay)

    # Should not reach here
    return await _do_request()


async def rest_ensure_async(
    nb: object,
    path: str,
    *,
    lookup: dict[str, object],
    payload: dict[str, object],
) -> RestRecord:
    for candidate in _candidate_reuse_lookups(lookup, payload):
        existing = await rest_first_async(
            nb,
            path,
            query={**candidate, "limit": 2},
        )
        if existing:
            return existing
    try:
        return await rest_create_async(nb, path, payload, lookup=lookup)
    except ProxboxException as error:
        if _is_duplicate_error(error.detail):
            for candidate in _candidate_reuse_lookups(lookup, payload):
                retry = await rest_first_async(
                    nb,
                    path,
                    query={**candidate, "limit": 2},
                )
                if retry:
                    return retry
        raise


async def _rest_reconcile_async_impl(  # noqa: C901
    nb: object,
    path: str,
    *,
    lookup: dict[str, object],
    payload: dict[str, object],
    schema: type[BaseModel] | type[dict],
    current_normalizer: Callable[[dict[str, object]], dict[str, object]],
    patchable_fields: set[str] | frozenset[str] | None = None,
    nullable_fields: set[str] | frozenset[str] | None = None,
    strict_lookup: bool = False,
    lookup_query_field_map: dict[str, str] | None = None,
    existing_record: RestRecord | None | _UnsetExistingRecord = _EXISTING_RECORD_UNSET,
) -> tuple[RestRecord, ReconcileStatus]:
    """Internal: reconcile and return ``(record, status)``.

    Public callers should use :func:`rest_reconcile_async` (record only,
    back-compat) or :func:`rest_reconcile_async_with_status` (record + status).
    """
    api = _unwrap_api(nb)
    normalized_path = _normalize_path(path)
    supports_model_validation = hasattr(schema, "model_validate") and hasattr(schema, "model_dump")

    if supports_model_validation:
        desired_model = schema.model_validate(payload)
        desired_payload = desired_model.model_dump(exclude_none=True, by_alias=True)
    else:
        desired_payload = {key: value for key, value in payload.items() if value is not None}

    async def _find_existing() -> RestRecord | None:
        candidates = (
            [lookup] if strict_lookup else _candidate_reuse_lookups(lookup, desired_payload)
        )
        for candidate in candidates:
            if lookup_query_field_map:
                query_candidate = {
                    lookup_query_field_map.get(k, k): v for k, v in candidate.items()
                }
            else:
                query_candidate = candidate
            try:
                existing_record = await rest_first_async(
                    nb, path, query={**query_candidate, "limit": 2}
                )
            except ProxboxException as exc:
                # NetBox 4.5.x returns HTTP 400 when filtering by a FK value that
                # does not exist in the database (e.g. virtual_machine=<id> when
                # that VM was removed). NetBox 4.6.x returns an empty queryset.
                # Treat this as "not found" to match 4.6.x behaviour.
                detail = getattr(exc, "detail", str(exc))
                if "Select a valid choice" in str(detail):
                    logger.debug(
                        "_find_existing: treating 400 filterset error as not-found for %s: %s",
                        path,
                        exc,
                    )
                    return None
                raise
            if existing_record:
                return existing_record
        return None

    async def _scan_existing() -> RestRecord | None:
        """Walk paginated list results — demo NetBox can have >>200 rows so the first page may miss a match."""
        candidates = (
            [lookup] if strict_lookup else _candidate_reuse_lookups(lookup, desired_payload)
        )
        page_size = 200
        max_offset = 10_000
        records = await rest_list_paginated_async(
            nb,
            path,
            base_query={"offset": 0},
            page_size=page_size,
            max_offset=max_offset,
        )
        for record in records:
            try:
                current_normalized = current_normalizer(record.serialize())
                if supports_model_validation:
                    current_model = schema.model_validate(current_normalized)
                    current_payload = current_model.model_dump(exclude_none=True, by_alias=True)
                else:
                    current_payload = {
                        key: value
                        for key, value in dict(current_normalized or {}).items()
                        if value is not None
                    }
            except Exception:
                logger.debug(
                    "Skipping NetBox record during reconcile scan (validation failed)",
                    exc_info=True,
                )
                continue
            for candidate in candidates:
                if all(current_payload.get(key) == value for key, value in candidate.items()):
                    return record
        return None

    async def _reconcile(existing_record: RestRecord) -> tuple[RestRecord, ReconcileStatus]:
        current_normalized = current_normalizer(existing_record.serialize())
        if supports_model_validation:
            current_model = schema.model_validate(current_normalized)
            current_payload = current_model.model_dump(exclude_none=True, by_alias=True)
        else:
            current_payload = {
                key: value
                for key, value in dict(current_normalized or {}).items()
                if value is not None
            }

        patch_payload = {
            key: value
            for key, value in desired_payload.items()
            if current_payload.get(key) != value
        }
        # Explicitly null out stale non-null fields that the desired payload no longer carries.
        if nullable_fields:
            for field in nullable_fields:
                if current_payload.get(field) is not None and field not in desired_payload:
                    patch_payload[field] = None
        if patchable_fields is not None:
            allowed = {str(field) for field in patchable_fields}
            patch_payload = {key: value for key, value in patch_payload.items() if key in allowed}
        if patch_payload:
            for field, value in patch_payload.items():
                setattr(existing_record, field, value)
            await existing_record.save()
            return existing_record, "updated"
        return existing_record, "unchanged"

    if existing_record is _EXISTING_RECORD_UNSET:
        existing = await _find_existing()
    else:
        existing = existing_record
    if existing is None:
        try:
            created = await rest_create_async(nb, path, desired_payload)
            return created, "created"
        except ProxboxException as exc:
            # NetBox already confirmed that the row exists. Give the API a
            # short window to make the row visible to list/filter reads before
            # treating the duplicate as an idempotent no-op.
            if not _is_duplicate_error(getattr(exc, "detail", str(exc))):
                raise
            duplicate_refetch_attempts = 3
            for duplicate_refetch_attempt in range(duplicate_refetch_attempts):
                _invalidate_get_cache_for_path(api, normalized_path)
                existing = await _find_existing()
                if existing is None:
                    existing = await _scan_existing()
                if existing is not None:
                    return await _reconcile(existing)
                if duplicate_refetch_attempt < duplicate_refetch_attempts - 1:
                    await asyncio.sleep(0.1 * (duplicate_refetch_attempt + 1))
            logger.warning(
                "NetBox reported duplicate for %s with lookup %s, but the row "
                "could not be re-fetched after %s attempt(s); treating it as "
                "already present for this reconcile pass.",
                path,
                lookup,
                duplicate_refetch_attempts,
            )
            return RestRecord(api, normalized_path, desired_payload), "unchanged"

    return await _reconcile(existing)


async def rest_reconcile_async(
    nb: object,
    path: str,
    *,
    lookup: dict[str, object],
    payload: dict[str, object],
    schema: type[BaseModel] | type[dict],
    current_normalizer: Callable[[dict[str, object]], dict[str, object]],
    patchable_fields: set[str] | frozenset[str] | None = None,
    nullable_fields: set[str] | frozenset[str] | None = None,
    strict_lookup: bool = False,
    lookup_query_field_map: dict[str, str] | None = None,
    existing_record: RestRecord | None | _UnsetExistingRecord = _EXISTING_RECORD_UNSET,
) -> RestRecord:
    """Reconcile a NetBox record with the desired payload.

    Returns only the resulting record. Call
    :func:`rest_reconcile_async_with_status` when the caller needs to know
    whether the operation was a create, update, or no-op.

    Args:
        strict_lookup: When True, only the exact ``lookup`` dict is used to find
            an existing record.  The fallback candidates generated by
            ``_candidate_reuse_lookups`` (e.g. name-only) are skipped.  Use this
            for object types whose natural key is only unique within a parent
            scope (e.g. VMInterface names are unique per VM, not globally).
        nullable_fields: Field names that should be explicitly set to ``None``
            during a PATCH if the current record has a non-null value and the
            normalized desired payload no longer carries the field. Use this to
            clear stale FK or choice values that are no longer managed by this
            sync path (for example, a VMInterface ``bridge`` FK after bridge
            ownership moves to the typed sync-state sidecar).
        lookup_query_field_map: Optional mapping of payload field names to the
            corresponding NetBox filter query parameter names used in GET requests.
            For example ``{"virtual_machine": "virtual_machine_id"}`` maps the
            integer FK field ``virtual_machine`` in the payload to the
            ``virtual_machine_id`` query parameter that NetBox uses for integer-ID
            filtering.  Only applies to the ``_find_existing`` GET query; the
            payload keys used for CREATE/PATCH are not affected.
    """
    record, _ = await _rest_reconcile_async_impl(
        nb,
        path,
        lookup=lookup,
        payload=payload,
        schema=schema,
        current_normalizer=current_normalizer,
        patchable_fields=patchable_fields,
        nullable_fields=nullable_fields,
        strict_lookup=strict_lookup,
        lookup_query_field_map=lookup_query_field_map,
        existing_record=existing_record,
    )
    return record


async def rest_reconcile_async_with_status(
    nb: object,
    path: str,
    *,
    lookup: dict[str, object],
    payload: dict[str, object],
    schema: type[BaseModel] | type[dict],
    current_normalizer: Callable[[dict[str, object]], dict[str, object]],
    patchable_fields: set[str] | frozenset[str] | None = None,
    nullable_fields: set[str] | frozenset[str] | None = None,
    strict_lookup: bool = False,
    lookup_query_field_map: dict[str, str] | None = None,
    existing_record: RestRecord | None | _UnsetExistingRecord = _EXISTING_RECORD_UNSET,
) -> ReconcileResult:
    """Reconcile a NetBox record and report ``created`` / ``updated`` / ``unchanged``.

    Drift-detecting wrapper around :func:`rest_reconcile_async` that exposes the
    operation outcome so callers can surface per-resource counters in SSE
    summaries and assert idempotency in tests.
    """
    record, status = await _rest_reconcile_async_impl(
        nb,
        path,
        lookup=lookup,
        payload=payload,
        schema=schema,
        current_normalizer=current_normalizer,
        patchable_fields=patchable_fields,
        nullable_fields=nullable_fields,
        strict_lookup=strict_lookup,
        lookup_query_field_map=lookup_query_field_map,
        existing_record=existing_record,
    )
    return ReconcileResult(record=record, status=status)


async def rest_patch_async(
    nb: object,
    path: str,
    record_id: int,
    payload: dict[str, object],
) -> dict[str, object]:
    """PATCH a single NetBox record by ID with the given fields."""
    api = _unwrap_api(nb)
    semaphore = _get_netbox_semaphore()

    normalized_path = _normalize_path(path)
    detail_path = _detail_path(normalized_path, record_id)

    async def _do_request() -> dict[str, object]:
        try:
            response = await _timed_client_request(api, "PATCH", detail_path, payload=payload)
        except Exception as e:
            _handle_netbox_error(e, f"patch {path}")
            raise  # Early return via exception
        body = _extract_payload(response)
        if isinstance(body, dict):
            _invalidate_get_cache_for_record(api, normalized_path, body)
        else:
            _invalidate_get_cache_for_path(api, normalized_path)
            _invalidate_get_cache_for_path(api, detail_path)
        return body

    # Retry loop with semaphore and exponential backoff for transient errors
    max_retries = _resolve_netbox_max_retries()
    base_delay = _resolve_netbox_retry_delay()

    for attempt in range(max_retries + 1):
        async with semaphore:
            try:
                return await _do_request()
            except Exception as e:
                if attempt == max_retries or not _is_transient_netbox_error(e):
                    raise
                delay = _compute_retry_delay(base_delay, attempt, e)
                pressure_note = " (NetBox overwhelmed)" if _is_netbox_overwhelmed_error(e) else ""
                logger.warning(
                    "NetBox patch failed%s (attempt %s/%s), retrying in %ss: %s",
                    pressure_note,
                    attempt + 1,
                    max_retries + 1,
                    delay,
                    str(e)[:200],
                )
        await asyncio.sleep(delay)

    # Should not reach here
    return await _do_request()


async def rest_bulk_create_async(
    nb: object,
    path: str,
    payloads: list[dict[str, object]],
) -> list[RestRecord]:
    """Bulk-create NetBox records via a single POST with a JSON array."""
    if not payloads:
        return []
    api = _unwrap_api(nb)
    semaphore = _get_netbox_semaphore()
    normalized_path = _normalize_path(path)

    async def _do_request() -> list[RestRecord]:
        try:
            response = await _timed_client_request(api, "POST", normalized_path, payload=payloads)
        except Exception as e:
            _handle_netbox_error(e, f"bulk create {path}")
            raise
        body = _extract_payload(response)
        items: list[dict[str, object]]
        if isinstance(body, list):
            items = body
        elif isinstance(body, dict):
            items = body.get("results", [body]) if "results" in body else [body]
        else:
            raise ProxboxException(message="NetBox bulk create response was not JSON")
        records = []
        non_dict_count = 0
        for item in items:
            if not isinstance(item, dict):
                non_dict_count += 1
                continue
            _invalidate_get_cache_for_record(api, normalized_path, item)
            records.append(RestRecord(api, normalized_path, item))
        if non_dict_count > 0:
            logger.warning(
                "Bulk create response contained %s non-dict item(s) for %s; response may be incomplete or malformed",
                non_dict_count,
                path,
            )
        return records

    max_retries = _resolve_netbox_max_retries()
    base_delay = _resolve_netbox_retry_delay()

    for attempt in range(max_retries + 1):
        async with semaphore:
            try:
                return await _do_request()
            except Exception as e:
                # Bulk POST has no per-item lookup, so we can only safely retry
                # when the request clearly never reached NetBox (connection
                # refused). Retrying after a server disconnect or timeout could
                # create duplicate records.
                if attempt == max_retries or not _is_connection_refused_error(e):
                    raise
                delay = _compute_retry_delay(base_delay, attempt, e)
                logger.warning(
                    "NetBox bulk create failed (attempt %s/%s), retrying in %ss: %s",
                    attempt + 1,
                    max_retries + 1,
                    delay,
                    str(e)[:200],
                )
        await asyncio.sleep(delay)

    return await _do_request()


async def rest_bulk_patch_async(
    nb: object,
    path: str,
    updates: list[dict[str, object]],
) -> list[RestRecord]:
    """Bulk-update NetBox records via a single PATCH with a JSON array of {id, ...fields}."""
    if not updates:
        return []
    api = _unwrap_api(nb)
    semaphore = _get_netbox_semaphore()
    normalized_path = _normalize_path(path)

    async def _do_request() -> list[RestRecord]:
        try:
            response = await _timed_client_request(api, "PATCH", normalized_path, payload=updates)
        except Exception as e:
            _handle_netbox_error(e, f"bulk patch {path}")
            raise
        body = _extract_payload(response)
        items: list[dict[str, object]]
        if isinstance(body, list):
            items = body
        elif isinstance(body, dict):
            items = body.get("results", [body]) if "results" in body else [body]
        else:
            raise ProxboxException(message="NetBox bulk patch response was not JSON")
        records = []
        for item in items:
            if not isinstance(item, dict):
                continue
            _invalidate_get_cache_for_record(api, normalized_path, item)
            records.append(RestRecord(api, normalized_path, item))
        return records

    max_retries = _resolve_netbox_max_retries()
    base_delay = _resolve_netbox_retry_delay()

    for attempt in range(max_retries + 1):
        async with semaphore:
            try:
                return await _do_request()
            except Exception as e:
                if attempt == max_retries or not _is_transient_netbox_error(e):
                    raise
                delay = _compute_retry_delay(base_delay, attempt, e)
                logger.warning(
                    "NetBox bulk patch failed (attempt %s/%s), retrying in %ss: %s",
                    attempt + 1,
                    max_retries + 1,
                    delay,
                    str(e)[:200],
                )
        await asyncio.sleep(delay)

    return await _do_request()


async def _delete_single_record_async(
    nb: object,
    api: object,
    list_path: str,
    record_id: int,
) -> int:
    """Delete a single record via detail-path DELETE (/{id}/) instead of query params.

    Used by rest_bulk_delete_async for single-item deletes. This accommodates
    plugin endpoints that don't support query-param-based bulk operations.
    """
    semaphore = _get_netbox_semaphore()
    detail_path = f"{list_path}{record_id}/"

    async def _do_request() -> int:
        try:
            response = await _timed_client_request(
                api,
                "DELETE",
                detail_path,
                expect_json=False,
            )
        except Exception as e:
            _handle_netbox_error(e, f"delete record {detail_path}")
            raise

        if response.status not in {200, 204}:
            detail = response.text
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    detail = str(payload.get("detail") or payload.get("message") or detail)
                elif isinstance(payload, list):
                    parts = []
                    for i, item in enumerate(payload):
                        if isinstance(item, dict) and item:
                            parts.append(f"item[{i}]: {item}")
                        elif item:
                            parts.append(str(item))
                    if parts:
                        detail = "; ".join(parts)
            except json.JSONDecodeError:
                pass
            raise ProxboxException(
                message="NetBox REST delete failed",
                detail=detail,
            )
        _invalidate_get_cache_for_path(api, list_path)
        _invalidate_get_cache_for_path(api, detail_path)
        return 1

    max_retries = _resolve_netbox_max_retries()
    base_delay = _resolve_netbox_retry_delay()

    for attempt in range(max_retries + 1):
        async with semaphore:
            try:
                return await _do_request()
            except Exception as e:
                if attempt == max_retries or not _is_transient_netbox_error(e):
                    raise
                delay = _compute_retry_delay(base_delay, attempt, e)
                logger.warning(
                    "NetBox delete failed (attempt %s/%s), retrying in %ss: %s",
                    attempt + 1,
                    max_retries + 1,
                    delay,
                    str(e)[:200],
                )
        await asyncio.sleep(delay)

    return await _do_request()


async def rest_bulk_delete_async(
    nb: object,
    path: str,
    ids: list[int],
) -> int:
    """Bulk-delete NetBox records by ID via DELETE with a JSON body [{"id": 1}, ...].

    Note: For single-item deletes, uses detail-path DELETE (/{id}/) instead of a body,
    to accommodate plugin endpoints that only support detail-path DELETE.
    """
    if not ids:
        return 0
    api = _unwrap_api(nb)
    semaphore = _get_netbox_semaphore()
    normalized_path = _normalize_path(path)
    unique_ids = list(dict.fromkeys(ids))  # deduplicate, preserve order

    # For single-item deletes, use detail-path DELETE.
    if len(unique_ids) == 1:
        return await _delete_single_record_async(nb, api, normalized_path, unique_ids[0])

    body = [{"id": i} for i in unique_ids]

    async def _do_request() -> int:
        try:
            response = await _timed_client_request(
                api,
                "DELETE",
                normalized_path,
                payload=body,
                expect_json=False,
            )
        except Exception as e:
            _handle_netbox_error(e, f"bulk delete {path}")
            raise
        if response.status < 200 or response.status >= 300:
            detail = response.text
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    detail = str(payload.get("detail") or payload.get("message") or detail)
                elif isinstance(payload, list):
                    parts = []
                    for i, item in enumerate(payload):
                        if isinstance(item, dict) and item:
                            parts.append(f"item[{i}]: {item}")
                        elif item:
                            parts.append(str(item))
                    if parts:
                        detail = "; ".join(parts)
            except json.JSONDecodeError:
                pass
            raise ProxboxException(message="NetBox REST bulk delete failed", detail=detail)
        _invalidate_get_cache_for_path(api, normalized_path)
        return len(unique_ids)

    max_retries = _resolve_netbox_max_retries()
    base_delay = _resolve_netbox_retry_delay()

    for attempt in range(max_retries + 1):
        async with semaphore:
            try:
                return await _do_request()
            except Exception as e:
                if attempt == max_retries or not _is_transient_netbox_error(e):
                    raise
                delay = _compute_retry_delay(base_delay, attempt, e)
                logger.warning(
                    "NetBox bulk delete failed (attempt %s/%s), retrying in %ss: %s",
                    attempt + 1,
                    max_retries + 1,
                    delay,
                    str(e)[:200],
                )
        await asyncio.sleep(delay)

    return await _do_request()


@dataclass(slots=True)
class BulkReconcileResult:
    records: list[RestRecord]
    created: int
    updated: int
    unchanged: int
    failed: int = 0


@dataclass(slots=True)
class BulkReconcilePhase:
    name: str
    path: str
    payloads: list[dict[str, object]]
    lookup_fields: list[str]
    schema: type[BaseModel] | type[dict]
    current_normalizer: Callable[[dict[str, object]], dict[str, object]]
    patchable_fields: set[str] | frozenset[str] | None = None
    batch_size: int | None = None
    batch_delay_ms: int | None = None
    selector: Callable[[list[RestRecord]], RestRecord | None] | None = None
    lookup_query_field_map: dict[str, str] | None = None
    strict_lookup: bool = False
    nullable_fields: set[str] | frozenset[str] | None = None


def _normalize_bulk_batch_size(batch_size: int | None) -> int:
    if batch_size is not None:
        return max(1, int(batch_size))
    from proxbox_api.runtime_settings import get_int

    return get_int(
        settings_key="bulk_batch_size",
        env="PROXBOX_BULK_BATCH_SIZE",
        default=50,
        minimum=1,
    )


def _normalize_bulk_batch_delay_ms(delay_ms: int | None) -> int:
    if delay_ms is not None:
        return max(0, int(delay_ms))
    from proxbox_api.runtime_settings import get_int

    return get_int(
        settings_key="bulk_batch_delay_ms",
        env="PROXBOX_BULK_BATCH_DELAY_MS",
        default=500,
        minimum=0,
    )


def _build_lookup_dict_from_fields(
    payload: dict[str, object],
    lookup_fields: list[str],
) -> dict[str, object]:
    lookup: dict[str, object] = {}
    for field in lookup_fields:
        value = payload.get(field)
        if value not in (None, ""):
            lookup[field] = value
    return lookup


def _lookup_tuple(lookup: dict[str, object]) -> tuple[tuple[str, object], ...] | None:
    normalized = {key: value for key, value in lookup.items() if value not in (None, "")}
    if not normalized:
        return None
    try:
        return tuple(sorted(normalized.items()))
    except TypeError:
        return tuple(sorted((key, str(value)) for key, value in normalized.items()))


async def rest_list_paginated_async(
    nb: object,
    path: str,
    *,
    base_query: dict[str, object] | None = None,
    page_size: int = 200,
    max_offset: int | None = None,
) -> list[RestRecord]:
    """Traverse a list while enforcing an optional offset/record ceiling.

    ``max_offset`` is the greatest server-provided offset that may be requested.
    The companion record cap is ``max_offset + page_size`` for pagination
    styles without an offset cursor. Exceeding either bound raises a typed 502;
    partial collections are never returned or cached.
    """

    resolved_page_size = max(1, int(page_size))
    query = dict(base_query or {})
    query["limit"] = resolved_page_size
    resolved_max_offset = None if max_offset is None else max(0, int(max_offset))
    initial_offset = _validated_pagination_offset(
        path,
        query,
        required=False,
        label="Initial query",
    )
    if resolved_max_offset is not None and initial_offset > resolved_max_offset:
        raise _pagination_protocol_error(
            path,
            f"Initial offset {initial_offset} exceeded the explicit maximum {resolved_max_offset}",
        )
    max_records = (
        None
        if resolved_max_offset is None
        else resolved_max_offset - initial_offset + resolved_page_size
    )
    return await _rest_list_traverse_async(
        nb,
        path,
        query=query,
        max_records=max_records,
        max_offset=resolved_max_offset,
    )


async def rest_bulk_reconcile_async(  # noqa: C901
    nb: object,
    path: str,
    *,
    payloads: list[dict[str, object]],
    lookup_fields: list[str],
    schema: type[BaseModel] | type[dict],
    current_normalizer: Callable[[dict[str, object]], dict[str, object]],
    patchable_fields: set[str] | frozenset[str] | None = None,
    batch_size: int | None = None,
    batch_delay_ms: int | None = None,
    selector: Callable[[list[RestRecord]], RestRecord | None] | None = None,
    base_query: dict[str, object] | None = None,
    lookup_query_field_map: dict[str, str] | None = None,
    strict_lookup: bool = False,
    nullable_fields: set[str] | frozenset[str] | None = None,
    fallback_to_individual: bool = True,
    fallback_lookup_filters: dict[str, object] | None = None,
) -> BulkReconcileResult:
    if not payloads:
        return BulkReconcileResult(records=[], created=0, updated=0, unchanged=0, failed=0)

    supports_model_validation = hasattr(schema, "model_validate") and hasattr(schema, "model_dump")
    resolved_batch_size = _normalize_bulk_batch_size(batch_size)
    resolved_batch_delay_ms = _normalize_bulk_batch_delay_ms(batch_delay_ms)

    desired_entries: list[tuple[dict[str, object], dict[str, object]]] = []
    seen_desired: set[tuple[tuple[str, object], ...]] = set()
    for payload in payloads:
        if supports_model_validation:
            desired_model = schema.model_validate(payload)
            desired_payload = desired_model.model_dump(exclude_none=True, by_alias=True)
        else:
            desired_payload = {key: value for key, value in payload.items() if value is not None}
        lookup = _build_lookup_dict_from_fields(desired_payload, lookup_fields)
        lookup_key = _lookup_tuple(lookup)
        if lookup_key is None:
            continue
        if lookup_key in seen_desired:
            logger.warning(
                "Skipping duplicate payload for %s with lookup %s; only first occurrence will be synced",
                path,
                lookup,
            )
            continue
        seen_desired.add(lookup_key)
        desired_entries.append((desired_payload, lookup))

    existing_records = await rest_list_paginated_async(nb, path, base_query=base_query)
    existing_groups: dict[tuple[tuple[str, object], ...], list[RestRecord]] = {}
    for record in existing_records:
        try:
            current_normalized = current_normalizer(record.serialize())
            if supports_model_validation:
                current_model = schema.model_validate(current_normalized)
                current_payload = current_model.model_dump(exclude_none=True, by_alias=True)
            else:
                current_payload = {
                    key: value
                    for key, value in dict(current_normalized or {}).items()
                    if value is not None
                }
        except Exception:
            logger.debug(
                "Skipping NetBox record during bulk reconcile (validation failed)",
                exc_info=True,
            )
            continue
        existing_lookup = _build_lookup_dict_from_fields(current_payload, lookup_fields)
        existing_lookup_key = _lookup_tuple(existing_lookup)
        if existing_lookup_key is None:
            continue
        existing_groups.setdefault(existing_lookup_key, []).append(record)

    def _select_existing(lookup_key: tuple[tuple[str, object], ...]) -> RestRecord | None:
        candidates = existing_groups.get(lookup_key, [])
        if not candidates:
            return None
        if selector is not None:
            selected = selector(candidates)
            if selected is not None:
                return selected
        return candidates[0]

    to_create: list[tuple[dict[str, object], dict[str, object]]] = []
    to_patch: list[tuple[RestRecord, dict[str, object], dict[str, object]]] = []
    records: list[RestRecord] = []
    unchanged = 0

    for desired_payload, lookup in desired_entries:
        lookup_key = _lookup_tuple(lookup)
        if lookup_key is None:
            continue
        existing_record = _select_existing(lookup_key)
        if existing_record is None:
            to_create.append((desired_payload, lookup))
            continue
        current_normalized = current_normalizer(existing_record.serialize())
        if supports_model_validation:
            current_model = schema.model_validate(current_normalized)
            current_payload = current_model.model_dump(exclude_none=True, by_alias=True)
        else:
            current_payload = {
                key: value
                for key, value in dict(current_normalized or {}).items()
                if value is not None
            }
        patch_payload = {
            key: value
            for key, value in desired_payload.items()
            if current_payload.get(key) != value
        }
        if nullable_fields:
            for field in nullable_fields:
                if current_payload.get(field) is not None and field not in desired_payload:
                    patch_payload[field] = None
        if patchable_fields is not None:
            allowed = {str(field) for field in patchable_fields}
            patch_payload = {key: value for key, value in patch_payload.items() if key in allowed}
        if patch_payload:
            to_patch.append((existing_record, patch_payload, lookup))
        else:
            records.append(existing_record)
            unchanged += 1

    created = 0
    updated = 0
    failed = 0
    for offset in range(0, len(to_create), resolved_batch_size):
        batch = to_create[offset : offset + resolved_batch_size]
        try:
            created_records = await rest_bulk_create_async(
                nb,
                path,
                [payload for payload, _lookup in batch],
            )
            records.extend(created_records)
            created += len(created_records)
        except Exception:
            if not fallback_to_individual:
                logger.warning(
                    "Bulk create failed for %s (%s item(s)); per-item fallback is disabled",
                    path,
                    len(batch),
                    exc_info=True,
                )
                raise
            logger.warning(
                "Bulk create fallback triggered for %s (%s item(s))",
                path,
                len(batch),
                exc_info=True,
            )
            for payload, lookup in batch:
                try:
                    reconcile_result = await rest_reconcile_async_with_status(
                        nb,
                        path,
                        lookup={**lookup, **(fallback_lookup_filters or {})},
                        payload=payload,
                        schema=schema,
                        current_normalizer=current_normalizer,
                        patchable_fields=patchable_fields,
                        nullable_fields=nullable_fields,
                        lookup_query_field_map=lookup_query_field_map,
                        strict_lookup=strict_lookup,
                    )
                    records.append(reconcile_result.record)
                    if reconcile_result.status == "created":
                        created += 1
                    elif reconcile_result.status == "updated":
                        updated += 1
                    else:
                        unchanged += 1
                except Exception as reconcile_exc:
                    logger.error(
                        "Per-item reconcile failed for %s with lookup %s: %s",
                        path,
                        lookup,
                        getattr(reconcile_exc, "detail", str(reconcile_exc)),
                        exc_info=True,
                    )
                    failed += 1
        if offset + resolved_batch_size < len(to_create) and resolved_batch_delay_ms > 0:
            await asyncio.sleep(resolved_batch_delay_ms / 1000.0)

    for offset in range(0, len(to_patch), resolved_batch_size):
        batch = to_patch[offset : offset + resolved_batch_size]
        none_id_count = sum(1 for record, _, _ in batch if record.id is None)
        if none_id_count > 0:
            logger.warning(
                "Skipping %s record(s) with id=None from bulk patch for %s; they cannot be updated without an ID",
                none_id_count,
                path,
            )
        try:
            patched_records = await rest_bulk_patch_async(
                nb,
                path,
                [
                    {"id": record.id, **patch_payload}
                    for record, patch_payload, _lookup in batch
                    if record.id is not None
                ],
            )
            records.extend(patched_records)
            updated += len(patched_records)
        except Exception:
            if not fallback_to_individual:
                logger.warning(
                    "Bulk patch failed for %s (%s item(s)); per-item fallback is disabled",
                    path,
                    len(batch),
                    exc_info=True,
                )
                raise
            logger.warning(
                "Bulk patch fallback triggered for %s (%s item(s))",
                path,
                len(batch),
                exc_info=True,
            )
            for record, patch_payload, _lookup in batch:
                if not patch_payload:
                    records.append(record)
                    continue
                for field, value in patch_payload.items():
                    setattr(record, field, value)
                try:
                    await record.save()
                    records.append(record)
                    updated += 1
                except Exception as save_exc:
                    logger.error(
                        "Per-item patch failed for %s id=%s: %s",
                        path,
                        record.id,
                        getattr(save_exc, "detail", str(save_exc)),
                        exc_info=True,
                    )
                    failed += 1
        if offset + resolved_batch_size < len(to_patch) and resolved_batch_delay_ms > 0:
            await asyncio.sleep(resolved_batch_delay_ms / 1000.0)

    return BulkReconcileResult(
        records=records,
        created=created,
        updated=updated,
        unchanged=unchanged,
        failed=failed,
    )


async def rest_bulk_reconcile_phases_async(
    nb: object,
    phases: list[BulkReconcilePhase],
) -> dict[str, BulkReconcileResult]:
    results: dict[str, BulkReconcileResult] = {}
    for phase in phases:
        logger.info(
            "Executing bulk reconcile phase '%s' for %s with %s payload(s)",
            phase.name,
            phase.path,
            len(phase.payloads),
        )
        results[phase.name] = await rest_bulk_reconcile_async(
            nb,
            phase.path,
            payloads=phase.payloads,
            lookup_fields=phase.lookup_fields,
            schema=phase.schema,
            current_normalizer=phase.current_normalizer,
            patchable_fields=phase.patchable_fields,
            batch_size=phase.batch_size,
            batch_delay_ms=phase.batch_delay_ms,
            selector=phase.selector,
            lookup_query_field_map=phase.lookup_query_field_map,
            strict_lookup=phase.strict_lookup,
            nullable_fields=phase.nullable_fields,
        )
    return results


def nested_tag_payload(tag: object) -> list[dict[str, object]]:
    slug = getattr(tag, "slug", None)
    name = getattr(tag, "name", None)
    color = getattr(tag, "color", None)
    if isinstance(tag, dict):
        slug = slug or tag.get("slug")
        name = name or tag.get("name")
        color = color or tag.get("color")
    if not slug or not name:
        return []
    payload = {"name": name, "slug": slug}
    if color:
        payload["color"] = color
    return [payload]


def _normalize_tag_color(color: str) -> str:
    """Normalize a tag color to the bare lowercase 6-hex form NetBox expects.

    NetBox validates the tag ``color`` as a 6-digit hex string without a
    leading ``#``. Accept common operator/UI inputs (``#FF5722``, ``FF5722``,
    ``f52``) so a formatting difference never becomes a 4.6 validation
    rejection. If the value is not recognizable hex it is returned stripped and
    lowercased and left for NetBox to validate.
    """
    normalized = (color or "").strip().lstrip("#").lower()
    if len(normalized) == 3 and all(ch in "0123456789abcdef" for ch in normalized):
        normalized = "".join(ch * 2 for ch in normalized)
    return normalized


async def ensure_tag_async(
    nb: object,
    *,
    name: str,
    slug: str,
    color: str,
    description: str,
) -> RestRecord:
    color = _normalize_tag_color(color)
    try:
        return await rest_reconcile_async(
            nb,
            "/api/extras/tags/",
            lookup={"slug": slug},
            payload={
                "name": name,
                "slug": slug,
                "color": color,
                "description": description,
            },
            schema=TagSchema,
            current_normalizer=lambda record: {
                "name": record.get("name"),
                "slug": record.get("slug"),
                "color": record.get("color"),
                "description": record.get("description"),
            },
            patchable_fields={"name", "color", "description"},
        )
    except ProxboxException as exc:
        if not _is_duplicate_error(getattr(exc, "detail", str(exc))):
            raise
        # The reconciler saw a duplicate error but couldn't locate the record
        # (race condition: another concurrent worker just created the same tag).
        # Try two direct lookups that bypass any in-flight cache state.
        record = await rest_first_async(nb, "/api/extras/tags/", query={"slug": slug})
        if record is None:
            record = await rest_first_async(nb, "/api/extras/tags/", query={"name": name})
        if record is not None:
            return record
        raise
