"""Database access: create the schema, save scans, query history."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import delete, func
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, col, create_engine, select

from ..drift.models import ScanResult, Status
from .models import FindingRecord, RemediationRecord, RemediationStatus, ScanRecord, ScanStatus, utcnow


def _private_sqlite_file(path: str) -> None:
    """Create the SQLite file (and its folder) readable only by this user; tighten it if it already exists.

    The database holds the changed lines of profiles and scripts, which can contain credentials.
    SQLite gives its journal/WAL files the same mode as the main file.
    """
    file = os.path.abspath(path)
    os.makedirs(os.path.dirname(file), mode=0o700, exist_ok=True)
    os.close(os.open(file, os.O_RDWR | os.O_CREAT, 0o600))
    if stat.S_IMODE(os.stat(file).st_mode) & 0o077:
        os.chmod(file, 0o600)


def make_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite":
        if url.database not in (None, "", ":memory:") and not url.database.startswith("file:"):
            _private_sqlite_file(url.database)
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if url.database in (None, "", ":memory:"):
            kwargs["poolclass"] = StaticPool  # one shared in-memory database
        return create_engine(database_url, **kwargs)
    if url.drivername == "postgresql":
        # Use the psycopg v3 driver (the optional 'postgres' extra) rather than SQLAlchemy's psycopg2 default.
        database_url = url.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)
    return create_engine(database_url, pool_pre_ping=True)


class Store:
    def __init__(self, database_url: str, *, retain_scans: int = 200) -> None:
        self.retain_scans = retain_scans  # newest scans kept per tenant; 0 keeps everything
        self.engine = make_engine(database_url)
        SQLModel.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        with Session(self.engine, expire_on_commit=False) as session:
            yield session

    # --- writes -------------------------------------------------------------------------------------------

    def start_scan(self, tenant: str) -> ScanRecord:
        with self.session() as s:
            record = ScanRecord(tenant=tenant)
            s.add(record)
            s.commit()
            return record

    def complete_scan(self, scan_id: int, result: ScanResult) -> ScanRecord:
        with self.session() as s:
            record = s.get(ScanRecord, scan_id)
            assert record is not None
            record.status = ScanStatus.COMPLETED
            record.finished_at = utcnow()
            record.repo_commit = result.repo_commit
            record.repo_dirty = result.repo_dirty
            record.assignments_checked = result.assignments_checked
            record.mcp_calls = result.mcp_calls
            record.counts = result.counts()
            record.errors = [e[:1000] for e in result.errors[:50]]
            s.add(record)
            s.add_all(
                FindingRecord(
                    scan_id=scan_id,
                    **f.model_dump(mode="json", exclude={"diffs"}),
                    diffs=[d.model_dump(mode="json") for d in f.diffs],
                )
                for f in result.findings
            )
            s.commit()
            tenant = record.tenant
        self.prune(tenant)
        return record

    def start_remediation(self, record: RemediationRecord) -> RemediationRecord:
        with self.session() as s:
            s.add(record)
            s.commit()
            return record

    def finish_remediation(self, record_id: int, *, ok: bool, exit_code: int | None, output: str) -> None:
        with self.session() as s:
            record = s.get(RemediationRecord, record_id)
            if record is None:
                return
            record.status = RemediationStatus.SUCCEEDED if ok else RemediationStatus.FAILED
            record.finished_at = utcnow()
            record.exit_code = exit_code
            record.output = output
            s.add(record)
            s.commit()

    def list_remediations(self, tenant: str, *, limit: int = 50) -> list[RemediationRecord]:
        with self.session() as s:
            return list(
                s.exec(
                    select(RemediationRecord)
                    .where(RemediationRecord.tenant == tenant)
                    .order_by(col(RemediationRecord.id).desc())
                    .limit(limit)
                ).all()
            )

    def prune(self, tenant: str) -> int:
        """Delete a tenant's scans (and their findings) beyond the newest ``retain_scans``. Returns how many."""
        if self.retain_scans <= 0:
            return 0
        with self.session() as s:
            old = s.exec(
                select(ScanRecord.id)
                .where(ScanRecord.tenant == tenant, ScanRecord.status != ScanStatus.RUNNING)
                .order_by(col(ScanRecord.id).desc())
                .offset(self.retain_scans)
            ).all()
            for start in range(0, len(old), 500):
                chunk = list(old[start : start + 500])
                s.exec(delete(FindingRecord).where(col(FindingRecord.scan_id).in_(chunk)))
                s.exec(delete(ScanRecord).where(col(ScanRecord.id).in_(chunk)))
            s.commit()
            return len(old)

    def fail_scan(self, scan_id: int, message: str) -> None:
        with self.session() as s:
            record = s.get(ScanRecord, scan_id)
            if record is None:
                return
            record.status = ScanStatus.FAILED
            record.finished_at = utcnow()
            record.errors = [message]
            s.add(record)
            s.commit()

    def fail_interrupted(self) -> int:
        """Scans left 'running' by a previous process can never finish; mark them failed."""
        with self.session() as s:
            stale = s.exec(select(ScanRecord).where(ScanRecord.status == ScanStatus.RUNNING)).all()
            for record in stale:
                record.status = ScanStatus.FAILED
                record.finished_at = utcnow()
                record.errors = ["Interrupted: the server stopped before this scan finished"]
                s.add(record)
            s.commit()
            return len(stale)

    def fail_interrupted_remediations(self) -> int:
        """A remediation still 'started' after a restart has an unknown outcome: say so, do not hide it."""
        with self.session() as s:
            stale = s.exec(select(RemediationRecord).where(RemediationRecord.status == RemediationStatus.STARTED)).all()
            for record in stale:
                record.status = RemediationStatus.FAILED
                record.finished_at = utcnow()
                record.output = "Interrupted: the server stopped during this remediation; the tenant may have changed"
                s.add(record)
            s.commit()
            return len(stale)

    # --- reads --------------------------------------------------------------------------------------------

    def get_scan(self, scan_id: int) -> ScanRecord | None:
        with self.session() as s:
            return s.get(ScanRecord, scan_id)

    def latest_scan(self, tenant: str, *, completed_only: bool = False) -> ScanRecord | None:
        with self.session() as s:
            query = select(ScanRecord).where(ScanRecord.tenant == tenant)
            if completed_only:
                query = query.where(ScanRecord.status == ScanStatus.COMPLETED)
            return s.exec(query.order_by(col(ScanRecord.id).desc()).limit(1)).first()

    def list_scans(self, tenant: str, *, limit: int = 50, offset: int = 0) -> tuple[list[ScanRecord], int]:
        with self.session() as s:
            where = ScanRecord.tenant == tenant
            total = s.exec(select(func.count()).select_from(ScanRecord).where(where)).one()
            rows = s.exec(
                select(ScanRecord).where(where).order_by(col(ScanRecord.id).desc()).offset(offset).limit(limit)
            ).all()
            return list(rows), total

    def list_findings(
        self,
        scan_id: int,
        *,
        statuses: list[str] | None = None,
        resource_types: list[str] | None = None,
        query: str | None = None,
        drift_only: bool = False,
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[list[FindingRecord], int]:
        with self.session() as s:
            conds = [FindingRecord.scan_id == scan_id]
            if statuses:
                conds.append(col(FindingRecord.status).in_(statuses))
            if resource_types:
                conds.append(col(FindingRecord.resource_type).in_(resource_types))
            if drift_only:
                conds.append(FindingRecord.status != Status.IN_SYNC.value)
            if query:
                needle = f"%{query.lower()}%"
                conds.append(
                    func.lower(FindingRecord.name).like(needle) | func.lower(FindingRecord.item_id).like(needle)
                )
            total = s.exec(select(func.count()).select_from(FindingRecord).where(*conds)).one()
            rows = s.exec(
                select(FindingRecord).where(*conds).order_by(col(FindingRecord.id)).offset(offset).limit(limit)
            ).all()
            return list(rows), total

    def get_finding(self, finding_id: int) -> FindingRecord | None:
        with self.session() as s:
            return s.get(FindingRecord, finding_id)
