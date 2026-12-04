"""Proxmox API session wrapper (single cluster / node)."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import TracebackType
from typing import TYPE_CHECKING, Literal

from proxbox_api.exception import ProxboxException
from proxbox_api.logger import logger
from proxbox_api.proxmox_async import resolve_async
from proxbox_api.schemas.proxmox import ProxmoxSessionSchema

if TYPE_CHECKING:
    from proxmox_sdk import ProxmoxSDK


class SensitiveString:
    """Wrapper for sensitive string values to prevent accidental exposure in logs/serialization."""

    def __init__(self, value: str | None):
        self._value = value

    def __str__(self) -> str:
        return "[REDACTED]"

    def __repr__(self) -> str:
        return "[REDACTED]"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, SensitiveString):
            return self._value == other._value
        if isinstance(other, str):
            return self._value == other
        return False

    def get(self) -> str | None:
        return self._value


@dataclass(frozen=True, slots=True)
class ProxmoxWebSocketAuth:
    """One server-side authentication value for a Proxmox WebSocket upgrade."""

    kind: Literal["authorization", "cookie"]
    value: str = field(repr=False)


def _proxmox_api_factory() -> type[ProxmoxSDK]:
    """Return ``ProxmoxAPI`` from ``session.proxmox`` so tests can monkeypatch it."""
    import proxbox_api.session.proxmox as prox_mod

    return prox_mod.ProxmoxAPI


class ProxmoxSession:
    """Proxmox API session wrapper with async factory pattern."""

    def __init__(
        self, cluster_config: ProxmoxSessionSchema | Mapping[str, object] | str | None = None
    ) -> None:
        """Initialize empty session.

        If ``cluster_config`` is provided, perform eager initialization for
        backwards-compatible sync call sites.
        """
        self.CONNECTED = False
        self.permission_limited = False
        self.ip_address: str | None = None
        self.domain: str | None = None
        # The one host that authenticated this session: the domain, or the IP
        # address when the domain attempt failed. Endpoint-ownership resolution
        # reads it to prove which transport the session really used.
        self.connected_host: str | None = None
        self.http_port: int = 8006
        self.user: str | None = None
        self.password: SensitiveString | None = None
        self.token_name: str | None = None
        self.token_value: SensitiveString | None = None
        self.ssl: bool = True
        self.timeout: int = 5
        self.connect_timeout: int | None = None
        self.max_retries: int = 0
        self.retry_backoff: float = 0.5
        self.proxmox: ProxmoxSDK | None = None
        self.session: ProxmoxSDK | None = None
        self.version: str | None = None
        self.cluster_status: list[dict[str, object]] = []
        self.mode: str | None = None
        self.cluster_name: str | None = None
        self.node_name: str | None = None
        self.fingerprints: list[str] | None = None
        self.name: str | None = None
        self.endpoint_name: str | None = None
        self.node_device_name_template: str = "{node}"
        self.site_id: int | None = None
        self.site_slug: str | None = None
        self.site_name: str | None = None
        self.tenant_id: int | None = None
        self.tenant_slug: str | None = None
        self.tenant_name: str | None = None
        self.db_endpoint_id: int | None = None
        self.endpoint_source: str | None = None

        if cluster_config is not None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                asyncio.run(self._initialize(cluster_config))

    def __repr__(self) -> str:
        return f"Proxmox Connection Object. URL: {self.domain}:{self.http_port}"

    async def __aenter__(self) -> "ProxmoxSession":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    @classmethod
    async def create(
        cls,
        cluster_config: ProxmoxSessionSchema | Mapping[str, object] | str,
        *,
        initialize_metadata: bool = True,
    ) -> "ProxmoxSession":
        """Async factory method to create and initialize a ProxmoxSession."""
        instance = cls()
        try:
            await instance._initialize(cluster_config, initialize_metadata=initialize_metadata)
        except BaseException:
            await instance._cleanup_failed_create()
            raise
        return instance

    async def _cleanup_failed_create(self) -> None:
        """Finish one shielded close without replacing the initialization error."""

        cleanup_task = asyncio.create_task(self.aclose())
        try:
            await asyncio.shield(cleanup_task)
        except asyncio.CancelledError:
            # The caller may already be cancelled. The cleanup task owns the
            # close, so awaiting that same task cannot dispatch a second close.
            try:
                await cleanup_task
            except BaseException as cleanup_error:  # noqa: BLE001
                logger.warning(
                    "Failed Proxmox session initialization cleanup error_type=%s",
                    type(cleanup_error).__name__,
                )
        except BaseException as cleanup_error:  # noqa: BLE001
            logger.warning(
                "Failed Proxmox session initialization cleanup error_type=%s",
                type(cleanup_error).__name__,
            )

    async def _initialize(
        self,
        cluster_config: ProxmoxSessionSchema | Mapping[str, object] | str,
        *,
        initialize_metadata: bool = True,
    ) -> None:
        """Async initialization of the session."""
        config = self._parse_config(cluster_config)
        self._set_attributes_from_config(config)

        if not self.ssl:
            import urllib3

            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        self.proxmox = await self._auth_async()
        if self.proxmox:
            self.session = self.proxmox
            self.CONNECTED = True

        if self.CONNECTED and initialize_metadata:
            await self._post_connect_init()
        elif self.CONNECTED:
            # Preflight needs only the authenticated SDK and its explicit GETs.
            # Avoid broad cluster/fingerprint discovery outside that contract.
            self.name = self.domain or self.ip_address
            self.mode = "restricted"

    def _parse_config(
        self, cluster_config: ProxmoxSessionSchema | Mapping[str, object] | str
    ) -> dict[str, object]:
        """Parse and validate cluster configuration."""
        if isinstance(cluster_config, ProxmoxSessionSchema):
            logger.info("INPUT is Pydantic Model ProxmoxSessionSchema")
            return cluster_config.model_dump(mode="python")

        if isinstance(cluster_config, str):
            logger.info("INPUT is string")
            try:
                return json.loads(cluster_config)
            except json.JSONDecodeError as error:
                raise ProxboxException(
                    message=(
                        "Could not process the input provided; expected JSON object string. "
                        f"Input type: {type(cluster_config)}"
                    ),
                    detail="ProxmoxSession failed to parse string input as JSON.",
                    python_exception=str(error),
                    redact_log_details=True,
                ) from error

        if isinstance(cluster_config, Mapping):
            logger.info("INPUT is dict")
            return dict(cluster_config)

        raise ProxboxException(
            message=f"INPUT of ProxmoxSession() must be a pydantic model or dict (either one will work). Input type provided: {type(cluster_config)}",
            redact_log_details=True,
        )

    def _set_attributes_from_config(self, config: dict[str, object]) -> None:
        """Set instance attributes from parsed config."""
        try:
            self.ip_address = config["ip_address"]
            self.endpoint_name = (
                str(config["endpoint_name"]) if config.get("endpoint_name") else None
            )
            self.node_device_name_template = str(
                config.get("node_device_name_template") or "{node}"
            )
            self.domain = config["domain"]
            self.http_port = config["http_port"]
            self.user = config["user"]
            self.password = SensitiveString(config["password"])
            self.token_name = config["token"]["name"]
            self.token_value = SensitiveString(config["token"]["value"])
            self.ssl = config["ssl"]
            self.timeout = int(config["timeout"]) if config.get("timeout") is not None else 5
            self.connect_timeout = (
                int(config["connect_timeout"])
                if config.get("connect_timeout") is not None
                else None
            )
            self.max_retries = (
                int(config["max_retries"]) if config.get("max_retries") is not None else 0
            )
            self.retry_backoff = (
                float(config["retry_backoff"]) if config.get("retry_backoff") is not None else 0.5
            )
            self.site_id = int(config["site_id"]) if config.get("site_id") is not None else None
            self.site_slug = str(config["site_slug"]) if config.get("site_slug") else None
            self.site_name = str(config["site_name"]) if config.get("site_name") else None
            self.tenant_id = (
                int(config["tenant_id"]) if config.get("tenant_id") is not None else None
            )
            self.tenant_slug = str(config["tenant_slug"]) if config.get("tenant_slug") else None
            self.tenant_name = str(config["tenant_name"]) if config.get("tenant_name") else None
            self.db_endpoint_id = (
                int(config["db_endpoint_id"]) if config.get("db_endpoint_id") is not None else None
            )
            source = config.get("endpoint_source")
            self.endpoint_source = source if source in {"database", "netbox"} else None
            self._normalize_token_auth_fields()
        except KeyError:
            raise ProxboxException(
                message="ProxmoxSession class wasn't able to find all required parameters to establish Proxmox connection. Check if you provided all required parameters.",
                detail="Python KeyError raised",
                redact_log_details=True,
            )

    async def _post_connect_init(self) -> None:
        """Async post-connection initialization."""
        try:
            self.cluster_status = await resolve_async(self.session("cluster/status").get())
        except Exception as error:
            if self._is_permission_denied_error(error):
                logger.warning(
                    "Connected to Proxmox %s:%s but cluster/status is forbidden; continuing in restricted mode",
                    self.domain or self.ip_address,
                    self.http_port,
                )
                self.permission_limited = True
                self.cluster_status = []
            else:
                raise ProxboxException(
                    message=(
                        "After initializing object connection, could not make API call to "
                        f"Proxmox '{self.domain}:{self.http_port}' using token name '{self.token_name}'."
                    ),
                    detail="Unknown error.",
                    python_exception=f"{type(error).__name__}: [REDACTED]",
                    redact_log_details=True,
                )

        self.name = self.domain or self.ip_address

        if self.CONNECTED:
            if self.permission_limited:
                self.mode = "restricted"
                self.fingerprints = []
            else:
                self.mode = self._get_cluster_mode()
                if self.mode == "cluster":
                    self.cluster_name = self._get_cluster_name()
                    self.name = self.cluster_name
                    self.fingerprints = await self._get_node_fingerprints_async(self.proxmox)
                elif self.mode == "standalone":
                    self.node_name = self._get_standalone_name()
                    self.name = self.node_name
                    self.fingerprints = None

    async def _auth_async(self) -> ProxmoxSDK:
        """Async authentication to Proxmox."""
        auth_method = "token" if (self.token_name and self._get_token_value()) else "password"
        target = self.domain or self.ip_address
        error_message = f"Error trying to initialize Proxmox API connection to '{target}:{self.http_port}' using {auth_method} authentication"

        kwargs = self._build_auth_kwargs(auth_method)

        # Try domain first, then IP address
        if self.domain:
            logger.info("Using %s to authenticate with Proxmox", auth_method)
            logger.info("Using domain %s to authenticate with Proxmox", self.domain)
            proxmox_session = None
            try:
                proxmox_session = _proxmox_api_factory()(self.domain, **kwargs)
                self.version = await resolve_async(proxmox_session.version.get())
                self.connected_host = self.domain
                return proxmox_session
            except BaseException as error:
                await self._close_abandoned_sdk(proxmox_session)
                if not isinstance(error, Exception):
                    raise
                logger.info(
                    "Proxmox connection using domain failed; trying configured IP %s error_type=%s",
                    self.ip_address,
                    type(error).__name__,
                )

        # Fallback to IP address
        logger.info("Using IP %s to authenticate with Proxmox", self.ip_address)
        proxmox_session = None
        try:
            proxmox_session = _proxmox_api_factory()(self.ip_address, **kwargs)
            self.version = await resolve_async(proxmox_session.version.get())
            self.connected_host = self.ip_address
            return proxmox_session
        except BaseException as error:
            await self._close_abandoned_sdk(proxmox_session)
            if not isinstance(error, Exception):
                raise
            detail = self._describe_auth_error(error)
            raise ProxboxException(
                message=error_message,
                detail=detail,
                python_exception=f"{type(error).__name__}: [REDACTED]",
                redact_log_details=True,
            ) from error

    async def get_websocket_auth(self) -> ProxmoxWebSocketAuth:
        """Return the active API-token header or password-session cookie.

        This value is sensitive transport material. Callers must keep it on a
        trusted service-to-service path and must never log or expose it to a
        browser client.
        """
        token_value = self._get_token_value()
        if self.user and self.token_name and token_value:
            return ProxmoxWebSocketAuth(
                kind="authorization",
                value=f"PVEAPIToken={self.user}!{self.token_name}={token_value}",
            )
        if self.session is None:
            raise ProxboxException(message="Proxmox session is not connected.")
        try:
            ticket, _csrf_token = await self.session.get_tokens()
        except RuntimeError as error:
            raise ProxboxException(
                message="The Proxmox session cannot authenticate a WebSocket connection."
            ) from error
        return ProxmoxWebSocketAuth(kind="cookie", value=f"PVEAuthCookie={ticket}")

    @staticmethod
    async def _close_abandoned_sdk(sdk: ProxmoxSDK | None) -> None:
        """Close an SDK instance whose initial probe failed.

        Mirrors :meth:`aclose` for an SDK that never became ``self.session``.
        Without this, the underlying ``aiohttp.ClientSession`` leaks on every
        retry and floods the log with ``Unclosed client session`` errors.
        """
        if sdk is None or not hasattr(sdk, "close"):
            return
        try:
            close_result = sdk.close()
            if inspect.isawaitable(close_result):
                await close_result
        except BaseException as close_error:  # pragma: no cover - defensive
            logger.debug(
                "Error closing abandoned Proxmox SDK session error_type=%s",
                type(close_error).__name__,
            )

    @staticmethod
    def _describe_redirect_error(error: Exception) -> str:
        """Explain a refused HTTP redirect without following it.

        The SDK refuses every 3xx before reading a body so credentials never
        follow a redirect. The redirect target host name is not a secret and
        tells the operator which final Proxmox API address to configure.
        """
        status = getattr(error, "status", None)
        host = getattr(error, "location_host", None)
        detail = f"HTTP redirect {status} refused" if status else "HTTP redirect refused"
        if host:
            detail = f"{detail} (redirect target host: {host})"
        return f"{detail}; configure the endpoint with the final Proxmox API address."

    @staticmethod
    def _describe_auth_error(error: Exception) -> str:
        """Map a Proxmox SDK auth failure to a user-visible detail string.

        When the SDK raises ``ResourceException``, retain its HTTP status and
        structured error field names so operators can distinguish common auth
        failures. Never expose the provider response body or structured values.
        """
        try:
            from proxmox_sdk.sdk.exceptions import ProxmoxRedirectError, ResourceException
        except Exception:  # pragma: no cover - defensive import guard
            ProxmoxRedirectError = ()  # type: ignore[assignment]
            ResourceException = ()  # type: ignore[assignment]

        if isinstance(error, ProxmoxRedirectError):
            return ProxmoxSession._describe_redirect_error(error)

        if isinstance(error, ResourceException):
            status_code = getattr(error, "status_code", None)
            status_message = getattr(error, "status_message", "") or ""
            errors = getattr(error, "errors", None)
            parts: list[str] = []
            if status_code:
                parts.append(f"HTTP {status_code} {status_message}".strip())
            elif status_message:
                parts.append(status_message)
            if errors:
                if isinstance(errors, Mapping):
                    safe_fields = sorted(str(key) for key in errors)
                    parts.append("fields=" + ",".join(safe_fields))
                else:
                    parts.append("structured provider errors present")
            if parts:
                return " — ".join(parts)

        return f"{type(error).__name__}: Proxmox authentication failed."

    def _build_auth_kwargs(self, auth_method: str) -> dict[str, object]:
        """Build authentication kwargs for Proxmox API."""
        connection_kwargs: dict[str, object] = {
            "verify_ssl": self.ssl,
            "timeout": self.timeout,
            "connect_timeout": self.connect_timeout,
            "max_retries": self.max_retries,
            "retry_backoff": self.retry_backoff,
        }
        if auth_method == "token":
            return {
                "port": self.http_port,
                "user": self.user,
                "token_name": self.token_name,
                "token_value": self._get_token_value(),
                **connection_kwargs,
            }
        return {
            "port": self.http_port,
            "user": self.user,
            "password": self._get_password(),
            **connection_kwargs,
        }

    def _get_token_value(self) -> str | None:
        """Get token value from SensitiveString."""
        return (
            self.token_value.get()
            if isinstance(self.token_value, SensitiveString)
            else self.token_value
        )

    def _get_password(self) -> str | None:
        """Get password from SensitiveString."""
        return self.password.get() if isinstance(self.password, SensitiveString) else self.password

    def _normalize_token_auth_fields(self) -> None:
        """Normalize token fields from common Proxmox token string formats."""
        raw_token_value = self._get_token_value()
        token_name = (self.token_name or "").strip()
        token_value = (raw_token_value or "").strip()

        if token_name and token_name.startswith("PVEAPIToken=") and "!" in token_name:
            token_name = token_name.split("!", 1)[1].strip()

        if token_value and ("!" in token_value or token_value.startswith("PVEAPIToken=")):
            full_token_match = re.match(
                r"^(?:PVEAPIToken=)?(?P<user>[^!]+)!(?P<name>[^=]+)=(?P<value>.+)$",
                token_value,
            )
            if full_token_match:
                parsed_name = full_token_match.group("name").strip()
                parsed_value = full_token_match.group("value").strip()
                if parsed_name:
                    token_name = parsed_name
                token_value = parsed_value

        self.token_name = token_name or None
        self.token_value = SensitiveString(token_value) if token_value else None

    @staticmethod
    def _is_permission_denied_error(error: Exception) -> bool:
        """Check if error is a permission denied error."""
        text = str(error).lower()
        return "permission check failed" in text or "403 forbidden" in text

    def _get_cluster_mode(self) -> str | None:
        """Get Proxmox Cluster Mode (Standalone or Cluster)."""
        if not self.CONNECTED:
            logger.info("Proxmox Session is not connected, so not able to get Cluster Mode")
            return None

        try:
            if len(self.cluster_status) == 1 and self.cluster_status[0].get("type") == "node":
                return "standalone"
            return "cluster"
        except Exception as error:
            raise ProxboxException(
                message="Could not get Proxmox Cluster Mode (Standalone or Cluster)",
                python_exception=f"{error}",
                redact_log_details=True,
            ) from error

    def _get_cluster_name(self) -> str | None:
        """Get Proxmox Cluster Name."""
        try:
            for item in self.cluster_status:
                if item.get("type") == "cluster":
                    return item.get("name")
            return None
        except Exception as error:
            raise ProxboxException(
                message="Could not get Proxmox Cluster Name and Nodes Fingerprints",
                python_exception=f"{error}",
                redact_log_details=True,
            ) from error

    def _get_standalone_name(self) -> str | None:
        """Get Proxmox Standalone Node Name."""
        try:
            if len(self.cluster_status) == 1 and self.cluster_status[0].get("type") == "node":
                return self.cluster_status[0].get("name")
            return None
        except Exception as error:
            raise ProxboxException(
                message="Could not get Proxmox Standalone Node Name",
                python_exception=f"{error}",
                redact_log_details=True,
            ) from error

    async def _get_node_fingerprints_async(self, px: ProxmoxSDK) -> list[str]:
        """Get Nodes Fingerprints asynchronously."""
        try:
            join_info = px("cluster/config/join").get()
            join_info = await resolve_async(join_info)
            fingerprints: list[str] = []
            for node in join_info.get("nodelist", []):
                fingerprints.append(node.get("pve_fp"))
            return fingerprints
        except Exception as error:
            raise ProxboxException(
                message="Could not get Nodes Fingerprints",
                python_exception=f"{error}",
                redact_log_details=True,
            ) from error

    async def aclose(self) -> None:
        """Async close for session cleanup."""
        sdk_session = getattr(self, "session", None) or getattr(self, "proxmox", None)
        # Clear ownership before calling into the SDK so retries and concurrent
        # cleanup paths cannot dispatch a second close after an exception.
        self.session = None
        self.proxmox = None
        self.CONNECTED = False
        if sdk_session is not None and hasattr(sdk_session, "close"):
            close_result = sdk_session.close()
            if inspect.isawaitable(close_result):
                await close_result

    def close(self) -> None:
        """Sync close - logs warning if called (use aclose() in async contexts)."""
        logger.warning(
            "close() called on ProxmoxSession; use aclose() in async contexts for proper cleanup"
        )
