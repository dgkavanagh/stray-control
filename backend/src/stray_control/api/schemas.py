"""API response models. Tenant settings are exposed without URLs, IDs or secret references."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, field_serializer

from ..config import ApprovalMode, ResourceType
from ..drift.models import FieldDiff
from ..store.models import FindingRecord, RemediationRecord, ScanRecord


class ScanSummary(BaseModel):
    id: int
    tenant: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    repo_commit: str | None
    repo_dirty: bool
    assignments_checked: bool
    mcp_calls: int
    counts: dict[str, int]
    errors: list[str]

    @field_serializer("started_at", "finished_at")
    def _tz(self, value: datetime | None) -> str | None:
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None

    @classmethod
    def of(cls, record: ScanRecord) -> ScanSummary:
        assert record.id is not None
        return cls(
            id=record.id, tenant=record.tenant, status=record.status, started_at=record.started_at,
            finished_at=record.finished_at, repo_commit=record.repo_commit, repo_dirty=record.repo_dirty,
            assignments_checked=record.assignments_checked, mcp_calls=record.mcp_calls,
            counts=record.counts, errors=record.errors,
        )  # fmt: skip


class TenantSummary(BaseModel):
    name: str
    environment: str
    approval: ApprovalMode
    resources: list[ResourceType]
    assignments_enabled: bool
    remediation_enabled: bool
    scanning: bool
    latest_scan: ScanSummary | None
    latest_completed_scan: ScanSummary | None


class FindingSummary(BaseModel):
    id: int
    scan_id: int
    key: str
    resource_type: str
    item_id: str
    name: str
    status: str
    action: str
    repo_path: str | None
    note: str | None
    live_updated_at: str | None
    diff_count: int

    @classmethod
    def of(cls, record: FindingRecord) -> FindingSummary:
        assert record.id is not None
        return cls(
            id=record.id, scan_id=record.scan_id, key=record.key, resource_type=record.resource_type,
            item_id=record.item_id, name=record.name, status=record.status, action=record.action,
            repo_path=record.repo_path, note=record.note, live_updated_at=record.live_updated_at,
            diff_count=len(record.diffs),
        )  # fmt: skip


class RemediationPlan(BaseModel):
    """What the UI may offer for a finding. ``offered`` false means: show nothing (no automatic action)."""

    offered: bool
    eligible: bool
    reason: str | None = None  # why not, when offered but not eligible
    command: str | None = None  # the command that would run, for display (no secrets, no local paths)
    environment: str | None = None
    confirm_tenant: bool = False  # the user must type the tenant name


class FindingDetail(FindingSummary):
    repo_hash: str | None
    live_hash: str | None
    diffs: list[FieldDiff]
    tenant: str
    repo_commit: str | None = None
    remediation: RemediationPlan

    @classmethod
    def build(
        cls, record: FindingRecord, tenant: str, plan: RemediationPlan, repo_commit: str | None = None
    ) -> FindingDetail:
        base: dict[str, Any] = FindingSummary.of(record).model_dump()
        return cls(
            **base, repo_hash=record.repo_hash, live_hash=record.live_hash, tenant=tenant,
            diffs=[FieldDiff.model_validate(d) for d in record.diffs], remediation=plan, repo_commit=repo_commit,
        )  # fmt: skip


class RemediationBody(BaseModel):
    """What the user confirmed: the hashes shown on screen, and (outside dev) the tenant name typed in."""

    model_config = ConfigDict(extra="forbid")

    repo_hash: str | None = None
    live_hash: str | None = None
    confirm_tenant: str | None = None


class RemediationResult(BaseModel):
    id: int
    ok: bool
    exit_code: int | None
    output: str
    ran: bool  # false: iructl was never started, so the tenant is unchanged
    rescan_id: int | None  # the scan started afterwards to check the result (none when nothing was run)


class RemediationRow(BaseModel):
    id: int
    tenant: str
    principal: str
    started_at: datetime
    finished_at: datetime | None
    status: str
    resource_type: str
    item_id: str
    action: str
    exit_code: int | None
    output: str | None

    @field_serializer("started_at", "finished_at")
    def _tz(self, value: datetime | None) -> str | None:
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None

    @classmethod
    def of(cls, record: RemediationRecord) -> RemediationRow:
        assert record.id is not None
        return cls(
            id=record.id, tenant=record.tenant, principal=record.principal, started_at=record.started_at,
            finished_at=record.finished_at, status=record.status, resource_type=record.resource_type,
            item_id=record.item_id, action=record.action, exit_code=record.exit_code, output=record.output,
        )  # fmt: skip


class Page[T](BaseModel):
    items: list[T]
    total: int


class Health(BaseModel):
    status: str
    version: str
    mode: str
