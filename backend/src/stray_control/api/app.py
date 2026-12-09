"""FastAPI application: read-only view of drift over a scan history, plus 'start a scan'."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..config import ApprovalMode, Mode, ResourceType, Settings, TenantConfig
from ..drift.models import Action
from ..remediation.runner import RemediationRefused, RemediationRequest, Remediator
from ..store.db import Store
from ..store.models import ScanStatus
from .auth import AuthProvider, Principal, SessionTokenAuth, make_require_auth
from .remediation import needs_typed_name, plan_for, refusal_reason
from .scans import ScanFn, ScanManager, ScanRefused, default_scan
from .schemas import (
    FindingDetail,
    FindingSummary,
    Health,
    Page,
    RemediationBody,
    RemediationResult,
    RemediationRow,
    ScanSummary,
    TenantSummary,
)

log = logging.getLogger(__name__)

LOCAL_HOSTS = ["127.0.0.1", "localhost", "[::1]"]
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
CSRF_HEADER = "x-strayctl"
# Everything is served from this origin: no third-party scripts, styles, fonts or frames.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


# Module level on purpose: with postponed annotations FastAPI resolves these names from module globals.
Limit = Annotated[int, Query(ge=1, le=500)]
Offset = Annotated[int, Query(ge=0)]


def _version() -> str:
    try:
        return version("stray-control")
    except PackageNotFoundError:
        return "dev"


def create_app(
    settings: Settings,
    *,
    store: Store | None = None,
    scan_fn: ScanFn = default_scan,
    auth: AuthProvider | None = None,
    remediator: Remediator | None = None,
) -> FastAPI:
    if auth is None:
        if settings.mode is Mode.SERVER:
            raise RuntimeError("server mode needs an auth provider (OIDC is not implemented yet)")
        auth = SessionTokenAuth()
    store = store or Store(settings.database_url, retain_scans=settings.scan_retention)
    manager = ScanManager(settings, store, scan_fn)
    remediator = remediator or Remediator(settings, store)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if n := store.fail_interrupted():
            log.warning("marked %d interrupted scan(s) as failed", n)
        if n := store.fail_interrupted_remediations():
            log.warning("marked %d interrupted remediation(s) as failed; their outcome is unknown", n)
        yield
        await manager.shutdown()

    # No interactive docs: Swagger UI would load third-party scripts into this origin.
    app = FastAPI(title="Stray-Control", version=_version(), lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)  # fmt: skip

    if settings.mode is Mode.LOCAL:
        # No login in local mode, so refuse requests that did not address the loopback interface
        # (DNS-rebinding defence) and state-changing requests that a foreign web page could forge.
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)

    @app.middleware("http")
    async def require_csrf_header(request: Request, call_next):  # type: ignore[no-untyped-def]
        # Browsers say where a request came from; our own UI is same-origin. Refuse anything else outright.
        if request.url.path.startswith("/api/") and request.headers.get("sec-fetch-site", "same-origin") not in {
            "same-origin",
            "none",
        }:
            return JSONResponse({"detail": "Cross-site requests are refused"}, status_code=403)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and CSRF_HEADER not in request.headers:
            return JSONResponse({"detail": f"Missing {CSRF_HEADER} header"}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def tenant_or_404(name: str) -> TenantConfig:
        for tenant in settings.tenants:
            if tenant.name == name:
                return tenant
        raise HTTPException(404, f"Unknown tenant '{name}'")

    def summary_of(tenant: TenantConfig) -> TenantSummary:
        latest = store.latest_scan(tenant.name)
        done = (
            latest
            if latest and latest.status == ScanStatus.COMPLETED
            else store.latest_scan(tenant.name, completed_only=True)
        )
        return TenantSummary(
            name=tenant.name, environment=tenant.environment, approval=tenant.approval,
            resources=tenant.resources, assignments_enabled=tenant.preview,
            remediation_enabled=tenant.iructl.enabled and tenant.approval is ApprovalMode.DIRECT,
            scanning=manager.is_scanning(tenant.name),
            latest_scan=ScanSummary.of(latest) if latest else None,
            latest_completed_scan=ScanSummary.of(done) if done else None,
        )  # fmt: skip

    app.state.auth = auth
    public = APIRouter(prefix="/api")
    api = APIRouter(prefix="/api", dependencies=[Depends(make_require_auth(auth))])

    @public.get("/health")
    def health() -> Health:
        return Health(status="ok", version=_version(), mode=settings.mode.value)

    @api.get("/tenants")
    def list_tenants() -> list[TenantSummary]:
        return [summary_of(t) for t in settings.tenants]

    @api.get("/tenants/{tenant}")
    def get_tenant(tenant: str) -> TenantSummary:
        return summary_of(tenant_or_404(tenant))

    @api.post("/tenants/{tenant}/scans", status_code=202)
    async def trigger_scan(tenant: str) -> ScanSummary:
        # async on purpose: the scan task must be created on the server's event loop, not a worker thread.
        if remediator.is_running(tenant):
            raise HTTPException(409, f"A change to '{tenant}' is being made; scan when it has finished")
        try:
            return ScanSummary.of(manager.start(tenant_or_404(tenant)))
        except ScanRefused as refused:
            raise HTTPException(409 if refused.conflict else 422, str(refused)) from refused

    @api.get("/tenants/{tenant}/scans")
    def scan_history(tenant: str, limit: Limit = 50, offset: Offset = 0) -> Page[ScanSummary]:
        tenant_or_404(tenant)
        rows, total = store.list_scans(tenant, limit=limit, offset=offset)
        return Page(items=[ScanSummary.of(r) for r in rows], total=total)

    @api.get("/scans/{scan_id}")
    def get_scan(scan_id: int) -> ScanSummary:
        record = store.get_scan(scan_id)
        if record is None:
            raise HTTPException(404, "No such scan")
        return ScanSummary.of(record)

    @api.get("/scans/{scan_id}/findings")
    def scan_findings(
        scan_id: int,
        status: Annotated[list[str] | None, Query()] = None,
        resource_type: Annotated[list[str] | None, Query()] = None,
        q: str | None = None,
        drift_only: bool = False,
        limit: Limit = 200,
        offset: Offset = 0,
    ) -> Page[FindingSummary]:
        if store.get_scan(scan_id) is None:
            raise HTTPException(404, "No such scan")
        rows, total = store.list_findings(
            scan_id, statuses=status, resource_types=resource_type, query=q, drift_only=drift_only,
            limit=limit, offset=offset,
        )  # fmt: skip
        return Page(items=[FindingSummary.of(r) for r in rows], total=total)

    @api.get("/findings/{finding_id}")
    def get_finding(finding_id: int, request: Request) -> FindingDetail:
        record = store.get_finding(finding_id)
        scan = store.get_scan(record.scan_id) if record else None
        if record is None or scan is None:
            raise HTTPException(404, "No such finding")
        tenant = tenant_or_404(scan.tenant)
        principal: Principal = request.state.principal
        plan = plan_for(
            tenant, record, scan, store.latest_scan(scan.tenant, completed_only=True), principal,
            busy=busy_reason(tenant.name),
        )  # fmt: skip
        return FindingDetail.build(record, scan.tenant, plan, scan.repo_commit)

    def busy_reason(tenant_name: str) -> str | None:
        if manager.is_scanning(tenant_name):
            return "A scan is running; wait for it to finish."
        if remediator.is_running(tenant_name):
            return "Another change to this tenant is running."
        return None

    @api.post("/findings/{finding_id}/remediate")
    async def remediate(finding_id: int, body: RemediationBody, request: Request) -> RemediationResult:
        record = store.get_finding(finding_id)
        scan = store.get_scan(record.scan_id) if record else None
        if record is None or scan is None:
            raise HTTPException(404, "No such finding")
        tenant = tenant_or_404(scan.tenant)
        principal: Principal = request.state.principal
        reason = refusal_reason(
            tenant, record, scan, store.latest_scan(scan.tenant, completed_only=True), principal,
            busy=busy_reason(tenant.name),
        )  # fmt: skip
        if reason:
            raise HTTPException(409, reason)
        if needs_typed_name(tenant) and body.confirm_tenant != tenant.name:
            raise HTTPException(422, f"Type the tenant name '{tenant.name}' to confirm")
        try:
            outcome = await remediator.remediate(
                tenant,
                RemediationRequest(
                    resource_type=ResourceType(record.resource_type), action=Action(record.action),
                    item_id=record.item_id, repo_hash=body.repo_hash, live_hash=body.live_hash,
                    repo_commit=scan.repo_commit, principal=principal.name,
                ),
            )  # fmt: skip
        except RemediationRefused as refused:
            raise HTTPException(409 if refused.conflict else 422, str(refused)) from refused
        rescan_id: int | None = None
        if outcome.ran:  # a fresh scan shows whether the item is now in sync; if nothing ran, nothing changed
            with contextlib.suppress(ScanRefused):
                rescan_id = manager.start(tenant).id
        return RemediationResult(
            id=outcome.record_id, ok=outcome.ok, exit_code=outcome.exit_code, output=outcome.output,
            ran=outcome.ran, rescan_id=rescan_id,
        )  # fmt: skip

    @api.get("/tenants/{tenant}/remediations")
    def remediation_history(tenant: str) -> list[RemediationRow]:
        tenant_or_404(tenant)
        return [RemediationRow.of(r) for r in store.list_remediations(tenant)]

    @api.get("/{rest:path}", include_in_schema=False)
    def api_not_found(rest: str) -> None:
        raise HTTPException(404, "Not found")

    app.include_router(public)
    app.include_router(api)

    if WEB_DIR.joinpath("index.html").exists():
        app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            # Client-side routes fall back to index.html; real files (favicon etc.) are served as is.
            try:
                candidate = (WEB_DIR / path).resolve()
                if path and candidate.is_file() and WEB_DIR.resolve() in candidate.parents:
                    return FileResponse(candidate)
            except (ValueError, OSError):  # e.g. a NUL byte or an over-long name in the URL: not a file
                pass
            return FileResponse(WEB_DIR / "index.html")

    return app
