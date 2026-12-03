"""Shared helpers for intent apply dispatchers."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from proxbox_api.logger import logger
from proxbox_api.services.verb_dispatch import build_journal_comments, utcnow_iso
from proxbox_api.session.netbox import get_netbox_async_session
from proxbox_api.utils.log_scrubbing import scrub_cloud_init
from proxbox_api.utils.secret_keywords import SECRET_KEY_CORE, is_sensitive_key_name

# Capture the value following any shared secret keyword (dict-repr, `:`/`=`,
# optionally quoted) so structured secrets can be cross-referenced out of a
# free-text message.
_SECRET_VALUE_RE = re.compile(
    r"(?im)(?:"
    + SECRET_KEY_CORE
    + r")(?:[_-]?\d+)?['\"]?\s*[:=]\s*['\"]?(?P<value>[^\r\n,}\]\"']+)"
)


@dataclass(frozen=True)
class IntentEndpointContext:
    session: object
    endpoint_id: int | None
    netbox_id: int | None = None


JournalWriter = Callable[..., Awaitable[dict[str, object] | None]]


def coerce_endpoint_context(endpoint: object) -> IntentEndpointContext:
    session = getattr(endpoint, "session", None)
    endpoint_id = getattr(endpoint, "endpoint_id", None)
    netbox_id = getattr(endpoint, "netbox_id", None)
    if session is None:
        raise RuntimeError("intent dispatcher endpoint context is missing database session")
    return IntentEndpointContext(
        session=session,
        endpoint_id=int(endpoint_id) if endpoint_id is not None else None,
        netbox_id=int(netbox_id) if netbox_id is not None else None,
    )


def scrub_value(value: object) -> object:
    return scrub_cloud_init({"value": value})["value"]


def collect_sensitive_values(value: object) -> list[str]:
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            if is_sensitive_key_name(key) and isinstance(item, str) and item:
                found.append(item)
            else:
                found.extend(collect_sensitive_values(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(collect_sensitive_values(item))
    elif isinstance(value, str):
        for match in _SECRET_VALUE_RE.finditer(value):
            secret = match.group("value").strip().strip("\"'")
            if secret and secret != "***":
                found.append(secret)
    return found


def scrub_message(message: str, payload: object | None = None) -> str:
    # Route the message text through the shared cloud-init scrubber (which now
    # covers the full secret keyword set), then string-replace any secret values
    # collected from the structured payload as defense-in-depth.
    scrubbed = str(scrub_cloud_init({"message": message})["message"])
    if payload is not None:
        for secret in collect_sensitive_values(payload):
            scrubbed = scrubbed.replace(secret, "***")
    return scrubbed


def extract_upid(response: object) -> str | None:
    if isinstance(response, str):
        return response
    if isinstance(response, Mapping):
        data = response.get("data")
        if isinstance(data, str):
            return data
        if isinstance(data, Mapping):
            upid = data.get("upid") or data.get("UPID")
            return str(upid) if upid is not None else None
    return str(response) if response is not None else None


def merge_indexed_items(
    params: dict[str, object],
    items: list[dict],
    *,
    default_prefix: str,
) -> None:
    for index, item in enumerate(items):
        key = item.get("key") or item.get("name") or item.get("slot") or f"{default_prefix}{index}"
        value = item.get("value") or item.get("config")
        if value is None:
            value_parts = [
                f"{field}={field_value}"
                for field, field_value in item.items()
                if field not in {"key", "name", "slot"} and field_value is not None
            ]
            if not value_parts:
                continue
            value = ",".join(value_parts)
        params[str(key)] = value


def mapping_from_response(value: object) -> dict[str, object]:
    """Normalize SDK/Pydantic/dict response objects into a plain mapping."""
    if hasattr(value, "model_dump"):
        dumped = value.model_dump(mode="python", by_alias=True, exclude_none=True)
        if isinstance(dumped, dict):
            return mapping_from_response(dumped)
    if isinstance(value, Mapping):
        data = value.get("data")
        if isinstance(data, Mapping):
            return {str(key): item for key, item in data.items()}
        return {str(key): item for key, item in value.items()}
    return {}


def sequence_from_response(value: object) -> list[dict[str, object]]:
    """Normalize SDK/Pydantic/list response objects into record mappings."""
    if hasattr(value, "model_dump"):
        dumped = value.model_dump(mode="python", by_alias=True, exclude_none=True)
        return sequence_from_response(dumped)
    if isinstance(value, Mapping):
        data = value.get("data")
        if isinstance(data, list):
            return sequence_from_response(data)
        record = mapping_from_response(value)
        return [record] if record else []
    if isinstance(value, list):
        records: list[dict[str, object]] = []
        for item in value:
            record = mapping_from_response(item)
            if record:
                records.append(record)
        return records
    return []


def find_vmid_record(
    records: list[dict[str, object]],
    *,
    vmid: int,
    kind: str,
) -> dict[str, object] | None:
    for record in records:
        try:
            record_vmid = int(str(record.get("vmid")))
        except (TypeError, ValueError):
            continue
        record_kind = str(record.get("type") or kind)
        if record_vmid == vmid and record_kind == kind:
            return record
    return None


def find_current_node(
    records: list[dict[str, object]],
    *,
    vmid: int,
    kind: str,
) -> str:
    record = find_vmid_record(records, vmid=vmid, kind=kind)
    if record is None:
        return "unknown"
    node = record.get("node")
    return str(node) if node else "unknown"


def status_is_running(status_payload: object) -> bool:
    status_map = mapping_from_response(status_payload)
    return status_map.get("status") == "running"


def get_vm_proxy(proxmox: object, node: str, vmid: int, kind: str) -> object:
    if kind == "qemu":
        return proxmox.session.nodes(node).qemu(vmid)  # type: ignore[union-attr]
    return proxmox.session.nodes(node).lxc(vmid)  # type: ignore[union-attr]


def tags_to_config(tags: list[str]) -> str:
    return ";".join(tags)


def values_match(current: object, desired: object) -> bool:
    if current == desired:
        return True
    if isinstance(desired, int):
        try:
            return int(str(current)) == desired
        except (TypeError, ValueError):
            return False
    if isinstance(desired, str):
        return str(current) == desired
    return False


def set_delta_if_changed(
    delta: dict[str, object],
    current: Mapping[str, object],
    key: str,
    desired: object,
) -> None:
    if not values_match(current.get(key), desired):
        delta[key] = desired


def set_text_delta_if_changed(
    delta: dict[str, object],
    current: Mapping[str, object],
    key: str,
    desired: str,
) -> None:
    """Set a free-text key, ignoring the trailing newline Proxmox appends."""
    current_text = str(current.get(key) or "").rstrip("\n")
    if current_text != desired.rstrip("\n"):
        delta[key] = desired


def merge_scalar_delta(
    delta: dict[str, object],
    current: Mapping[str, object],
    payload: object,
    fields: tuple[tuple[str, str], ...],
) -> None:
    """Set each ``(payload field, Proxmox key)`` pair that was sent and differs.

    A field the caller did not send, or sent as null, requests no change.
    """
    fields_set = getattr(payload, "model_fields_set", set())
    for field, key in fields:
        desired = getattr(payload, field, None)
        if field in fields_set and desired is not None:
            set_delta_if_changed(delta, current, key, desired)


# Declared payload fields that no dispatcher applies to Proxmox.
NEVER_APPLIED_FIELDS = ("disk_gb",)


def unapplied_fields(payload: object) -> list[str]:
    """Return the provided payload fields that were not applied to Proxmox.

    The result holds every unknown key with a value and every declared
    never-applied field with a value. An empty or null value is not reported,
    because the caller asked for nothing.
    """
    names: set[str] = set()
    extra = getattr(payload, "model_extra", None) or {}
    for key, value in extra.items():
        if value not in (None, "", [], {}):
            names.add(str(key))
    for field in NEVER_APPLIED_FIELDS:
        if getattr(payload, field, None) is not None:
            names.add(field)
    return sorted(names)


def with_unapplied_note(message: str, payload: object) -> str:
    """Append the unapplied-field list to a result message, if there is one."""
    names = unapplied_fields(payload)
    if not names:
        return message
    note = f"Not applied (unsupported fields): {', '.join(names)}"
    return f"{message}. {note}" if message else note


def merge_indexed_delta(
    delta: dict[str, object],
    current: Mapping[str, object],
    items: list[dict],
    *,
    default_prefix: str,
) -> None:
    indexed: dict[str, object] = {}
    merge_indexed_items(indexed, items, default_prefix=default_prefix)
    for key, desired in indexed.items():
        set_delta_if_changed(delta, current, key, desired)


async def write_intent_journal(
    *,
    journal_writer: JournalWriter,
    endpoint_context: IntentEndpointContext,
    endpoint: object | None,
    verb: str,
    result: str,
    vmid: int,
    actor: str | None,
    run_uuid: str,
    kind: str,
    proxmox_upid: str | None = None,
    error_detail: str | None = None,
) -> None:
    try:
        nb = await get_netbox_async_session(database_session=endpoint_context.session)
    except Exception as error:  # noqa: BLE001
        logger.warning(
            "intent.apply: NetBox session unavailable while journaling verb=%s vmid=%s: %s",
            verb,
            vmid,
            scrub_message(str(error)),
        )
        nb = object()

    endpoint_id = getattr(endpoint, "id", None) or endpoint_context.endpoint_id or 0
    endpoint_name = getattr(endpoint, "name", None) or "unknown"
    safe_error = scrub_message(error_detail) if error_detail is not None else None
    comments = build_journal_comments(
        verb=verb,
        actor=actor or "proxbox-api",
        result=result,
        endpoint_name=str(endpoint_name),
        endpoint_id=int(endpoint_id),
        dispatched_at=utcnow_iso(),
        proxmox_task_upid=proxmox_upid,
        error_detail=safe_error,
    )
    comments = f"{comments}\n- target_vmid: {vmid}\n- run_uuid: {run_uuid}"
    await journal_writer(
        nb,
        netbox_vm_id=endpoint_context.netbox_id or vmid,
        kind=kind,
        comments=comments,
    )


async def write_deletion_request_journal(
    *,
    journal_writer: JournalWriter,
    session: object,
    endpoint: object | None,
    endpoint_id: int,
    verb: str,
    result: str,
    vmid: int,
    actor: str | None,
    run_uuid: str,
    target_kind: str,
    journal_kind: str,
    deletion_request_id: int | None = None,
    proxmox_upid: str | None = None,
    reason: str | None = None,
    error_detail: str | None = None,
) -> None:
    try:
        nb = await get_netbox_async_session(database_session=session)
    except Exception as error:  # noqa: BLE001
        logger.warning(
            "intent.deletion_requests: NetBox session unavailable while journaling "
            "verb=%s vmid=%s: %s",
            verb,
            vmid,
            scrub_message(str(error)),
        )
        nb = object()

    endpoint_name = getattr(endpoint, "name", None) or "unknown"
    comments = build_journal_comments(
        verb=verb,
        actor=actor or "proxbox-api",
        result=result,
        endpoint_name=str(endpoint_name),
        endpoint_id=endpoint_id,
        dispatched_at=utcnow_iso(),
        proxmox_task_upid=proxmox_upid,
        error_detail=scrub_message(error_detail) if error_detail is not None else None,
    )
    extra_lines = [
        f"- target_vmid: {vmid}",
        f"- target_kind: {target_kind}",
        f"- run_uuid: {run_uuid}",
    ]
    if deletion_request_id is not None:
        extra_lines.append(f"- deletion_request_id: {deletion_request_id}")
    if reason is not None:
        extra_lines.append(f"- reason: {scrub_message(reason)}")
    comments = f"{comments}\n" + "\n".join(extra_lines)
    await journal_writer(
        nb,
        netbox_vm_id=vmid,
        kind=journal_kind,
        comments=comments,
    )
