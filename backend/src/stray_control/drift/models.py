"""Drift result models (also the JSON contract between backend, CLI and UI)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from ..config import ResourceType


class Status(StrEnum):
    IN_SYNC = "in_sync"
    DRIFTED = "drifted"  # live differs from source
    MISSING_LIVE = "missing_live"  # in repo, not in tenant
    UNMANAGED = "unmanaged"  # in tenant, not in repo (flag + import only)
    ASSIGNMENT_MISSING = "assignment_missing"  # declared Blueprint assignment absent (fixable)
    ASSIGNMENT_EXTRA = "assignment_extra"  # live assignment not declared (flag only: iructl cannot unassign)
    ERROR = "error"  # could not evaluate (e.g. unknown Blueprint reference)


class Action(StrEnum):
    PUSH = "push"  # iructl <type> push --id <id> --force
    CREATE = "create"  # iructl <type> push --path <dir>
    ASSIGN = "assign"  # iructl --preview <type> push --id <id>
    IMPORT = "import"  # iructl <type> pull --id <id> (to a branch / PR)
    NONE = "none"


REMEDIATING_ACTIONS = {Action.PUSH, Action.CREATE, Action.ASSIGN}


class FieldDiff(BaseModel):
    kind: str = Field(description="info | content | assignment")
    path: str = Field(description="Info key, content child name, or blueprint reference")
    repo: Any = None
    live: Any = None
    changes: list[str] = Field(default_factory=list, description="Semantic change summary, e.g. plist key paths")
    text_diff: str | None = Field(default=None, description="Unified diff, repo -> live")


class Finding(BaseModel):
    key: str
    resource_type: ResourceType
    item_id: str
    name: str
    status: Status
    action: Action
    repo_path: str | None = None
    diffs: list[FieldDiff] = Field(default_factory=list)
    note: str | None = None
    repo_hash: str | None = None
    live_hash: str | None = None
    live_updated_at: str | None = None


class ScanResult(BaseModel):
    tenant: str
    started_at: datetime
    finished_at: datetime
    repo_commit: str | None
    repo_dirty: bool
    assignments_checked: bool
    mcp_calls: int
    errors: list[str] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for finding in self.findings:
            out[finding.status] = out.get(finding.status, 0) + 1
        return out

    @property
    def drift(self) -> list[Finding]:
        return [f for f in self.findings if f.status is not Status.IN_SYNC]
