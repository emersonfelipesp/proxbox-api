"""Handle a NetBox that is served under a URL sub-path (NetBox ``BASE_PATH``).

NetBox includes its base path in every absolute URL that it returns, such as
``https://example.com/netbox/api/dcim/sites/1/``. The backend and netbox-sdk
work with root-relative API paths (``/api/...``), and the SDK client adds the
configured base URL again. This module is the single place that converts
between both forms.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

MAX_BASE_PATH_LENGTH = 255
_SEGMENT_RE = re.compile(r"[A-Za-z0-9._~-]+")
_API_ROOT = "/api/"


def normalize_base_path(value: str | None) -> str:
    """Return the canonical base path: ``""`` for the root, else ``/segment[/segment]``.

    The value becomes part of the URL directly after ``host:port``, so anything
    that could change the host, add a query, or be rewritten by a URL parser is
    rejected instead of repaired.
    """
    raw = (value or "").strip()
    if raw in ("", "/"):
        return ""
    if len(raw) > MAX_BASE_PATH_LENGTH:
        raise ValueError(f"base_path must not exceed {MAX_BASE_PATH_LENGTH} characters")
    segments = raw.removeprefix("/").removesuffix("/").split("/")
    if any(segment in {".", ".."} or not _SEGMENT_RE.fullmatch(segment) for segment in segments):
        raise ValueError(
            "base_path must contain only path segments of letters, digits, '.', '_', '~' or '-', "
            "for example 'netbox'"
        )
    return "/" + "/".join(segments)


def base_path_from_url(base_url: object) -> str:
    """Return the path prefix of a configured NetBox base URL, or ``""``."""
    if not isinstance(base_url, str):
        return ""
    return urlsplit(base_url).path.rstrip("/")


def base_path_for_api(api: object) -> str:
    """Return the path prefix that a NetBox session adds to every request."""
    config = getattr(getattr(api, "client", None), "config", None)
    return base_path_from_url(getattr(config, "base_url", None))


def strip_base_path(path: str, base_path: str) -> str:
    """Convert a path taken from a NetBox URL to a root-relative API path.

    The prefix is removed only when the API root follows it directly. Paths that
    are already root-relative, and paths with any other prefix, are returned
    unchanged so later identity checks can still reject them.
    """
    if base_path and path.startswith(f"{base_path}{_API_ROOT}"):
        return path[len(base_path) :]
    return path
