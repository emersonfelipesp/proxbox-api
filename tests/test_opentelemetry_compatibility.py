"""Regression coverage for supported OpenTelemetry provider namespaces."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
TELEMETRY_MODULES = ("proxbox_api.telemetry", "proxmox_mock.telemetry")
APPLICATION_ROOTS = (ROOT / "proxbox_api", ROOT / "proxmox-mock" / "proxmox_mock")
ALLOWED_LEGACY_PRIVATE_IMPORTS = {
    "proxbox_api/telemetry.py": {
        "opentelemetry._logs",
        "opentelemetry.sdk._logs",
    },
    "proxmox-mock/proxmox_mock/telemetry.py": {
        "opentelemetry._logs",
        "opentelemetry.sdk._logs",
    },
}


def _opentelemetry_imports(path: Path) -> set[str]:
    imports: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(
                alias.name for alias in node.names if alias.name.startswith("opentelemetry")
            )
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.update(
                f"{node.module}.{alias.name}"
                for alias in node.names
                if node.module.startswith("opentelemetry")
            )
    return imports


def _private_imports(path: Path) -> set[str]:
    return {
        name
        for name in _opentelemetry_imports(path)
        if any(part.startswith("_") for part in name.split(".")[1:])
    }


def test_application_code_has_only_guarded_legacy_opentelemetry_imports() -> None:
    """Reject `_internal` and any unreviewed private OpenTelemetry dependency."""
    for application_root in APPLICATION_ROOTS:
        for path in application_root.rglob("*.py"):
            if "generated" in path.parts:
                continue
            relative = path.relative_to(ROOT).as_posix()
            private_imports = _private_imports(path)
            assert not any("._internal" in name for name in private_imports), relative
            allowed = ALLOWED_LEGACY_PRIVATE_IMPORTS.get(relative, set())
            unreviewed = {
                name
                for name in private_imports
                if not any(name == prefix or name.startswith(f"{prefix}.") for prefix in allowed)
            }
            assert not unreviewed, (
                relative,
                unreviewed,
            )


@pytest.mark.parametrize("module_name", TELEMETRY_MODULES)
def test_proxy_logger_provider_uses_supported_namespace_and_keeps_privacy(
    module_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replace the default proxy and register privacy without its private class."""
    module: ModuleType = importlib.import_module(module_name)
    proxy_type = type("ProxyLoggerProvider", (), {})
    state = {"provider": proxy_type()}
    monkeypatch.setattr(module.otel_logs, "get_logger_provider", lambda: state["provider"])
    monkeypatch.setattr(
        module.otel_logs,
        "set_logger_provider",
        lambda provider: state.__setitem__("provider", provider),
    )
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318")
    module._log_providers.clear()

    module.configure_telemetry_privacy({"auto_configure": True})

    provider = state["provider"]
    assert isinstance(provider, module.LoggerProvider)
    assert provider in module._log_providers
    module.ExceptionPrivacyProcessor().shutdown(timeout_millis=1000)
    module.RequestPrivacyProcessor().shutdown(timeout_millis=1000)
    provider.shutdown()
