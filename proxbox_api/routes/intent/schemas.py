"""Pydantic schemas for the NetBox→Proxmox intent endpoints.

Sub-PR D (#381) introduces the ``/intent/plan`` request/response shapes.
Sub-PRs F (CREATE) and G (UPDATE) extend ``IntentDiff`` with the actual
payload fields and add ``ApplyResult``/``ApplyResponse``. Sub-PR I adds
the deletion-request payloads. All extensions land in this module so the
plugin and backend share one source of truth.

Per the workspace rule, this module does NOT use
``from __future__ import annotations`` — Pydantic v2 needs the runtime
types resolvable for the JSON-schema generator.
"""

from typing import Literal, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from proxbox_api.routes.intent.cloud_init import CloudInitPayload

DiffOp = Literal["create", "update", "delete"]
VMKind = Literal["virtualmachine", "lxc", "firewall"]
Verdict = Literal["permitted", "blocked", "warning"]
DeletionRequestKind = Literal["qemu", "lxc"]
DeletionRequestState = Literal[
    "pending",
    "approved",
    "rejected",
    "executing",
    "succeeded",
    "failed",
]


class IntentDiff(BaseModel):
    """One classified ChangeDiff row from a netbox-branching branch.

    The plugin builds this from ``branch.changediff_set``; the backend
    treats it as opaque except for the fields it needs to validate
    (``vmid``, ``proxmox_node``, ``proxmox_storage``, ``proxmox_iso``,
    ``proxmox_template_vmid``, plus cloud-init fields from Sub-PR K).
    """

    model_config = ConfigDict(extra="allow")

    op: DiffOp = Field(..., description="Diff classification: create, update, or delete.")
    kind: VMKind = Field(..., description="NetBox object kind being mutated.")
    netbox_id: int | None = Field(
        default=None,
        description=(
            "NetBox PK of the object the diff targets. None for CREATE diffs "
            "(the row does not exist yet in main)."
        ),
    )
    name: str | None = Field(default=None, description="Object name from the diff.")
    proxmox_node: str | None = Field(
        default=None,
        description="Target Proxmox node from the operator-set CF.",
    )
    proxmox_storage: str | None = Field(
        default=None,
        description="Target Proxmox storage pool from the operator-set CF.",
    )
    proxmox_iso: str | None = Field(default=None, description="Optional install ISO volume id.")
    proxmox_template_vmid: int | None = Field(
        default=None,
        description="Optional clone source VMID (CREATE path).",
    )
    desired_vmid: int | None = Field(
        default=None,
        description="Operator-requested VMID; None means auto-allocate.",
    )


class PlanRequest(BaseModel):
    """Payload posted by netbox-proxbox's merge_validator.

    ``endpoint_id`` resolves the target ProxmoxEndpoint; ``branch_id``
    is the netbox-branching branch PK (for journal correlation only —
    the backend never reads NetBox state to plan).
    """

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int = Field(..., description="ProxmoxEndpoint primary key.")
    branch_id: int | None = Field(default=None, description="netbox-branching branch PK.")
    actor: str | None = Field(default=None, description="NetBox username that triggered the merge.")
    diffs: list[IntentDiff] = Field(
        default_factory=list,
        description="Classified ChangeDiff rows to validate.",
    )


class PlanVerdict(BaseModel):
    """One per-diff verdict in the plan response."""

    model_config = ConfigDict(extra="forbid")

    netbox_id: int | None = Field(
        default=None,
        description="NetBox PK echoed from the request diff. None for CREATE.",
    )
    op: DiffOp = Field(..., description="Diff op being validated.")
    verdict: Verdict = Field(..., description="permitted | blocked | warning.")
    reason: str | None = Field(default=None, description="Short machine-friendly reason code.")
    message: str = Field(..., description="Human-readable explanation rendered in the UI.")


class PlanResponse(BaseModel):
    """Response from ``POST /intent/plan``.

    ``permitted`` is the conjunction of all per-diff verdicts: True only
    when every entry is permitted or warning. Blocked diffs flip it to
    False and netbox-branching's merge UI will refuse the merge.
    """

    model_config = ConfigDict(extra="forbid")

    permitted: bool = Field(..., description="False if any diff is blocked.")
    verdicts: list[PlanVerdict] = Field(default_factory=list)
    summary: str = Field(..., description="One-line summary rendered as the merge button hint.")


