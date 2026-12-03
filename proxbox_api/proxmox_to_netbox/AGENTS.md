# proxbox_api/proxmox_to_netbox Directory Guide

## Workspace Context

This file lives at `<repository-root>/proxbox_api/proxmox_to_netbox/CLAUDE.md` inside the `personal-context` workspace.
Workspace guidance: `/root/personal-context/CLAUDE.md`.
Per-repo deep-dive: `/root/personal-context/claude-reference/proxbox-api.md`.
Submodule layout and cross-repo links: `/root/personal-context/claude-reference/dependency-map.md`.

---

## Purpose

Provides schema-driven normalization from raw Proxmox payloads into NetBox create and update bodies.

## Architecture Rule

**ALL normalization and parsing MUST be done inside Pydantic schemas.**

That means:

- parsing logic such as disk config parsing and size conversions lives in schema validators and computed fields
- normalization functions are schema methods or computed properties
- route handlers and `normalize.py` only orchestrate
- new sync features should add schemas first, then wire them into routes and services

## Modules and Responsibilities

- `__init__.py`: public exports for transformation entry points and schema helpers.
- `errors.py`: domain exceptions for transformation failures.
- `proxmox_schema.py`: reads the generated Proxmox OpenAPI artifact used as the
  source contract. It reads bounded regular-file bytes with no-follow semantics
  and parses and hashes that same buffer. Runtime discovery is bundled-only by
  default; the development-only `PROXBOX_RUNTIME_CODEGEN_ENABLED=true` opt-in
  admits non-conflicting user artifacts after provenance verification.
- `netbox_schema.py`: fetches and caches the NetBox OpenAPI contract, with a docs-derived fallback. On-disk caching is toggled by `netbox_openapi_persistence_enabled()`, which resolves **env `PROXBOX_NETBOX_OPENAPI_PERSIST` > `ProxboxPluginSettings.netbox_openapi_persist` > default `True`** via `runtime_settings.get_bool`. When disabled, `save_/load_netbox_openapi_cache` use a process-local in-memory store instead of the filesystem, so resolution never reads or writes disk. The toggle is editable from the netbox-proxbox NetBox plugin settings page. `resolve_netbox_schema_contract()` is called once per synchronized object from parallel worker threads, so it memoizes the resolved contract: one live `/api/schema/` download (about 16 MB on a real NetBox) serves every caller for `PROXBOX_NETBOX_SCHEMA_CONTRACT_TTL` seconds (default 3600, `0` disables reuse, environment only). Only a `live` result gets the full time to live; a `cache` or `fallback` result means the live fetch failed and is reused for at most 60 seconds (`RETRY_CONTRACT_TTL_SECONDS`) so that a recovered NetBox is picked up quickly. With a time to live of `0` the lock is bypassed completely. A `threading.Lock` makes the first resolution single-flight, a change of the configured NetBox endpoint (`id`, `url`) invalidates the memo, callers receive a shallow copy, and `reset_netbox_schema_contract_cache()` clears it (the test suite calls it from the autouse fixture in `tests/conftest.py`). Never call `fetch_live_netbox_openapi()` from a per-object code path. The resolver blocks on network and disk I/O: async callers must run `build_netbox_virtual_machine_payload` through `asyncio.to_thread`, as `sync_vm.py` and `services/sync/vm_create.py` do.
- `models.py`: Pydantic v2 input and output models with normalization and validation logic.
- `normalize.py`: orchestration layer that validates source and target schema contracts.
- `schemas/`: schema-driven parsing modules, currently focused on disk parsing.
- `mappers/`: mapping modules that convert normalized Proxmox models into NetBox request bodies.

## Data Flow

1. Load generated Proxmox OpenAPI to assert source operation availability.
2. Resolve the NetBox schema contract from a live endpoint, cache, or fallback rules.
3. Parse Proxmox raw payloads into Pydantic schemas, for example `vm_config.disks`.
4. Validate schemas with Pydantic validators and computed fields.
5. Emit validated NetBox payload dictionaries ready for API create or update operations.

## Behavior Notes

- `ProxmoxVmResourceInput` guarantees a non-empty `name`. Proxmox can briefly
  report an empty name (mid-rename or transient resource state); the model's
  `ensure_name` validator falls back to a deterministic `vm-<vmid>` so a
  nameless NetBox `VirtualMachine` is never created (a nameless record cannot be
  matched back to Proxmox by the single-VM sync route).
- `NetBoxVirtualMachineCreateBody` normalizes every optional NetBox relation,
  including `platform`, from either a scalar primary key or the nested object
  returned by NetBox. Keep new relation fields in the shared `mode="before"`
  validator and the positive-ID invariant; otherwise existing-record
  reconciliation can fail before it reaches the diff or write boundary.
- `NetBoxVirtualMachineCreateBody.start_on_boot` maps a fetched Proxmox guest
  config to NetBox's native choice field. A truthy `onboot` becomes `"on"`, a
  fetched config with a missing or false `onboot` becomes `"off"`, and an empty
  config omits the field because the guest state is unknown. Existing NetBox
  choice objects such as `{"value": "on", "label": "On"}` normalize to the
  plain value for drift comparison. The plugin sync-state sidecar continues to
  use its separate `proxmox_start_at_boot` boolean.

- **The choice and status normalizers unwrap `Enum` members.** `_choice_value`,
  `_status_value`, `_content_type_value`, and `_relation_id` all route through
  `_enum_value()`, which returns `member.value`. This exists because every one of
  those helpers feeds a `str(...).strip().lower()`, and `str()` on a member of a
  `(str, Enum)` class resolves to `Enum.__str__` — yielding the class-qualified
  name `"NetBoxInterfaceType.bridge"`, lowercased to
  `"netboxinterfacetype.bridge"`. NetBox rejects that with
  `"... is not a valid choice."`, and the caller sees a sync stage that created
  nothing rather than a type error. Before these validators existed, Pydantic
  coerced the `str`-subclassed member using its underlying string data, so the
  behaviour was correct by accident; the validators removed that accident.
  Keep the unwrap if you touch any of these helpers, and add new choice
  normalizers on top of them rather than calling `str()` directly. Regression
  coverage, including mutation-tested guards, is in
  `tests/test_netbox_choice_enum_normalization.py`.
- `NetBoxStorageSyncState` is an outbound plugin serializer contract. Its
  retention fields are `prune_backups` and `max_protected_backups` on the wire,
  even though their Proxmox input keys contain hyphens. It must not declare or
  emit `backups`, because `ProxmoxStorageSerializer` does not accept that field.

## Extension Guidance

- Always add parsing and normalization logic to Pydantic schemas first.
- Keep transformation logic in Pydantic models and mappers, not in route handlers.
- Favor explicit status and type maps plus unit conversions to keep sync output deterministic.
- Use computed fields to expose derived data such as parsed disks or normalized tags.
- Keep `normalize.py` for orchestration only; it should call schema methods and properties.
