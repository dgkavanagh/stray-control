"""Persistent scan history (SQLModel). Portable across SQLite and PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


class ScanStatus:
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ScanRecord(SQLModel, table=True):
    __tablename__ = "scan"

    id: int | None = Field(default=None, primary_key=True)
    tenant: str = Field(index=True)
    status: str = Field(default=ScanStatus.RUNNING, index=True)
    started_at: datetime = Field(default_factory=utcnow, index=True)
    finished_at: datetime | None = None
    repo_commit: str | None = None
    repo_dirty: bool = False
    assignments_checked: bool = False
    mcp_calls: int = 0
    counts: dict[str, int] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    errors: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))


class FindingRecord(SQLModel, table=True):
    __tablename__ = "finding"

    id: int | None = Field(default=None, primary_key=True)
    scan_id: int = Field(foreign_key="scan.id", index=True)
    key: str
    resource_type: str = Field(index=True)
    item_id: str
    name: str
    status: str = Field(index=True)
    action: str
    repo_path: str | None = None
    note: str | None = None
    repo_hash: str | None = None
    live_hash: str | None = None
    live_updated_at: str | None = None
    diffs: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