# Keys that older netbox-proxbox releases send instead of the canonical field
# name. They stay accepted so the published plugin and backend keep agreeing.
_MEMORY_ALIASES = AliasChoices("memory_mib", "memory")
_LXC_HOSTNAME_ALIASES = AliasChoices("hostname", "name")


class VMIntentPayload(BaseModel):
    """Desired QEMU VM state sent by the plugin on intent create and update.

    Unknown keys are kept, not discarded, so a dispatcher can name every
    provided field it did not apply. See ``unapplied_fields``.
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    vmid: int
    node: str
    name: str | None = None
    cores: int | None = None
    memory_mib: int | None = Field(default=None, validation_alias=_MEMORY_ALIASES)
    storage: str | None = None
    disks: list[dict] = Field(default_factory=list)
    nics: list[dict] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    cloud_init: Optional[CloudInitPayload] = None
    template_vmid: int | None = None
    description: str | None = None
    iso: str | None = Field(
        default=None,
        description="Install ISO volume id. Attached as a CD-ROM on create only.",
    )
    disk_gb: int | None = Field(
        default=None,
        description=(
            "Total disk size from NetBox. Accepted and never applied: use "
            "``disks`` for slot-level disk configuration."
        ),
    )


class LXCIntentPayload(BaseModel):
    """Desired LXC container state sent by the plugin on intent create and update.

    Unknown keys are kept, not discarded, so a dispatcher can name every
    provided field it did not apply. See ``unapplied_fields``.
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    vmid: int
    node: str
    hostname: str | None = Field(default=None, validation_alias=_LXC_HOSTNAME_ALIASES)
    cores: int | None = None
    memory_mib: int | None = Field(default=None, validation_alias=_MEMORY_ALIASES)
    storage: str | None = None
    disks: list[dict] = Field(default_factory=list)
    nics: list[dict] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    cloud_init: Optional[CloudInitPayload] = None
    ostemplate: str | None = None
    password: str | None = None
    description: str | None = None
    swap: int | None = Field(default=None, description="Swap size in MiB.")
    rootfs: str | None = Field(
        default=None,
        description="Root filesystem volume specification. Applied on create only.",
    )
    disk_gb: int | None = Field(
        default=None,
        description="Total disk size from NetBox. Accepted and never applied.",
    )


class FirewallIntentPayload(BaseModel):
    action: str
    zone: str | None = None
    node: str | None = None
    vmid: int | None = None
    vm_type: Literal["qemu", "lxc"] | None = None
    vnet: str | None = None
    group: str | None = None
    pos: int | None = None
    name: str | None = None
    cidr: str | None = None
    body: dict[str, object] = Field(default_factory=dict)
    rollback: dict[str, object] = Field(default_factory=dict)


class ApplyDiff(BaseModel):
    op: Literal["create", "update", "delete"]
    kind: Literal["qemu", "lxc", "firewall"]
    netbox_id: int | None = None
    payload: VMIntentPayload | LXCIntentPayload | FirewallIntentPayload

    @model_validator(mode="before")
    @classmethod
    def coerce_payload_for_kind(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        payload = data.get("payload")
        if not isinstance(payload, dict):
            return data
        kind = data.get("kind")
        coerced = dict(data)
        if kind == "qemu":
            coerced["payload"] = VMIntentPayload.model_validate(payload)
        elif kind == "lxc":
            coerced["payload"] = LXCIntentPayload.model_validate(payload)
        elif kind == "firewall":
            coerced["payload"] = FirewallIntentPayload.model_validate(payload)
        return coerced


class ApplyRequest(BaseModel):
    branch_id: int | None = None
    actor: str | None = None
    run_uuid: str
    diffs: list[ApplyDiff]


class ApplyResultItem(BaseModel):
    netbox_id: int | None = None
    vmid: int
    op: str
    kind: str
    status: Literal["succeeded", "failed", "skipped", "not_implemented"]
    reason: str | None = None
    message: str = ""
    proxmox_upid: str | None = None


class ApplyResponse(BaseModel):
    run_uuid: str
    overall: Literal["succeeded", "failed", "partial", "no_op"]
    results: list[ApplyResultItem]


class DeletionRequestTarget(BaseModel):
    vmid: int
    node: str
    kind: DeletionRequestKind


class DeletionRequestReject(BaseModel):
    reason: str


class DeletionRequestResponse(BaseModel):
    id: int
    endpoint_id: int
    vmid: int
    node: str
    kind: DeletionRequestKind
    state: DeletionRequestState
    created_at: float
    updated_at: float


class DeletionRequestExecuteResponse(BaseModel):
    upid: str | None = None
    run_uuid: str
