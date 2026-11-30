# proxbox_api/routes/proxbox Directory Guide

## Workspace Context

This file lives at `<repository-root>/proxbox_api/routes/proxbox/CLAUDE.md` inside the `personal-context` workspace.
Workspace guidance: `/root/personal-context/CLAUDE.md`.
Per-repo deep-dive: `/root/personal-context/claude-reference/proxbox-api.md`.
Submodule layout and cross-repo links: `/root/personal-context/claude-reference/dependency-map.md`.

---

## Purpose

Endpoints exposing Proxbox plugin configuration and settings views.

## Current Files

- `__init__.py`: Proxbox plugin route handlers for configuration access.

## How These Routes Work

- These handlers read plugin configuration from NetBox and map it into local Pydantic schemas.
- They expose `/netbox/plugins-config`, `/netbox/default-settings`, and `/settings`.
- They are not mounted by `create_app()` at the moment, so the routes remain opt-in.
- They import `netbox.settings` and `netbox_proxbox` in-process. That works only
  when the backend runs inside the NetBox Python environment. A standalone
  backend (Docker or a separate service) cannot import them.
- Never use these handlers as a FastAPI dependency of a mounted route. The former
  `ProxboxConfigDep` alias did that for `GET /sync/individual/cluster` and made
  every standalone request fail with HTTP 400 before the handler ran; the alias
  is removed. `tests/test_individual_cluster_standalone_runtime.py` checks the
  dependency tree of every mounted route. Read runtime settings through
  `proxbox_api.settings_client` / `runtime_settings` instead.

## Extension Guidance

- Validate external configuration values before returning or using them.
- Keep optional NetBox imports isolated to the handlers that need them.
- Add new plugin-facing routes only when the data belongs to the Proxbox configuration surface.
